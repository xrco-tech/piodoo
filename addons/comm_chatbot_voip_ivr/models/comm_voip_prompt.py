# -*- coding: utf-8 -*-
"""What a call menu plays: one sound file per thing said.

A prompt is either a computer voice reading a text (Azure AI Speech), kept so
the same words are only ever made once, or a recording someone put on a step.
Both are stored the way the phone exchange plays them: WAV, 8 kHz, one
channel, 16 bits.
"""
import audioop
import base64
import hashlib
import io
import logging
import wave
from xml.sax.saxutils import escape

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

KEY_PARAM = 'comm_voip.azure_speech_key'
REGION_PARAM = 'comm_voip.azure_speech_region'
# The key entered for Chat2Work's voice replies is the same Azure service.
SHARED_KEY_PARAM = 'chat2work.azure_speech_key'
SHARED_REGION_PARAM = 'chat2work.azure_speech_region'
DEFAULT_REGION = 'southafricanorth'
AUDIO_FORMAT = 'riff-8khz-16bit-mono-pcm'
MAX_CHARS = 1000
MAX_UPLOAD = 5 * 1024 * 1024
RATE = 8000

# language: (name, locale, voice, how a menu choice is read out)
LANGUAGES = {
    'en': ('English', 'en-ZA', 'en-ZA-LeahNeural', '%(label)s: press %(key)s.'),
    'af': ('Afrikaans', 'af-ZA', 'af-ZA-AdriNeural', '%(label)s: druk %(key)s.'),
    'zu': ('isiZulu', 'zu-ZA', 'zu-ZA-ThandoNeural', '%(label)s: cindezela %(key)s.'),
}


def lang_code(language):
    """'zu_ZA' or 'zu' as one of the languages a call can be spoken in."""
    code = (language or 'en')[:2].lower()
    return code if code in LANGUAGES else 'en'


class VoiceError(Exception):
    """The speech service gave no sound; the message is for people."""


class CommVoipPrompt(models.Model):
    _name = 'comm.voip.prompt'
    _description = 'Sound a call menu plays'
    _order = 'id desc'
    _rec_name = 'text'

    key = fields.Char(required=True, index=True,
        help='The name the phone exchange keeps the file under.')
    source = fields.Selection([
        ('computer', 'Computer voice'),
        ('recording', 'Recording'),
    ], required=True, default='computer')
    language = fields.Char(required=True, default='en')
    text = fields.Text(help='What the computer voice says.')
    step_id = fields.Many2one('comm.bot.step', ondelete='cascade', index=True,
        help='The step a recording belongs to.')
    filename = fields.Char()
    audio = fields.Binary(attachment=True, required=True)

    _sql_constraints = [
        ('key_uniq', 'unique(key)', 'This sound is already kept.'),
    ]

    # ── Settings ─────────────────────────────────────────────────────────

    @api.model
    def _speech_key(self):
        ICP = self.env['ir.config_parameter'].sudo()
        return (ICP.get_param(KEY_PARAM) or ICP.get_param(SHARED_KEY_PARAM) or '').strip()

    @api.model
    def _speech_region(self):
        ICP = self.env['ir.config_parameter'].sudo()
        region = (ICP.get_param(REGION_PARAM) or ICP.get_param(SHARED_REGION_PARAM)
                  or '').strip().lower()
        return region if region.isalnum() else DEFAULT_REGION

    @api.model
    def _enabled(self):
        """Whether a computer voice can be made at all."""
        return bool(self._speech_key())

    # ── A text, spoken ───────────────────────────────────────────────────

    @staticmethod
    def _clean(text):
        return ' '.join((text or '').split())[:MAX_CHARS]

    @api.model
    def _text_key(self, text, language):
        voice = LANGUAGES[lang_code(language)][2]
        return hashlib.sha1(('%s|%s' % (voice, text)).encode()).hexdigest()

    @api.model
    def _speak(self, text, language):
        """The prompt for this text in this language, made now if it was
        never said before. Empty when there is nothing to say or no voice."""
        text = self._clean(text)
        if not text:
            return self.browse()
        language = lang_code(language)
        key = self._text_key(text, language)
        found = self.sudo().search([('key', '=', key)], limit=1)
        if found:
            return found
        if not self._enabled():
            return self.browse()
        try:
            audio = self._synthesize(text, language)
        except VoiceError as e:
            _logger.warning('call menu: no voice for %r: %s', text[:60], e)
            return self.browse()
        return self.sudo().create({
            'key': key, 'source': 'computer', 'language': language,
            'text': text, 'audio': base64.b64encode(audio),
        })

    @api.model
    def _synthesize(self, text, language):
        """The text as WAV bytes, from Azure AI Speech."""
        key = self._speech_key()
        if not key:
            raise VoiceError(_("The speech key is not entered yet."))
        __, locale, voice, __ = LANGUAGES[lang_code(language)]
        ssml = ("<speak version='1.0' xml:lang='%s'><voice name='%s'>%s</voice></speak>"
                % (locale, voice, escape(text)))
        try:
            response = requests.post(
                'https://%s.tts.speech.microsoft.com/cognitiveservices/v1' % self._speech_region(),
                data=ssml.encode('utf-8'),
                headers={
                    'Ocp-Apim-Subscription-Key': key,
                    'Content-Type': 'application/ssml+xml',
                    'X-Microsoft-OutputFormat': AUDIO_FORMAT,
                    'User-Agent': 'piodoo-call-menu',
                }, timeout=20)
        except requests.RequestException:
            raise VoiceError(_("Azure's speech service is not answering right now."))
        if response.status_code in (401, 403):
            raise VoiceError(_("Azure did not accept the speech key."))
        if response.status_code != 200 or response.content[:4] != b'RIFF':
            _logger.warning('call menu: Azure speech answered %s', response.status_code)
            raise VoiceError(_("Azure's speech service gave no sound."))
        return response.content

    # ── A recording on a step ────────────────────────────────────────────

    @api.model
    def _wav(self, raw):
        """Any WAV file as the WAV the phone exchange plays."""
        if len(raw) > MAX_UPLOAD:
            raise UserError(_("That recording is over 5 MB. Choose a shorter one."))
        try:
            with wave.open(io.BytesIO(raw)) as src:
                channels, width, rate = src.getnchannels(), src.getsampwidth(), src.getframerate()
                frames = src.readframes(src.getnframes())
            if width == 1:
                # 8-bit WAV is unsigned.
                frames = audioop.bias(frames, 1, -128)
            if width != 2:
                frames = audioop.lin2lin(frames, width, 2)
            if channels == 2:
                frames = audioop.tomono(frames, 2, 0.5, 0.5)
            elif channels != 1:
                raise ValueError('channels')
            if rate != RATE:
                frames, __ = audioop.ratecv(frames, 2, 1, rate, RATE, None)
        except (wave.Error, EOFError, ValueError, audioop.error):
            raise UserError(_("Choose a WAV recording. Other sound files cannot be used yet."))
        if not frames:
            raise UserError(_("That recording is empty."))
        out = io.BytesIO()
        with wave.open(out, 'wb') as dst:
            dst.setnchannels(1)
            dst.setsampwidth(2)
            dst.setframerate(RATE)
            dst.writeframes(frames)
        return out.getvalue()

    @api.model
    def _recording(self, step, language):
        return self.sudo().search([
            ('step_id', '=', step.id), ('source', '=', 'recording'),
            ('language', '=', lang_code(language))], limit=1) if step else self.browse()

    @api.model
    def _set_recording(self, step, language, filename, raw):
        audio = self._wav(raw)
        self._recording(step, language).unlink()
        return self.sudo().create({
            'key': hashlib.sha1(b'%d|' % step.id + audio).hexdigest(),
            'source': 'recording', 'language': lang_code(language),
            'step_id': step.id, 'filename': filename or 'recording.wav',
            'audio': base64.b64encode(audio),
        })

    # ── For the phone exchange ───────────────────────────────────────────

    @api.model
    def ivr_audio(self, key):
        """The WAV kept under this name, base64, or False."""
        prompt = self.sudo().search([('key', '=', key)], limit=1)
        return prompt.audio.decode() if prompt and prompt.audio else False
