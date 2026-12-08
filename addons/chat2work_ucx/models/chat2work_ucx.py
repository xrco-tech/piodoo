# -*- coding: utf-8 -*-
"""Chat2Work activity on the candidate's UCX conversation.

Each candidate's contact gets one open comm.conversation (an open one is
reused, so Chat2Work entries sit in the same thread as the person's other
messages), and Chat2Work's log hooks become comm.interaction rows on it.
"""

import logging
import re

from odoo import SUPERUSER_ID, fields, models

from odoo.addons.chat2work.models.chat2work_ussd import msisdn_variants

_logger = logging.getLogger(__name__)

DEFAULT_STATUS = {'inbound': 'received', 'outbound': 'sent'}
# Meta's statuses, in the order they happen; a late webhook never moves one back.
WA_STATUS_RANK = {'sent': 1, 'delivered': 2, 'read': 3, 'failed': 4}
OPEN_STATES = ('open', 'waiting', 'handoff')
# A numbered line of a USSD screen: "1. Create Profile".
USSD_OPTION = re.compile(r'^(\d)\. (.+)$')


def ussd_turns(transcript):
    """A USSD transcript as the turns of a conversation: each screen with its
    prompt, its numbered options and the one that was picked, then the reply.

    [{'dir': 'out', 'at', 'prompt', 'options': [[key, label], ...], 'picked': key or False},
     {'dir': 'in', 'at', 'text'}, ...]

    'at' is when the screen was shown or the reply came in, so the workspace
    can say how long the session took.
    """
    turns = []
    for entry in transcript:
        if entry['dir'] == 'outbound':
            prompt, options = [], []
            for line in (entry['text'] or '').split('\n'):
                option = USSD_OPTION.match(line)
                if option:
                    options.append([option.group(1), option.group(2)])
                else:
                    prompt.append(line)
            turns.append({'dir': 'out', 'at': entry.get('at') or False, 'prompt': '\n'.join(prompt),
                          'options': options, 'picked': False})
            continue
        text = entry['text']
        screen = turns[-1] if turns and turns[-1]['dir'] == 'out' else None
        key = entry.get('key')
        if screen and key and key in dict(screen['options']):
            screen['picked'] = key
            text = dict(screen['options'])[key]      # the screen above already says what was asked
        turns.append({'dir': 'in', 'at': entry.get('at') or False, 'text': text})
    return turns


class Chat2workCandidateUcx(models.Model):
    _inherit = 'chat2work.candidate'

    c2w_created_partner = fields.Boolean(
        'Contact Created by Chat2Work', readonly=True, copy=False,
        help="The contact was made for this candidate, so deleting the candidate deletes it too.")

    def _c2w_contact_partner(self):
        return self._c2w_ucx_partner()

    def _c2w_ucx_partner(self):
        """The candidate's contact, created now if they don't have one (they've
        consented by the time they're a candidate)."""
        self.ensure_one()
        rec = self.sudo()
        if rec.partner_id:
            return rec.partner_id
        Partner = self.env['res.partner'].sudo()
        partner = Partner.browse()
        if rec.phone:
            variants = msisdn_variants(rec.phone)
            partner = Partner.search(['|', ('mobile', 'in', variants), ('phone', 'in', variants)], limit=1)
        if not partner:
            partner = Partner.create({
                'name': rec.name or 'Chat2Work %s' % rec._c2w_display_phone(),
                'mobile': rec.phone or False,
            })
            rec.c2w_created_partner = True
        rec.partner_id = partner
        return partner

    def _c2w_ucx_conversation(self, channel):
        partner = self._c2w_ucx_partner()
        Conversation = self.env['comm.conversation'].sudo()
        conversation = Conversation.search([
            ('partner_id', '=', partner.id), ('lifecycle_state', 'in', OPEN_STATES),
        ], order='last_activity_at desc', limit=1)
        if conversation:
            conversation.touch()
            return conversation
        return Conversation.create({
            'partner_id': partner.id,
            'primary_channel_id': channel.id,
            'campaign_id': 'chat2work',
        })

    def _c2w_ucx_log(self, channel_code, entries):
        """Write [{'dir', 'text', 'at'?, 'status'?, 'wa'?, 'session'?}] to the candidate's
        conversation. Never raises: the log must not break the flow."""
        self.ensure_one()
        if not entries:
            return
        try:
            with self.env.cr.savepoint():
                channel = self.env['comm.channel'].sudo().search([('code', '=', channel_code)], limit=1)
                if not channel:
                    _logger.warning("chat2work_ucx: no comm.channel %r; not logged", channel_code)
                    return
                conversation = self._c2w_ucx_conversation(channel)
                WaMessage = self.env['whatsapp.message'].sudo()
                sender = self._c2w_ucx_sender()
                vals_list = []
                for entry in entries:
                    source = WaMessage.search([('message_id', '=', entry['wa'])], limit=1) \
                        if entry.get('wa') else WaMessage
                    # An incoming message a flow already put on the timeline is not added twice.
                    if source and entry['dir'] == 'inbound' and self.env['comm.interaction'].sudo().search_count([
                            ('source_model', '=', source._name), ('source_id', '=', source.id),
                            ('conversation_id.partner_id', '=', conversation.partner_id.id)], limit=1):
                        continue
                    vals_list.append({
                        'conversation_id': conversation.id,
                        'channel_id': channel.id,
                        'direction': entry['dir'],
                        'at': entry.get('at') or fields.Datetime.now(),
                        'raw_body': entry['text'],
                        'rendered_body': entry['text'],
                        'status': entry.get('status') or DEFAULT_STATUS[entry['dir']],
                        'source_model': source._name if source else False,
                        'source_id': source.id or False,
                        'c2w_session': entry.get('session') or False,
                        'c2w_sender': sender if entry['dir'] == 'outbound' else False,
                    })
                if vals_list:
                    self.env['comm.interaction'].sudo().create(vals_list)
        except Exception:
            _logger.exception("chat2work_ucx: couldn't log %s activity for candidate %s", channel_code, self.id)

    def _c2w_ucx_sender(self):
        """Who is sending right now: 'agent' when a signed-in Chat2Work agent
        is doing it (the reply box, the Send a Message form, a button), 'auto'
        when Chat2Work does it by itself (the bot, a scheduled job, a webhook)."""
        user = self.env.user
        if self.env.uid == SUPERUSER_ID or user._is_public() or not user.has_group('chat2work.group_agent'):
            return 'auto'
        return 'agent'

    def _c2w_log_session(self, channel, transcript):
        super()._c2w_log_session(channel, transcript)
        self.ensure_one()
        if channel != 'ussd':
            self._c2w_ucx_log(channel, transcript)
            return
        # USSD screens are short-lived menus: one entry per session reads better.
        # The body is the short form; the screens and replies go with it, so the
        # workspace can show the session as a conversation.
        choices = [e['text'] for e in transcript if e['dir'] == 'inbound']
        result = next((e['text'] for e in reversed(transcript) if e['dir'] == 'outbound'), '')
        body = 'USSD session: %s\nResult: %s' % (' › '.join(choices) or 'no choices made', result)
        self._c2w_ucx_log('ussd', [{'dir': 'inbound', 'text': body, 'at': transcript[0].get('at'),
                                    'session': ussd_turns(transcript)}])

    def _c2w_erase_extra(self):
        """Remove the Chat2Work conversations, and the contact if Chat2Work made
        it. A conversation the person also used for other things is left alone."""
        super()._c2w_erase_extra()
        for rec in self.sudo():
            partner = rec.partner_id
            if not partner:
                continue
            self.env['comm.conversation'].sudo().with_context(active_test=False).search([
                ('partner_id', '=', partner.id), ('campaign_id', '=', 'chat2work'),
            ]).unlink()
            if not rec.c2w_created_partner:
                continue
            rec.partner_id = False
            try:
                with self.env.cr.savepoint():
                    partner.unlink()
            except Exception:
                # Referenced elsewhere: strip the personal details instead.
                partner.write({'name': 'Deleted Chat2Work candidate', 'mobile': False, 'phone': False,
                               'email': False, 'active': False})

    def _c2w_log_event(self, channel, direction, body, status=None, wa_message_id=None):
        super()._c2w_log_event(channel, direction, body, status, wa_message_id)
        for rec in self:
            rec._c2w_ucx_log(channel, [{'dir': direction, 'text': body, 'status': status, 'wa': wa_message_id}])


class CommInteractionChat2work(models.Model):
    _inherit = 'comm.interaction'

    c2w_sender = fields.Selection(
        [('agent', 'An agent'), ('auto', 'Chat2Work by itself')], 'Sent By', readonly=True,
        help="Who sent a Chat2Work message. Empty on messages from before this was recorded, and on ones that came in.")
    c2w_session = fields.Json(
        'Chat2Work Session', readonly=True,
        help="The screens shown and the replies given in a Chat2Work USSD session. ID numbers are never kept.")


class WhatsAppMessageUcxStatus(models.Model):
    """Keep Chat2Work's WhatsApp entries on the timeline at Meta's latest status."""
    _inherit = 'whatsapp.message'

    def write(self, vals):
        res = super().write(vals)
        status = vals.get('message_status')
        if status in WA_STATUS_RANK and self.ids:
            interactions = self.env['comm.interaction'].sudo().search([
                ('source_model', '=', 'whatsapp.message'), ('source_id', 'in', self.ids),
            ])
            interactions.filtered(
                lambda i: WA_STATUS_RANK.get(i.status, 0) < WA_STATUS_RANK[status]
            ).write({'status': status})
        return res
