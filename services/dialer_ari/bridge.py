#!/usr/bin/env python3
"""ARI bridge service for comm_dialer.

The Odoo pacer (comm.dialer.campaign._pace_once) creates queued comm.voip.call
rows for Asterisk accounts. This service:

  1. polls Odoo for those queued rows and ORIGINATES the customer leg via ARI,
  2. on answer, reads AMD and — if HUMAN and an agent is Ready — BRIDGES the
     call to that agent's WebRTC endpoint (else plays a message and drops it =
     an "abandoned" call, the predictive trade-off the governor bounds),
  3. on hangup, writes the final state back to Odoo and calls
     comm.dialer.contact.register_result() to drive retry logic.

This is the telephony half of the dialer. It needs a live Asterisk (see
../../asterisk) and a Vox trunk to validate end-to-end. Sections marked TODO
depend on your dialplan/AMD tuning and how you map agents → SIP endpoints.
"""
import asyncio
import base64
import datetime
import json
import logging
import os
import re
import threading
import time
import xmlrpc.client

import aiohttp

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
_log = logging.getLogger('dialer_ari')

# ── Config (from env / .env) ────────────────────────────────────────────────
ARI_URL = os.environ.get('ARI_URL', 'http://127.0.0.1:8088')
ARI_USER = os.environ.get('ARI_USERNAME', 'odoo')
ARI_PASS = os.environ.get('ARI_PASSWORD', '')
ARI_APP = os.environ.get('ARI_APP', 'comm_dialer')
TRUNK = os.environ.get('VOX_TRUNK', 'vox')
CALLER_ID = os.environ.get('VOX_DID', '')
# How to originate the customer leg. Prod: PJSIP/{to}@vox (the Vox trunk).
# Test (no trunk): Local/600@from-agents — a local echo/demo that answers with
# audio, so the whole pacer→bridge→agent flow can be proven without the PSTN.
DIAL_ENDPOINT = os.environ.get('DIAL_ENDPOINT', 'PJSIP/{to}@' + TRUNK)
POLL_INTERVAL = float(os.environ.get('POLL_INTERVAL', '2'))

# Call menu: where this service writes the sound files a flow plays, and the
# same folder as Asterisk sees it (the two containers share it).
SOUNDS_DIR = os.environ.get('SOUNDS_DIR', '/audio')
ASTERISK_SOUNDS_DIR = os.environ.get('ASTERISK_SOUNDS_DIR', '/var/spool/asterisk/flows')

ODOO_URL = os.environ.get('ODOO_URL', 'http://odoo:8069')
ODOO_DB = os.environ.get('ODOO_DB', 'odoo')
ODOO_USER = os.environ.get('ODOO_USER', 'dialer@bot')
ODOO_PASS = os.environ.get('ODOO_PASSWORD', '')


# ── Odoo (XML-RPC) ──────────────────────────────────────────────────────────
class Odoo:
    """Thin blocking XML-RPC client; calls are run in a thread executor."""

    def __init__(self):
        # xmlrpc ServerProxy shares one HTTP connection — serialize calls (the
        # poll loop and ARI event handlers both hit Odoo via the executor).
        self._lock = threading.Lock()
        common = xmlrpc.client.ServerProxy(f'{ODOO_URL}/xmlrpc/2/common')
        self.uid = common.authenticate(ODOO_DB, ODOO_USER, ODOO_PASS, {})
        if not self.uid:
            raise SystemExit('Odoo auth failed — check ODOO_USER / API key')
        self.models = xmlrpc.client.ServerProxy(f'{ODOO_URL}/xmlrpc/2/object')
        self._asterisk_accounts = self._call(
            'comm.voip.account', 'search',
            [[['provider', '=', 'asterisk'], ['active', '=', True]]])
        _log.info('Odoo connected (uid=%s), asterisk accounts=%s',
                  self.uid, self._asterisk_accounts)

    def _call(self, model, method, args, kw=None):
        with self._lock:
            return self.models.execute_kw(ODOO_DB, self.uid, ODOO_PASS, model, method, args, kw or {})

    def pending_calls(self, limit=20):
        """Queued outgoing calls on Asterisk accounts, not yet originated.

        Carries the pre-assigned agent (progressive) as agent_sip_ext +
        dialer_agent_session_id, and the campaign (for predictive pick-on-answer).
        """
        if not self._asterisk_accounts:
            return []
        return self._call('comm.voip.call', 'search_read', [[
            ['state', '=', 'queued'],
            ['external_id', 'in', [False, '']],
            ['dialer_contact_id', '!=', False],
            ['account_id', 'in', self._asterisk_accounts],
        ]], {'fields': ['id', 'to_number', 'dialer_contact_id',
                        'dialer_agent_session_id', 'agent_sip_ext',
                        'dialer_campaign_id'], 'limit': limit})

    def set_call(self, call_id, vals):
        self._call('comm.voip.call', 'write', [[call_id], vals])

    def ready_agent(self, campaign_id):
        """Pick one Ready agent (with an endpoint) for the campaign. Returns
        {'session_id', 'ext'} or None. Used by predictive, which binds an agent
        only once a human answers."""
        if not campaign_id:
            return None
        rows = self._call('comm.dialer.agent.session', 'search_read', [[
            ['state', '=', 'ready'], ['campaign_id', '=', campaign_id],
            ['sip_ext', 'not in', [False, '']],
        ]], {'fields': ['sip_ext'], 'limit': 1})
        return {'session_id': rows[0]['id'], 'ext': rows[0]['sip_ext']} if rows else None

    def set_agent(self, session_id, vals):
        if session_id:
            self._call('comm.dialer.agent.session', 'write', [[session_id], vals])

    def register_result(self, contact_id, outcome):
        self._call('comm.dialer.contact', 'register_result', [[contact_id], outcome])

    # ── Supervisor monitoring (Listen / Whisper / Barge) ──────────────────
    def pending_barges(self, limit=10):
        """Supervisor monitor requests not yet originated."""
        return self._call('comm.dialer.barge', 'search_read', [[
            ['state', '=', 'requested'],
        ]], {'fields': ['id', 'supervisor_ext', 'agent_ext', 'mode'], 'limit': limit})

    def stopping_barges(self, limit=10):
        """Active monitor sessions the supervisor asked to stop."""
        return self._call('comm.dialer.barge', 'search_read', [[
            ['state', '=', 'active'], ['stop_requested', '=', True],
        ]], {'fields': ['id', 'external_channel_id'], 'limit': limit})

    def set_barge(self, barge_id, vals):
        self._call('comm.dialer.barge', 'write', [[barge_id], vals])

    # ── Call transfer (blind + attended) ──────────────────────────────────
    def pending_transfers(self, limit=10):
        return self._call('comm.dialer.transfer', 'search_read', [[
            ['state', '=', 'requested'],
        ]], {'fields': ['id', 'call_id', 'mode', 'target_endpoint', 'target_session_id'],
             'limit': limit})

    def deciding_transfers(self, limit=10):
        """Attended transfers the agent has resolved (Complete / Cancel)."""
        return self._call('comm.dialer.transfer', 'search_read', [[
            ['state', 'in', ['completing', 'cancelling']],
        ]], {'fields': ['id', 'state'], 'limit': limit})

    def set_transfer(self, transfer_id, vals):
        self._call('comm.dialer.transfer', 'write', [[transfer_id], vals])

    # ── Call menu (a flow answers the line) ───────────────────────────────
    def ivr(self, method, *args):
        """Ask Odoo for the next turn of a call: ivr_start / ivr_key /
        ivr_silence. False from ivr_start means no flow answers this line."""
        return self._call('comm.voip.ivr.session', method, list(args))

    def ivr_audio(self, key):
        return self._call('comm.voip.prompt', 'ivr_audio', [key])


# ── ARI (REST + WebSocket) ──────────────────────────────────────────────────
class Ari:
    def __init__(self, session):
        self.s = session
        self.auth = aiohttp.BasicAuth(ARI_USER, ARI_PASS)
        self.base = f'{ARI_URL}/ari'

    async def originate(self, endpoint, app_args, caller_id, variables=None):
        params = {
            'endpoint': endpoint, 'app': ARI_APP, 'appArgs': app_args,
            'callerId': caller_id, 'timeout': 30,
        }
        payload = {'variables': variables or {}}
        async with self.s.post(f'{self.base}/channels', params=params,
                               json=payload, auth=self.auth) as r:
            r.raise_for_status()
            return await r.json()

    async def originate_dialplan(self, endpoint, context, extension, caller_id,
                                 variables=None, priority=1):
        """Originate a channel into the DIALPLAN (not Stasis) — used to drop the
        supervisor into ChanSpy, which is a dialplan app."""
        params = {
            'endpoint': endpoint, 'context': context, 'extension': extension,
            'priority': priority, 'callerId': caller_id, 'timeout': 30,
        }
        payload = {'variables': variables or {}}
        async with self.s.post(f'{self.base}/channels', params=params,
                               json=payload, auth=self.auth) as r:
            r.raise_for_status()
            return await r.json()

    async def create_bridge(self):
        async with self.s.post(f'{self.base}/bridges', params={'type': 'mixing'},
                               auth=self.auth) as r:
            r.raise_for_status()
            return await r.json()

    async def add_to_bridge(self, bridge_id, channel_id):
        async with self.s.post(f'{self.base}/bridges/{bridge_id}/addChannel',
                               params={'channel': channel_id}, auth=self.auth) as r:
            r.raise_for_status()

    async def remove_from_bridge(self, bridge_id, channel_id):
        async with self.s.post(f'{self.base}/bridges/{bridge_id}/removeChannel',
                               params={'channel': channel_id}, auth=self.auth) as r:
            r.raise_for_status()

    async def destroy_bridge(self, bridge_id):
        async with self.s.delete(f'{self.base}/bridges/{bridge_id}', auth=self.auth) as r:
            return r.status

    async def moh_start(self, bridge_id):
        # Hold music for everyone left in the bridge (needs a musiconclass on
        # Asterisk; best-effort — silence if none configured).
        async with self.s.post(f'{self.base}/bridges/{bridge_id}/moh', auth=self.auth) as r:
            return r.status

    async def moh_stop(self, bridge_id):
        async with self.s.delete(f'{self.base}/bridges/{bridge_id}/moh', auth=self.auth) as r:
            return r.status

    async def get_var(self, channel_id, var):
        async with self.s.get(f'{self.base}/channels/{channel_id}/variable',
                              params={'variable': var}, auth=self.auth) as r:
            if r.status != 200:
                return None
            return (await r.json()).get('value')

    async def hangup(self, channel_id):
        async with self.s.delete(f'{self.base}/channels/{channel_id}', auth=self.auth) as r:
            return r.status

    async def answer(self, channel_id):
        async with self.s.post(f'{self.base}/channels/{channel_id}/answer', auth=self.auth) as r:
            return r.status

    async def continue_dialplan(self, channel_id):
        """Hand the channel back to the dialplan, at the line after Stasis()."""
        async with self.s.post(f'{self.base}/channels/{channel_id}/continue', auth=self.auth) as r:
            return r.status

    async def play(self, channel_id, media, playback_id):
        """Play sounds one after the other as ONE playback, so a single
        PlaybackFinished says they are all done."""
        async with self.s.post(f'{self.base}/channels/{channel_id}/play/{playback_id}',
                               params={'media': ','.join(media)}, auth=self.auth) as r:
            r.raise_for_status()

    async def stop_playback(self, playback_id):
        async with self.s.delete(f'{self.base}/playbacks/{playback_id}', auth=self.auth) as r:
            return r.status


# In-memory map of live customer channels → their Odoo call/contact/campaign.
LIVE = {}           # customer channel_id -> {call_id, contact_id, campaign_id, bridge_id, session_id, agent_cid}
AGENT_PENDING = {}  # agent channel_id -> {bridge_id, customer_cid}  (before it joins)
AGENT_ACTIVE = {}   # agent channel_id -> customer_cid              (bridged)
TRANSFER_PENDING = {}  # transfer-target channel_id -> {kind: blind|consult, transfer_id,
                       #   call_id, customer_cid, bridge_id, orig_agent_cid, orig_session_id,
                       #   target_session_id, consult_bridge_id (attended)}
CONSULT = {}           # transfer_id -> attended-transfer context (once the target has joined
                       #   the consult bridge), used by Complete / Cancel


IVR = {}               # caller channel_id -> {started, seq, playback, wait, digits, timeout,
                       #   typed, timer}: a call a flow is answering


# ── Call menu ───────────────────────────────────────────────────────────────
# A flow in Odoo answers the line. Odoo decides everything; this side plays
# the sounds of a turn, listens for keys and reports back:
#   StasisStart(inbound) -> ivr_start  -> False: back to the dialplan (phones ring)
#                                      -> a turn: answer, play, maybe wait
#   a key                -> ivr_key    -> the next turn
#   no key in time       -> ivr_silence-> the same sounds again, or the goodbye
# A turn is {'play': [sound keys], 'wait': bool, 'digits': 'one'|'many',
# 'timeout': seconds}. A turn that does not wait ends the call after its sounds.
_SOUND_KEY = re.compile(r'^[0-9a-f]{40}$')


def _sound_file(odoo, key):
    """Make sure the sound is on disk where Asterisk reads it. Blocking."""
    if not _SOUND_KEY.match(key or ''):
        return False
    path = os.path.join(SOUNDS_DIR, key + '.wav')
    if os.path.exists(path):
        return True
    data = odoo.ivr_audio(key)
    if not data:
        return False
    os.makedirs(SOUNDS_DIR, exist_ok=True)
    tmp = path + '.part'
    with open(tmp, 'wb') as f:
        f.write(base64.b64decode(data))
    os.replace(tmp, path)
    return True


def _ivr_cancel_timer(call):
    timer = call.pop('timer', None)
    if timer and timer is not asyncio.current_task():
        timer.cancel()


async def ivr_turn(odoo, ari, loop, cid, turn):
    """Carry out one turn Odoo gave for this call."""
    call = IVR.get(cid)
    if not call:
        return
    _ivr_cancel_timer(call)
    call['seq'] += 1
    call.update(wait=bool(turn.get('wait')), digits=turn.get('digits') or 'one',
                timeout=float(turn.get('timeout') or 6), typed='', playback=None)
    media = []
    for key in turn.get('play') or []:
        try:
            if await loop.run_in_executor(None, _sound_file, odoo, key):
                media.append(f'sound:{ASTERISK_SOUNDS_DIR}/{key}')
            else:
                _log.warning('call menu %s: no sound for %s', cid, key)
        except Exception:
            _log.exception('call menu %s: could not fetch sound %s', cid, key)
    if media:
        call['playback'] = f'ivr-{cid}-{call["seq"]}'
        try:
            await ari.play(cid, media, call['playback'])
            return
        except Exception:
            _log.exception('call menu %s: playback failed', cid)
            call['playback'] = None
    await ivr_after_playback(odoo, ari, loop, cid)


async def ivr_after_playback(odoo, ari, loop, cid):
    """The sounds of a turn are done (or there were none)."""
    call = IVR.get(cid)
    if not call:
        return
    call['playback'] = None
    if not call['wait']:
        await ari.hangup(cid)
        return
    _ivr_wait(odoo, ari, loop, cid, call['timeout'])


def _ivr_wait(odoo, ari, loop, cid, seconds):
    """Start the clock for a key. When it runs out: send what was typed, if
    anything, else tell Odoo nothing came."""
    call = IVR.get(cid)
    if not call:
        return
    _ivr_cancel_timer(call)
    seq = call['seq']

    async def expire():
        await asyncio.sleep(seconds)
        now = IVR.get(cid)
        if not now or now['seq'] != seq:
            return
        now.pop('timer', None)
        try:
            if now['typed']:
                turn = await loop.run_in_executor(None, odoo.ivr, 'ivr_key', cid, now['typed'])
            else:
                turn = await loop.run_in_executor(None, odoo.ivr, 'ivr_silence', cid)
            await ivr_turn(odoo, ari, loop, cid, turn)
        except Exception:
            _log.exception('call menu %s: failed after waiting for a key', cid)
            await ari.hangup(cid)

    call['timer'] = asyncio.ensure_future(expire())


async def ivr_start(odoo, ari, loop, ev, cid):
    """An inbound call from the trunk. True when a flow answers it."""
    ch = ev.get('channel', {})
    caller = (ch.get('caller') or {}).get('number') or ''
    called = ((ev.get('args') or ['', ''])[1:2] or [''])[0] or \
        (ch.get('dialplan') or {}).get('exten') or ''
    try:
        turn = await loop.run_in_executor(None, odoo.ivr, 'ivr_start', cid, caller, called)
    except Exception:
        _log.exception('call menu %s: Odoo did not answer; ringing the phones', cid)
        turn = False
    if not turn:
        await ari.continue_dialplan(cid)
        return False
    IVR[cid] = {'started': time.monotonic(), 'seq': 0}
    _log.info('call menu %s: a flow answers (caller ...%s)', cid, caller[-4:])
    await ari.answer(cid)
    await ivr_turn(odoo, ari, loop, cid, turn)
    return True


async def ivr_digit(odoo, ari, loop, cid, digit):
    call = IVR.get(cid)
    if not call or 'wait' not in call:
        return
    if not call['wait']:
        return          # the goodbye is playing: keys change nothing now
    _ivr_cancel_timer(call)
    if call.get('playback'):
        # A key while the menu is still being read: stop reading.
        playback, call['playback'] = call['playback'], None
        await ari.stop_playback(playback)
    if call['digits'] == 'many' and digit != '#':
        call['typed'] += digit
        _ivr_wait(odoo, ari, loop, cid, call['timeout'])
        return
    typed = call['typed'] + digit if call['digits'] == 'one' else call['typed']
    if not typed:
        _ivr_wait(odoo, ari, loop, cid, call['timeout'])
        return
    call['seq'] += 1    # whatever was waiting is overtaken by this key
    try:
        turn = await loop.run_in_executor(None, odoo.ivr, 'ivr_key', cid, typed)
        await ivr_turn(odoo, ari, loop, cid, turn)
    except Exception:
        _log.exception('call menu %s: failed on a key', cid)
        await ari.hangup(cid)


async def ivr_end(odoo, loop, cid):
    call = IVR.pop(cid, None)
    if not call:
        return False
    _ivr_cancel_timer(call)
    seconds = int(time.monotonic() - call['started'])
    try:
        await loop.run_in_executor(None, odoo.ivr, 'ivr_end', cid, seconds)
    except Exception:
        _log.exception('call menu %s: could not tell Odoo the call ended', cid)
    return True


# ── The two loops ───────────────────────────────────────────────────────────
async def poll_odoo(odoo, ari, loop):
    """Every tick: turn queued Odoo calls into ARI originations."""
    while True:
        try:
            pending = await loop.run_in_executor(None, odoo.pending_calls)
            for c in pending:
                to = c['to_number']
                endpoint = DIAL_ENDPOINT.format(to=to)
                try:
                    ch = await ari.originate(endpoint, 'outbound', CALLER_ID,
                                             {'CALL_ID': str(c['id'])})
                    sess = c.get('dialer_agent_session_id')
                    camp = c.get('dialer_campaign_id')
                    LIVE[ch['id']] = {
                        'call_id': c['id'],
                        'contact_id': c['dialer_contact_id'][0],
                        'campaign_id': camp[0] if camp else None,
                        # Pre-assigned agent (progressive); empty for predictive.
                        'session_id': sess[0] if sess else None,
                        'pre_ext': c.get('agent_sip_ext') or None,
                    }
                    await loop.run_in_executor(
                        None, odoo.set_call, c['id'],
                        {'external_id': ch['id'], 'state': 'ringing'})
                    _log.info('originated call %s -> %s (%s)', c['id'], to, ch['id'])
                except Exception:
                    _log.exception('originate failed for call %s', c['id'])
                    await loop.run_in_executor(None, odoo.set_call, c['id'], {'state': 'failed'})
        except Exception:
            _log.exception('poll loop error')
        await asyncio.sleep(POLL_INTERVAL)


SPY_CONTEXT = os.environ.get('SPY_CONTEXT', 'supervisor-spy')
SPY_EXTEN = os.environ.get('SPY_EXTEN', 'spy')


async def poll_barges(odoo, ari, loop):
    """Every tick: start requested supervisor monitor sessions, and stop the
    ones the supervisor asked to end. The supervisor's softphone is originated
    into ChanSpy on the agent's channel (Listen/Whisper/Barge via SPY_OPTS)."""
    while True:
        try:
            for b in await loop.run_in_executor(None, odoo.pending_barges):
                try:
                    opts = {'listen': 'q', 'whisper': 'qw', 'barge': 'qB'}.get(b['mode'], 'q')
                    ch = await ari.originate_dialplan(
                        f"PJSIP/{b['supervisor_ext']}", SPY_CONTEXT, SPY_EXTEN, CALLER_ID,
                        {'SPY_TARGET': f"PJSIP/{b['agent_ext']}", 'SPY_OPTS': opts})
                    await loop.run_in_executor(
                        None, odoo.set_barge, b['id'],
                        {'state': 'active', 'external_channel_id': ch['id']})
                    _log.info('barge %s: %s %s PJSIP/%s',
                              b['id'], b['supervisor_ext'], b['mode'], b['agent_ext'])
                except Exception as e:
                    _log.exception('barge originate failed for %s', b['id'])
                    await loop.run_in_executor(
                        None, odoo.set_barge, b['id'],
                        {'state': 'failed', 'error': str(e)[:200]})
            for b in await loop.run_in_executor(None, odoo.stopping_barges):
                try:
                    if b.get('external_channel_id'):
                        await ari.hangup(b['external_channel_id'])
                except Exception:
                    _log.exception('barge stop hangup failed for %s', b['id'])
                finally:
                    await loop.run_in_executor(None, odoo.set_barge, b['id'], {'state': 'ended'})
        except Exception:
            _log.exception('barge poll loop error')
        await asyncio.sleep(POLL_INTERVAL)


async def _start_blind(odoo, ari, loop, t, cust_cid, info):
    call_id = info['call_id']
    agent_vars = {'PJSIP_HEADER(add,X-Voip-Call-Id)': str(call_id)}
    tach = await ari.originate(t['target_endpoint'], 'transfer', CALLER_ID, agent_vars)
    TRANSFER_PENDING[tach['id']] = {
        'kind': 'blind', 'transfer_id': t['id'], 'call_id': call_id, 'customer_cid': cust_cid,
        'bridge_id': info.get('bridge_id'), 'orig_agent_cid': info.get('agent_cid'),
        'orig_session_id': info.get('session_id'), 'target_session_id': t.get('target_session_id'),
    }
    _log.info('blind transfer %s: originated %s for call %s',
              t['id'], t['target_endpoint'], call_id)


async def _start_attended(odoo, ari, loop, t, cust_cid, info):
    """Put the caller on hold, move the current agent into a consult bridge, and
    ring the target there. Completion/cancel happens on the agent's decision."""
    call_id = info['call_id']
    B = info.get('bridge_id')
    A = info.get('agent_cid')
    consult = await ari.create_bridge()
    try:
        await ari.moh_start(B)                 # caller on hold (best-effort)
        await ari.remove_from_bridge(B, A)     # move the agent out to consult
        await ari.add_to_bridge(consult['id'], A)
    except Exception:
        _log.exception('attended setup failed for %s — restoring', t['id'])
        try:
            await ari.moh_stop(B)
            await ari.add_to_bridge(B, A)
            await ari.destroy_bridge(consult['id'])
        except Exception:
            pass
        raise
    agent_vars = {'PJSIP_HEADER(add,X-Voip-Call-Id)': str(call_id)}
    tach = await ari.originate(t['target_endpoint'], 'consult', CALLER_ID, agent_vars)
    TRANSFER_PENDING[tach['id']] = {
        'kind': 'consult', 'transfer_id': t['id'], 'call_id': call_id, 'customer_cid': cust_cid,
        'bridge_id': B, 'consult_bridge_id': consult['id'], 'orig_agent_cid': A,
        'orig_session_id': info.get('session_id'), 'target_session_id': t.get('target_session_id'),
    }
    _log.info('attended transfer %s: consulting %s for call %s (caller on hold)',
              t['id'], t['target_endpoint'], call_id)


async def _complete_attended(odoo, ari, loop, t):
    c = CONSULT.get(t['id'])
    if not c:
        await loop.run_in_executor(None, odoo.set_transfer, t['id'],
            {'state': 'failed', 'error': 'consult context lost'})
        return
    if not c.get('target_cid'):
        return  # target not on the consult yet — try again next tick
    T, B, A = c['target_cid'], c['bridge_id'], c['orig_agent_cid']
    try:
        await ari.remove_from_bridge(c['consult_bridge_id'], T)
        await ari.moh_stop(B)
        await ari.add_to_bridge(B, T)          # target now with the caller
        AGENT_ACTIVE.pop(A, None)              # so the old agent's end won't kill the caller
        await ari.hangup(A)
        live = LIVE.get(c['customer_cid'])
        if live:
            live['agent_cid'] = T
            live['session_id'] = c.get('target_session_id')
        AGENT_ACTIVE[T] = c['customer_cid']
        if c.get('orig_session_id'):
            await loop.run_in_executor(None, odoo.set_agent, c['orig_session_id'],
                {'state': 'ready', 'current_call_id': False})
        if c.get('target_session_id'):
            await loop.run_in_executor(None, odoo.set_agent, c['target_session_id'],
                {'state': 'on_call', 'current_call_id': c['call_id']})
        await loop.run_in_executor(None, odoo.set_call, c['call_id'],
            {'dialer_agent_session_id': c.get('target_session_id')})
        await ari.destroy_bridge(c['consult_bridge_id'])
        await loop.run_in_executor(None, odoo.set_transfer, t['id'], {'state': 'done'})
        _log.info('attended transfer %s completed — call %s handed to %s',
                  t['id'], c['call_id'], T)
    except Exception:
        _log.exception('attended complete failed for %s', t['id'])
        await loop.run_in_executor(None, odoo.set_transfer, t['id'],
            {'state': 'failed', 'error': 'complete failed'})
    finally:
        CONSULT.pop(t['id'], None)


async def _cancel_attended(odoo, ari, loop, t):
    c = CONSULT.get(t['id'])
    if c:
        A, B = c['orig_agent_cid'], c['bridge_id']
        for coro in (
            lambda: ari.hangup(c['target_cid']) if c.get('target_cid') else None,
            lambda: ari.remove_from_bridge(c['consult_bridge_id'], A),
            lambda: ari.add_to_bridge(B, A),      # agent back with the caller
            lambda: ari.moh_stop(B),
            lambda: ari.destroy_bridge(c['consult_bridge_id']),
        ):
            try:
                res = coro()
                if res is not None:
                    await res
            except Exception:
                pass
        CONSULT.pop(t['id'], None)
    await loop.run_in_executor(None, odoo.set_transfer, t['id'], {'state': 'cancelled'})
    _log.info('attended transfer %s cancelled — agent back with caller', t['id'])


async def poll_transfers(odoo, ari, loop):
    """Every tick: start requested transfers (blind or attended), and act on
    attended Complete/Cancel decisions. Requests are claimed (-> 'active') before
    any ARI work so a slow tick can't start them twice."""
    while True:
        try:
            for t in await loop.run_in_executor(None, odoo.pending_transfers):
                call_id = t['call_id'][0] if t.get('call_id') else None
                cust_cid = next((cid for cid, info in LIVE.items()
                                 if info.get('call_id') == call_id), None)
                if not cust_cid:
                    await loop.run_in_executor(None, odoo.set_transfer, t['id'],
                        {'state': 'failed', 'error': 'call not live on this bridge'})
                    continue
                # Claim first, then do the ARI work.
                await loop.run_in_executor(None, odoo.set_transfer, t['id'], {'state': 'active'})
                try:
                    if t.get('mode') == 'attended':
                        await _start_attended(odoo, ari, loop, t, cust_cid, LIVE[cust_cid])
                    else:
                        await _start_blind(odoo, ari, loop, t, cust_cid, LIVE[cust_cid])
                except Exception as e:
                    _log.exception('transfer start failed for %s', t['id'])
                    await loop.run_in_executor(None, odoo.set_transfer, t['id'],
                        {'state': 'failed', 'error': str(e)[:200]})
            for t in await loop.run_in_executor(None, odoo.deciding_transfers):
                if t.get('state') == 'completing':
                    await _complete_attended(odoo, ari, loop, t)
                elif t.get('state') == 'cancelling':
                    await _cancel_attended(odoo, ari, loop, t)
        except Exception:
            _log.exception('transfer poll loop error')
        await asyncio.sleep(POLL_INTERVAL)


async def handle_events(odoo, ari, loop):
    """Consume ARI WebSocket events: bridge answered humans to agents; finalize
    on hangup."""
    ws_url = f'{ARI_URL.replace("http", "ws")}/ari/events?app={ARI_APP}&subscribeAll=true'
    # Reconnect forever: when Asterisk restarts the socket closes and the old
    # code simply returned, leaving the bridge "up" but deaf (no ARI app).
    delay = 2
    while True:
        try:
            async with aiohttp.ClientSession() as s:
                async with s.ws_connect(ws_url, auth=aiohttp.BasicAuth(ARI_USER, ARI_PASS)) as ws:
                    _log.info('ARI websocket connected')
                    delay = 2  # healthy again: reset backoff
                    async for msg in ws:
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            continue
                        ev = json.loads(msg.data)
                        kind = ev.get('type')
                        ch = ev.get('channel', {})
                        cid = ch.get('id')

                        if kind == 'ChannelDtmfReceived':
                            if cid in IVR:
                                await ivr_digit(odoo, ari, loop, cid, ev.get('digit') or '')
                            continue
                        if kind == 'PlaybackFinished':
                            pb = ev.get('playback', {})
                            pcid = (pb.get('target_uri') or '').replace('channel:', '')
                            call = IVR.get(pcid)
                            # Only the playback this call is on now: one that
                            # a key cut short was already dealt with.
                            if call and call.get('playback') == pb.get('id'):
                                await ivr_after_playback(odoo, ari, loop, pcid)
                            continue

                        if kind == 'StasisStart':
                            role = (ev.get('args') or [''])[0]
                            if role == 'inbound' and (ev.get('args') or ['', ''])[1:2] == ['h']:
                                # The dialplan's hang-up extension, not a call.
                                continue
                            if role == 'inbound':
                                # A call from the trunk: a flow answers it, or
                                # it goes back to the dialplan to ring phones.
                                await ivr_start(odoo, ari, loop, ev, cid)
                                continue
                            if role == 'outbound':
                                # Customer answered. Decide bridge vs abandon.
                                info = LIVE.get(cid)
                                if not info:
                                    continue
                                amd = await ari.get_var(cid, 'AMDSTATUS')  # HUMAN/MACHINE/NOTSURE/None
                                ext = info.get('pre_ext')          # progressive pre-assignment
                                session_id = info.get('session_id')
                                if not ext:                        # predictive: pick on answer
                                    picked = await loop.run_in_executor(
                                        None, odoo.ready_agent, info['campaign_id'])
                                    if picked:
                                        ext, session_id = picked['ext'], picked['session_id']
                                if amd == 'MACHINE' or not ext:
                                    # Machine, or no agent free (over-dial) => abandoned.
                                    await ari.hangup(cid)
                                    await loop.run_in_executor(None, odoo.set_call, info['call_id'],
                                                               {'state': 'cancelled'})
                                    if info.get('session_id'):
                                        await loop.run_in_executor(
                                            None, odoo.set_agent, info['session_id'],
                                            {'state': 'ready', 'current_call_id': False})
                                    continue
                                # Bridge the customer now; add the agent when IT answers.
                                bridge = await ari.create_bridge()
                                await ari.add_to_bridge(bridge['id'], cid)
                                info['bridge_id'] = bridge['id']
                                info['session_id'] = session_id
                                agent_vars = {'PJSIP_HEADER(add,X-Voip-Call-Id)': str(info['call_id'])}
                                try:
                                    ach = await ari.originate(f'PJSIP/{ext}', 'agent', CALLER_ID, agent_vars)
                                except Exception:
                                    _log.exception('agent originate failed; dropping call')
                                    await ari.hangup(cid)
                                    await loop.run_in_executor(None, odoo.set_call, info['call_id'],
                                                               {'state': 'cancelled'})
                                    if session_id:
                                        await loop.run_in_executor(
                                            None, odoo.set_agent, session_id,
                                            {'state': 'ready', 'current_call_id': False})
                                    continue
                                info['agent_cid'] = ach['id']
                                AGENT_PENDING[ach['id']] = {'bridge_id': bridge['id'], 'customer_cid': cid}
                                _log.info('customer %s bridged; agent %s originated (call %s)',
                                          cid, ach['id'], info['call_id'])
                                await loop.run_in_executor(None, odoo.set_call, info['call_id'],
                                                           {'state': 'in_progress'})
                                await loop.run_in_executor(
                                    None, odoo.set_agent, session_id,
                                    {'state': 'on_call', 'current_call_id': info['call_id']})
                            elif role == 'agent':
                                # Agent leg answered (entered Stasis) — join it to the bridge.
                                pend = AGENT_PENDING.pop(cid, None)
                                _log.info('agent StasisStart %s (pending=%s)', cid, bool(pend))
                                if pend:
                                    AGENT_ACTIVE[cid] = pend['customer_cid']
                                    try:
                                        await ari.add_to_bridge(pend['bridge_id'], cid)
                                        _log.info('agent %s joined bridge %s', cid, pend['bridge_id'])
                                    except Exception:
                                        _log.exception('add agent to bridge failed')
                                        await ari.hangup(cid)
                                        await ari.hangup(pend['customer_cid'])

                            elif role == 'transfer':
                                # Blind transfer: the target agent answered. Join it to the
                                # customer's existing bridge, then drop the original agent
                                # WITHOUT tearing down the customer.
                                pend = TRANSFER_PENDING.pop(cid, None)
                                _log.info('transfer StasisStart %s (pending=%s)', cid, bool(pend))
                                if not pend:
                                    continue
                                try:
                                    await ari.add_to_bridge(pend['bridge_id'], cid)
                                    orig = pend.get('orig_agent_cid')
                                    if orig:
                                        # Remove from AGENT_ACTIVE first so its StasisEnd
                                        # won't hang up the (now transferred) customer.
                                        AGENT_ACTIVE.pop(orig, None)
                                        await ari.hangup(orig)
                                    # Re-point the live maps to the new agent.
                                    live = LIVE.get(pend['customer_cid'])
                                    if live:
                                        live['agent_cid'] = cid
                                        live['session_id'] = pend.get('target_session_id')
                                    AGENT_ACTIVE[cid] = pend['customer_cid']
                                    # Odoo bookkeeping: free the old agent, bind the new one.
                                    if pend.get('orig_session_id'):
                                        await loop.run_in_executor(
                                            None, odoo.set_agent, pend['orig_session_id'],
                                            {'state': 'ready', 'current_call_id': False})
                                    if pend.get('target_session_id'):
                                        await loop.run_in_executor(
                                            None, odoo.set_agent, pend['target_session_id'],
                                            {'state': 'on_call', 'current_call_id': pend['call_id']})
                                    await loop.run_in_executor(
                                        None, odoo.set_call, pend['call_id'],
                                        {'dialer_agent_session_id': pend.get('target_session_id')})
                                    await loop.run_in_executor(
                                        None, odoo.set_transfer, pend['transfer_id'], {'state': 'done'})
                                    _log.info('transfer %s: agent %s took call %s',
                                              pend['transfer_id'], cid, pend['call_id'])
                                except Exception:
                                    _log.exception('transfer completion failed')
                                    await ari.hangup(cid)
                                    await loop.run_in_executor(
                                        None, odoo.set_transfer, pend['transfer_id'],
                                        {'state': 'failed', 'error': 'bridge failed'})

                            elif role == 'consult':
                                # Attended transfer: the target answered the consult leg.
                                pend = TRANSFER_PENDING.pop(cid, None)
                                _log.info('consult StasisStart %s (pending=%s)', cid, bool(pend))
                                if not pend:
                                    continue
                                try:
                                    await ari.add_to_bridge(pend['consult_bridge_id'], cid)
                                    CONSULT[pend['transfer_id']] = dict(pend, target_cid=cid)
                                    await loop.run_in_executor(
                                        None, odoo.set_transfer, pend['transfer_id'],
                                        {'state': 'consulting'})
                                    _log.info('attended transfer %s: consult up (target %s)',
                                              pend['transfer_id'], cid)
                                except Exception:
                                    _log.exception('consult join failed')
                                    await ari.hangup(cid)
                                    await loop.run_in_executor(
                                        None, odoo.set_transfer, pend['transfer_id'],
                                        {'state': 'failed', 'error': 'consult bridge failed'})

                        elif kind in ('StasisEnd', 'ChannelDestroyed'):
                            _log.info('%s %s', kind, cid)
                            if await ivr_end(odoo, loop, cid):
                                continue
                            # A transfer target that never answered/joined — fail the
                            # transfer and leave the original call untouched.
                            tpend = TRANSFER_PENDING.pop(cid, None)
                            if tpend:
                                _log.info('transfer %s: target %s gone before joining',
                                          tpend['transfer_id'], cid)
                                if tpend.get('kind') == 'consult':
                                    # Undo the hold/consult so the original call resumes.
                                    for coro in (
                                        lambda: ari.remove_from_bridge(
                                            tpend['consult_bridge_id'], tpend['orig_agent_cid']),
                                        lambda: ari.add_to_bridge(
                                            tpend['bridge_id'], tpend['orig_agent_cid']),
                                        lambda: ari.moh_stop(tpend['bridge_id']),
                                        lambda: ari.destroy_bridge(tpend['consult_bridge_id']),
                                    ):
                                        try:
                                            await coro()
                                        except Exception:
                                            pass
                                await loop.run_in_executor(
                                    None, odoo.set_transfer, tpend['transfer_id'],
                                    {'state': 'failed', 'error': 'target did not answer'})
                                continue
                            # Agent leg gone => hang up the customer (which finalizes below).
                            cust = AGENT_ACTIVE.pop(cid, None)
                            AGENT_PENDING.pop(cid, None)
                            if cust:
                                await ari.hangup(cust)
                            info = LIVE.pop(cid, None)
                            if not info:
                                continue
                            # Customer leg gone => tear down the agent leg + finalize.
                            if info.get('agent_cid'):
                                await ari.hangup(info['agent_cid'])
                            if info.get('session_id'):
                                await loop.run_in_executor(
                                    None, odoo.set_agent, info['session_id'],
                                    {'state': 'wrap', 'current_call_id': False})
                            if info.get('bridge_id'):
                                # Reached an agent — a real contact. The agent sets the
                                # actual disposition during wrap-up.
                                state, outcome = 'completed', 'completed'
                            else:
                                # Never connected — classify from the hangup cause.
                                cause = (ev.get('cause_txt') or '').lower()
                                if 'busy' in cause:
                                    state, outcome = 'busy', 'busy'
                                elif 'no answer' in cause or 'no user' in cause or 'unavailable' in cause:
                                    state, outcome = 'no_answer', 'no_answer'
                                else:
                                    state, outcome = 'failed', 'failed'
                            end_ts = datetime.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
                            await loop.run_in_executor(
                                None, odoo.set_call, info['call_id'],
                                {'state': state, 'end_time': end_ts})  # duration auto-fills
                            await loop.run_in_executor(None, odoo.register_result, info['contact_id'], outcome)

            _log.warning('ARI websocket closed; reconnecting in %ss', delay)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _log.warning('ARI websocket unavailable (%s); retrying in %ss', e, delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


async def main():
    loop = asyncio.get_running_loop()
    odoo = await loop.run_in_executor(None, Odoo)
    async with aiohttp.ClientSession() as s:
        ari = Ari(s)
        await asyncio.gather(
            poll_odoo(odoo, ari, loop),
            poll_barges(odoo, ari, loop),
            poll_transfers(odoo, ari, loop),
            handle_events(odoo, ari, loop),
        )


if __name__ == '__main__':
    asyncio.run(main())
