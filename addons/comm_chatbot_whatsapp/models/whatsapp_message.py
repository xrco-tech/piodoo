# -*- coding: utf-8 -*-
"""Fork inbound whatsapp.message into the comm_chatbot executor for bots
owned by the new engine. Old engine handles the rest (grandfather)."""
import logging
import re
from odoo import models, api

from .adapter import form_answers

_logger = logging.getLogger(__name__)


class WhatsappMessage(models.Model):
    _inherit = 'whatsapp.message'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        Trigger = self.env['comm.bot.trigger']
        Executor = self.env['comm.chatbot.executor']
        for msg in records:
            if not msg.is_incoming:
                continue
            token, answers = form_answers(msg)
            if token is not None:
                # A filled-in form is never typed text: it goes to the flow
                # that sent it, at the step that still waits for it, and to
                # nothing else here.
                self._route_form_answers(msg, token, answers)
                continue
            # A message starts only a bot connected to the number it came in
            # on (the default number when the message does not say which).
            account = msg.account_id or self.env['comm.whatsapp.account'].sudo().get_default()
            narrowed = {'comm_trigger_domain': [
                ('bot_id.whatsapp_account_id', '=', account.id or 0)]}
            # Only route to new engine if a comm.bot.trigger matches
            trigger = Trigger.with_context(**narrowed).find_trigger(
                'whatsapp', msg.message_body or '')
            if not trigger:
                # Also route existing open conversation → new engine
                partner_hint = msg.wa_id
                convo = self._find_open_new_engine_conversation(partner_hint)
                if not convo:
                    continue
            try:
                Executor.with_context(**narrowed).on_inbound(
                    channel_code='whatsapp',
                    source_model='whatsapp.message',
                    source_id=msg.id,
                    wa_id=msg.wa_id,
                    body=msg.message_body or '',
                    at=msg.message_timestamp,
                    external_session_id=msg.wa_id,
                )
            except Exception as e:
                _logger.warning('New-engine WA route failed for msg %s: %s',
                                msg.id, e)
        return records

    def _route_form_answers(self, msg, token, answers):
        Executor = self.env['comm.chatbot.executor']
        conversation, step = Executor.form_token_target(token)
        if not conversation or not step or conversation.current_step_id != step \
                or conversation.lifecycle_state != 'waiting' \
                or conversation.primary_channel_id.code != 'whatsapp':
            return
        # Only the person the form was sent to can answer it.
        partner = conversation.partner_id
        digits = lambda number: re.sub(r'[^0-9]', '', number or '')
        if not digits(msg.wa_id) or digits(msg.wa_id) not in (
                digits(partner.whatsapp_id), digits(partner.mobile)):
            return
        try:
            Executor.on_inbound(
                channel_code='whatsapp',
                source_model='whatsapp.message',
                source_id=msg.id,
                wa_id=msg.wa_id,
                body=msg.message_body or '',
                at=msg.message_timestamp,
                external_session_id=msg.wa_id,
                conversation=conversation,
                form=answers,
            )
        except Exception as e:
            _logger.warning('Form answers of msg %s did not reach the flow: %s',
                            msg.id, e)

    @api.model
    def _find_open_new_engine_conversation(self, wa_id):
        partner = self.env['res.partner'].sudo().search([
            '|', ('whatsapp_id', '=', wa_id), ('mobile', '=', wa_id),
        ], limit=1)
        if not partner:
            return self.env['comm.conversation']
        return self.env['comm.conversation'].sudo().search([
            ('partner_id', '=', partner.id),
            ('lifecycle_state', 'in', ('open', 'waiting')),
        ], limit=1)
