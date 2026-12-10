# -*- coding: utf-8 -*-
"""One phone call answered by a flow.

The phone exchange (services/dialer_ari) asks three things: what to play when
a call comes in, what to play after a key, and what to play after silence.
Each answer is a turn: the sounds to play, whether to wait for a key after
them, and how long. A call that is not waited on is hung up after the sounds.

Each call is its own conversation, like a USSD session.
"""
import logging

from odoo import api, fields, models

from .comm_voip_prompt import LANGUAGES, lang_code

_logger = logging.getLogger(__name__)

WAITS = ('menu', 'input')
# A menu is said three times at most: once, and twice more after no key or a
# wrong one.
MAX_TRIES = 2
KEY_WAIT = 6
DIGITS_WAIT = 4


class CommVoipIvrSession(models.Model):
    _name = 'comm.voip.ivr.session'
    _description = 'Call answered by a flow'
    _order = 'id desc'
    _rec_name = 'from_number'

    channel_ref = fields.Char(required=True, index=True,
        help="The exchange's own name for the call.")
    account_id = fields.Many2one('comm.voip.account', 'Line', ondelete='set null', index=True)
    bot_id = fields.Many2one('comm.bot', 'Flow', ondelete='set null', index=True)
    conversation_id = fields.Many2one('comm.conversation', ondelete='set null')
    partner_id = fields.Many2one('res.partner', 'Contact', ondelete='set null')
    from_number = fields.Char('Caller', index=True)
    to_number = fields.Char('Number called')
    language = fields.Selection([(code, v[0]) for code, v in LANGUAGES.items()], default='en')
    after_hours = fields.Boolean()
    keys = fields.Char('Keys pressed', default='')
    tries = fields.Integer(default=0)
    last_play = fields.Json(default=list)
    last_digits = fields.Char(default='one')
    outcome = fields.Selection([
        ('open', 'On the call'),
        ('completed', 'Reached the end'),
        ('callback', 'Asked for a call back'),
        ('hangup', 'Hung up'),
        ('no_key', 'No key pressed'),
        ('closed', 'Called after hours'),
        ('error', 'Error'),
    ], default='open', required=True, index=True)
    how_ended = fields.Char('How it ended')
    duration = fields.Integer('Length (s)')
    duration_display = fields.Char('Length', compute='_compute_duration_display')
    callback_ids = fields.One2many('comm.voip.callback', 'session_id')

    @api.depends('duration')
    def _compute_duration_display(self):
        for session in self:
            seconds = session.duration or 0
            session.duration_display = '%d:%02d' % (seconds // 60, seconds % 60)

    # ── What the exchange asks ───────────────────────────────────────────

    @api.model
    def ivr_start(self, channel_ref, from_number, to_number):
        """A call came in. False when no flow answers this line (the exchange
        then rings the phones as before), else the first turn."""
        try:
            account = self.env['comm.voip.account']._ivr_for_number(to_number)
            bot = account.ivr_bot_ids[:1]
            if not bot or not bot.entry_step_id:
                return False
            session = self.sudo()._open(channel_ref, account, bot, from_number, to_number)
            if session.after_hours:
                return session._closed_turn()
            return session._turn(None)
        except Exception:
            _logger.exception('call menu: could not answer %r', channel_ref)
            return False

    @api.model
    def ivr_key(self, channel_ref, key):
        """The caller pressed a key, or several ended by #."""
        session = self.sudo()._live(channel_ref)
        if not session:
            return self._reply([], False)
        try:
            session.keys = ' '.join(filter(None, [session.keys, key]))
            if session.after_hours:
                return session._closed_key(key)
            return session._turn(key)
        except Exception:
            _logger.exception('call menu: call %r failed on a key', channel_ref)
            session._end('error', 'Error')
            return self._reply([], False)

    @api.model
    def ivr_silence(self, channel_ref):
        """Nothing was pressed in time."""
        session = self.sudo()._live(channel_ref)
        if not session:
            return self._reply([], False)
        try:
            session.tries += 1
            if session.tries > MAX_TRIES:
                return session._give_up()
            return self._reply(session.last_play or [], True, session.last_digits)
        except Exception:
            _logger.exception('call menu: call %r failed on silence', channel_ref)
            session._end('error', 'Error')
            return self._reply([], False)

    @api.model
    def ivr_end(self, channel_ref, seconds=None):
        """The call is over, whoever ended it."""
        session = self.sudo().search([('channel_ref', '=', channel_ref)], limit=1)
        if not session:
            return False
        if seconds:
            session.duration = int(seconds)
        if session.outcome == 'open':
            step = session.conversation_id.current_step_id
            session._end('hangup', 'Hung up at: %s' % step.name if step else 'Hung up')
        return True

    # ── A call ───────────────────────────────────────────────────────────

    @api.model
    def _live(self, channel_ref):
        return self.search([('channel_ref', '=', channel_ref),
                            ('outcome', '=', 'open')], limit=1)

    @api.model
    def _reply(self, play, wait, digits='one'):
        return {'play': [key for key in play if key], 'wait': bool(wait),
                'digits': digits, 'timeout': DIGITS_WAIT if digits == 'many' else KEY_WAIT}

    @api.model
    def _open(self, channel_ref, account, bot, from_number, to_number):
        channel = self.env['comm.channel'].get_by_code('voip')
        after_hours = not account._ivr_open_now()
        vals = {
            'channel_ref': channel_ref,
            'account_id': account.id,
            'bot_id': bot.id,
            'from_number': from_number,
            'to_number': to_number,
            'language': lang_code(bot.default_language),
            'after_hours': after_hours,
        }
        partner = self._caller(from_number)
        vals['partner_id'] = partner.id
        if not after_hours:
            conversation = self.env['comm.conversation'].create({
                'partner_id': partner.id,
                'bot_id': bot.id,
                'primary_channel_id': channel.id,
                'current_step_id': bot.entry_step_id.id,
                'lifecycle_state': 'open',
            })
            self.env['comm.conversation.leg'].create({
                'conversation_id': conversation.id,
                'channel_id': channel.id,
                'external_session_id': channel_ref,
            })
            vals['conversation_id'] = conversation.id
        return self.create(vals)

    @api.model
    def _caller(self, number):
        """The contact for the number a call came from. The exchange gives
        it as dialled in South Africa (082…), contacts keep it as +27 82…, so
        the match is on the last nine digits. A caller who withholds the
        number is one shared contact."""
        Partner = self.env['res.partner'].sudo()
        digits = ''.join(c for c in (number or '') if c.isdigit())
        if len(digits) < 9:
            name = 'Caller with no number'
            return Partner.search([('name', '=', name)], limit=1) or Partner.create({'name': name})
        tail = digits[-9:]
        partner = Partner.search(['|', ('mobile', '=like', '%' + tail),
                                  ('phone', '=like', '%' + tail)], limit=1)
        if partner:
            return partner
        local = len(digits) == 10 and digits[0] == '0' or digits[:2] == '27'
        mobile = '+27' + tail if local else '+' + digits
        return Partner.create({'name': mobile, 'mobile': mobile})

    def _end(self, outcome, how):
        self.ensure_one()
        conversation = self.conversation_id
        if conversation and conversation.lifecycle_state not in ('closed', 'timeout'):
            conversation.close(outcome=conversation.outcome or outcome)
        self.write({'outcome': outcome, 'how_ended': how})

    def _say(self, text):
        """The sound for a line that belongs to the line, not to a step."""
        return self.env['comm.voip.prompt']._speak(text, self.language).key

    def _sound(self, interaction):
        """The sound for something the flow said: the recording on its step
        when there is one, else the computer voice reading it."""
        Prompt = self.env['comm.voip.prompt']
        step = interaction.step_id
        recording = Prompt._recording(step, lang_code(step.bot_id.default_language)) \
            if step else Prompt
        if recording:
            return recording.key
        language = lang_code(step.bot_id.default_language) if step else self.language
        return Prompt._speak(interaction.rendered_body, language).key

    def _callback(self):
        self.ensure_one()
        return self.env['comm.voip.callback'].create({
            'number': self.from_number or 'Number withheld',
            'partner_id': self.partner_id.id,
            'language': self.language,
            'account_id': self.account_id.id,
            'session_id': self.id,
            'after_hours': self.after_hours,
        })

    # ── One turn of the flow ─────────────────────────────────────────────

    def _turn(self, typed):
        """Run the flow as far as it goes on the key pressed, and say what to
        play. `typed` is None when the call has just been answered."""
        self.ensure_one()
        conversation = self.conversation_id
        if not conversation:
            self._end('error', 'Error')
            return self._reply([], False)
        leg = conversation.leg_ids.filtered(lambda l: not l.closed_at)[:1]
        seen = conversation.interaction_ids.ids
        # Nobody waits on the line for an AI to think: AI steps are not run.
        Exec = self.env['comm.chatbot.executor'].with_context(comm_chatbot_skip_llm=True)
        step = conversation.current_step_id
        if typed is not None:
            self.env['comm.interaction'].create({
                'conversation_id': conversation.id,
                'leg_id': leg.id,
                'channel_id': conversation.primary_channel_id.id,
                'direction': 'inbound',
                'raw_body': typed,
                'status': 'received',
                'step_id': step.id,
            })
            seen = conversation.interaction_ids.ids
        if typed is not None and step.kind in WAITS:
            Exec._handle_input(conversation, leg, typed)
        else:
            Exec.advance(conversation, leg)

        said = conversation.interaction_ids.filtered(
            lambda i: i.id not in seen and i.direction == 'outbound').sorted('id')
        play = [self._sound(i) for i in said]
        after = conversation.current_step_id
        handed_over = conversation.lifecycle_state == 'handoff'
        waiting = (conversation.lifecycle_state not in ('closed', 'timeout', 'handoff')
                   and after.kind in WAITS)
        if handed_over:
            # No agent's phone is rung yet: a hand-over on a call takes a
            # call back request.
            self._callback()
            if not said:
                play = [self._say(self.account_id.ivr_callback_text)]
            self._end('callback', 'Asked for a call back')
            return self._reply(play, False)
        if not waiting:
            self._end('completed', conversation.outcome or 'Reached the end: %s' % (
                said[-1:].step_id.name or step.name or ''))
            return self._reply(play, False)
        # The same menu again: a key that is not one of its choices.
        self.tries = self.tries + 1 if (typed is not None and after == step) else 0
        if self.tries > MAX_TRIES:
            return self._give_up()
        digits = 'many' if after.kind == 'input' else 'one'
        self.write({'last_play': play, 'last_digits': digits})
        return self._reply(play, True, digits)

    def _give_up(self):
        """Said three times and still no usable key."""
        self.ensure_one()
        account = self.account_id
        if self.after_hours:
            self._end('closed', 'Called after hours')
            return self._reply([], False)
        if account.ivr_no_key == 'callback':
            self._callback()
            self._end('callback', 'Asked for a call back (no key pressed)')
            return self._reply([self._say(account.ivr_callback_text)], False)
        self._end('no_key', 'No key pressed')
        return self._reply([self._say(account.ivr_goodbye_text)], False)

    # ── Outside open hours ───────────────────────────────────────────────

    def _closed_turn(self):
        self.ensure_one()
        account = self.account_id
        play = [self._say(account.ivr_closed_text)]
        if not account.ivr_closed_callback:
            self._end('closed', 'Called after hours')
            return self._reply(play, False)
        self.write({'last_play': play, 'last_digits': 'one'})
        return self._reply(play, True)

    def _closed_key(self, key):
        self.ensure_one()
        if key != '1':
            self.tries += 1
            if self.tries > MAX_TRIES:
                return self._give_up()
            return self._reply(self.last_play or [], True)
        self._callback()
        self._end('callback', 'Asked for a call back (after hours)')
        return self._reply([self._say(self.account_id.ivr_callback_text)], False)
