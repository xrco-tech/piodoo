# -*- coding: utf-8 -*-
"""A typed reply sent as a WhatsApp voice note.

An agent types a reply in the job seeker's language; Azure AI Speech reads it
aloud in a computer voice and it is sent as a WhatsApp voice note. The agent
hears it first. A pilot: isiZulu, Afrikaans and South African English, the
only South African languages Azure has voices for.

The key is the system parameter chat2work.azure_speech_key, the region
chat2work.azure_speech_region (southafricanorth unless set). Without a key
nothing is offered and nothing is sent anywhere. Only the typed text leaves
this server, when an agent listens to it or sends it.
"""
import logging
import re
from xml.sax.saxutils import escape, quoteattr

import requests

from odoo import _, api, models

_logger = logging.getLogger(__name__)

KEY_PARAM = 'chat2work.azure_speech_key'
REGION_PARAM = 'chat2work.azure_speech_region'
DEFAULT_REGION = 'southafricanorth'
SPEAK_URL = 'https://%s.tts.speech.microsoft.com/cognitiveservices/v1'
# Ogg/Opus, one channel: what WhatsApp needs for a voice note.
AUDIO_FORMAT = 'ogg-24khz-16bit-mono-opus'
AUDIO_TYPE = 'audio/ogg'
TIMEOUT = 30
# About a minute of speech. A voice note longer than that is not listened to.
MAX_CHARS = 900
MEDIA_URL = 'https://graph.facebook.com/v18.0/%s/media'
# code: (name, locale, voice)
VOICES = {
    'zul': ('isiZulu', 'zu-ZA', 'zu-ZA-ThandoNeural'),
    'afr': ('Afrikaans', 'af-ZA', 'af-ZA-AdriNeural'),
    'eng': ('English', 'en-ZA', 'en-ZA-LeahNeural'),
}


class SpeakError(Exception):
    """Why a reply could not be read aloud or sent, in words an agent can act on."""


def _why(status):
    if status in (401, 403):
        return _("Azure did not accept the speech key. An administrator needs to check the key and its region.")
    if status == 429:
        return _("The Azure speech plan's limit is reached. Try again in a minute.")
    if status in (400, 415):
        return _("Azure could not read this text aloud. Take out unusual symbols and try again.")
    return _("Azure's speech service is not answering right now. Try again in a few minutes.")


class Chat2workSpeak(models.AbstractModel):
    _name = 'chat2work.speak'
    _description = 'Chat2Work Reply Read Aloud'

    @api.model
    def _key(self):
        return (self.env['ir.config_parameter'].sudo().get_param(KEY_PARAM) or '').strip()

    @api.model
    def _region(self):
        region = (self.env['ir.config_parameter'].sudo().get_param(REGION_PARAM) or '').strip().lower()
        return region if re.fullmatch(r'[a-z0-9]{3,40}', region) else DEFAULT_REGION

    @api.model
    def _enabled(self):
        return bool(self._key())

    @api.model
    def _languages(self):
        return [{'code': code, 'name': name} for code, (name, _locale, _voice) in VOICES.items()]

    @api.model
    def _text(self, text):
        """The text as it is read: one line, no stray spaces."""
        text = re.sub(r'\s+', ' ', text or '').strip()
        if not text:
            raise SpeakError(_("Type the message first."))
        if len(text) > MAX_CHARS:
            raise SpeakError(_("That is too long for a voice note. Keep it under %s characters.", MAX_CHARS))
        return text

    @api.model
    def _speak(self, text, language):
        """The text read aloud in this language: Ogg/Opus bytes. Raises SpeakError."""
        key = self._key()
        if not key:
            raise SpeakError(_("No Azure speech key is entered."))
        if language not in VOICES:
            raise SpeakError(_("There is no voice for that language."))
        text = self._text(text)
        _name, locale, voice = VOICES[language]
        ssml = "<speak version='1.0' xml:lang=%s><voice name=%s>%s</voice></speak>" % (
            quoteattr(locale), quoteattr(voice), escape(text))
        try:
            response = requests.post(
                SPEAK_URL % self._region(), data=ssml.encode('utf-8'), timeout=TIMEOUT,
                headers={'Ocp-Apim-Subscription-Key': key, 'Content-Type': 'application/ssml+xml',
                         'X-Microsoft-OutputFormat': AUDIO_FORMAT, 'User-Agent': 'chat2work'})
        except requests.RequestException:
            raise SpeakError(_why(0))
        if response.status_code != 200:
            _logger.warning("chat2work: Azure speech answered %s for %s", response.status_code, language)
            raise SpeakError(_why(response.status_code))
        if not response.content.startswith(b'OggS'):
            raise SpeakError(_why(0))
        return response.content


class Chat2workCandidateSpeak(models.Model):
    _inherit = 'chat2work.candidate'

    def _c2w_send_voice_note(self, text, language):
        """Read the text aloud and send it to this person as a WhatsApp voice
        note. Returns the outgoing whatsapp.message. Raises SpeakError."""
        self.ensure_one()
        Speak = self.env['chat2work.speak']
        text = Speak._text(text)
        audio = Speak._speak(text, language)
        Message = self.env['whatsapp.message'].sudo()
        account = self.env['comm.whatsapp.account'].sudo().get_default()
        if not account or not account.access_token or not account.phone_number_id:
            raise SpeakError(_("WhatsApp is not set up."))
        try:
            upload = requests.post(
                MEDIA_URL % account.phone_number_id, timeout=TIMEOUT,
                headers={'Authorization': 'Bearer %s' % account.access_token},
                data={'messaging_product': 'whatsapp', 'type': AUDIO_TYPE},
                files={'file': ('voice-note.ogg', audio, AUDIO_TYPE)})
            media_id = upload.json().get('id') if upload.status_code == 200 else None
        except (requests.RequestException, ValueError):
            media_id = None
        if not media_id:
            raise SpeakError(_("WhatsApp did not take the audio. Try again."))
        log = "Voice note (%s): %s" % (VOICES[language][0], text)
        # 'voice' makes it a voice note. An older WhatsApp API version that
        # does not know the word still delivers Ogg/Opus audio as one.
        result = {}
        for audio_part in ({'id': media_id, 'voice': True}, {'id': media_id}):
            result = Message.send_whatsapp_payload(
                self.phone, {'type': 'audio', 'audio': audio_part}, account=account, log_body=log, log_type='audio')
            if result.get('success'):
                break
        if not result.get('success'):
            raise SpeakError(_("WhatsApp didn't accept the voice note: %s", result.get('error') or _("unknown error")))
        sent = Message.search([('message_id', '=', result.get('message_id'))], limit=1) \
            if result.get('message_id') else Message
        if sent:
            # Kept so an agent can play back exactly what was sent.
            sent.media_attachment_id = self.env['ir.attachment'].sudo().create({
                'name': 'voice-note.ogg', 'raw': audio, 'mimetype': AUDIO_TYPE,
                'res_model': 'whatsapp.message', 'res_id': sent.id})
        self.sudo().message_post(body=_("WhatsApp voice note sent (computer voice, %(language)s): %(text)s",
                                        language=VOICES[language][0], text=text))
        self._c2w_log_event('whatsapp', 'outbound', log, 'sent', result.get('message_id'))
        return sent
