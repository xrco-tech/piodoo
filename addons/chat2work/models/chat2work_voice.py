# -*- coding: utf-8 -*-
"""Voice notes typed out.

A voice note sent to the Chat2Work number is typed out by Vulavula (Lelapa
AI), which hears isiZulu, Sesotho, Afrikaans and South African English, and
is given in English beside it. One request does both.

The API key is the system parameter chat2work.vulavula_api_key. Without it
nothing is sent anywhere. The audio leaves this server only when a voice note
is typed out, and what comes back is kept here so each note is sent once.
"""
import logging
import re

import requests

from odoo import _, api, fields, models

from .chat2work_ussd import msisdn_variants, normalize_msisdn

_logger = logging.getLogger(__name__)

API_KEY_PARAM = 'chat2work.vulavula_api_key'
API_URL = 'https://api.lelapa.ai/v1/transcribe/sync'
# Under the 100 seconds the public address (Cloudflare) gives a request. A
# voice note that needs longer is reported as failed and can be tried again.
TIMEOUT = 90
MAX_BYTES = 16 * 1024 * 1024  # the most WhatsApp accepts for audio
LANGUAGES = [
    ('zul', 'isiZulu'), ('sot', 'Sesotho'), ('afr', 'Afrikaans'), ('eng', 'English'), ('fra', 'French'),
]


class VoiceError(Exception):
    """Why a voice note could not be typed out, in words an agent can act on."""


def _why(status):
    if status == 401:
        return _("Vulavula did not accept the API key. An administrator needs to enter a new one.")
    if status == 429:
        return _("The Vulavula plan's calls for this month are used up, or too many were sent in one minute.")
    if status == 413:
        return _("The voice note is too big for Vulavula.")
    if status in (400, 415, 422):
        return _("Vulavula could not read this audio.")
    return _("Vulavula is not answering right now. Try again in a few minutes.")


class Chat2workVoiceText(models.Model):
    _name = 'chat2work.voice.text'
    _description = 'Chat2Work Voice Note Typed Out'
    _order = 'id desc'
    _rec_name = 'message_id'

    message_id = fields.Many2one('whatsapp.message', 'Voice Note', required=True, ondelete='cascade', index=True)
    state = fields.Selection([('done', 'Typed out'), ('failed', 'Failed')], required=True, default='failed')
    language = fields.Selection(LANGUAGES, help='The language Vulavula heard.')
    text = fields.Text('What Was Said')
    english = fields.Text('In English')
    seconds = fields.Float('Length (s)')
    error = fields.Char('Why It Failed')

    _sql_constraints = [('message_unique', 'unique(message_id)', 'A voice note is typed out once.')]

    # ── Vulavula ─────────────────────────────────────────────────────────────

    @api.model
    def _api_key(self):
        return (self.env['ir.config_parameter'].sudo().get_param(API_KEY_PARAM) or '').strip()

    @api.model
    def _enabled(self):
        return bool(self._api_key())

    @api.model
    def _call(self, name, content, mimetype):
        """Send one audio file. Returns Vulavula's answer as a dict, or raises VoiceError."""
        key = self._api_key()
        if not key:
            raise VoiceError(_("No Vulavula API key is entered."))
        try:
            response = requests.post(
                API_URL, params={'translate': 'true'}, headers={'X-CLIENT-TOKEN': key},
                files={'file': (name or 'voice-note.ogg', content, (mimetype or 'audio/ogg').split(';')[0])},
                timeout=TIMEOUT)
        except requests.Timeout:
            raise VoiceError(_("Vulavula took too long. Long or noisy voice notes can fail; try again."))
        except requests.RequestException:
            raise VoiceError(_why(0))
        if response.status_code != 200:
            _logger.warning("chat2work: Vulavula answered %s", response.status_code)
            raise VoiceError(_why(response.status_code))
        try:
            data = response.json()
        except ValueError:
            raise VoiceError(_why(0))
        if (data.get('transcription_status') or 'COMPLETED') != 'COMPLETED' or data.get('error_message'):
            raise VoiceError(_("Vulavula could not read this audio."))
        return data

    # ── A voice note ─────────────────────────────────────────────────────────

    @api.model
    def _audio(self, message):
        """The stored audio of a WhatsApp voice note. One that came in while the
        download was failing is fetched now, if WhatsApp still has it."""
        attachment = message.media_attachment_id.sudo()
        if not attachment and message.media_id:
            attachment = message._download_and_store_media(message.media_id, 'audio')
            if attachment:
                message.sudo().write({'media_attachment_id': attachment.id})
        return attachment or self.env['ir.attachment']

    @api.model
    def _type_out(self, message):
        """Type out one incoming voice note and keep the result. A note already
        typed out is not sent again; one that failed is tried again."""
        message = message.sudo()
        record = self.sudo().search([('message_id', '=', message.id)], limit=1)
        if record.state == 'done':
            return record
        vals = {'message_id': message.id, 'state': 'failed', 'error': False}
        try:
            if message.message_type != 'audio' or not message.is_incoming:
                raise VoiceError(_("This is not a voice note."))
            attachment = self._audio(message)
            content = attachment.raw
            if not content:
                raise VoiceError(_("The audio was not saved when it came in, and WhatsApp no longer has it."))
            if len(content) > MAX_BYTES:
                raise VoiceError(_("The voice note is too big for Vulavula."))
            data = self._call(attachment.name, content, attachment.mimetype)
            text = (data.get('transcription_text') or '').strip()
            if not text:
                raise VoiceError(_("Vulavula heard no words in this voice note."))
            language = data.get('language_code')
            english = (data.get('translated_text') or '').strip()
            vals.update({
                'state': 'done',
                'text': text,
                'language': language if language in dict(LANGUAGES) else False,
                # English beside English says nothing new.
                'english': english if language != 'eng' and english != text else False,
                'seconds': data.get('audio_length_seconds') or 0,
            })
        except VoiceError as error:
            vals['error'] = str(error)
        if record:
            record.write(vals)
        else:
            record = self.sudo().create(vals)
        return record

    def _card(self):
        """What a screen shows for this voice note."""
        self.ensure_one()
        return {
            'state': self.state,
            'text': self.text or '',
            'english': self.english or '',
            'language': dict(LANGUAGES).get(self.language, ''),
            'error': self.error or '',
        }


class Chat2workWaSessionVoice(models.Model):
    _inherit = 'chat2work.wa.session'

    @api.model
    def wa_note_voice(self, wa_message):
        """Put a candidate's voice note on their timeline, so an agent sees it
        came in. It is not answered here: what happens next is unchanged."""
        wa_id = re.sub(r'\D', '', wa_message.wa_id or '')
        if not wa_id:
            return False
        candidate = self.env['chat2work.candidate'].sudo().search(
            [('phone', 'in', msisdn_variants(normalize_msisdn(wa_id)))], limit=1)
        if not candidate:
            return False
        candidate._c2w_log_event('whatsapp', 'inbound', 'Voice note', None, wa_message.message_id)
        return True
