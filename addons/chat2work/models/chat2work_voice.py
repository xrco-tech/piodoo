# -*- coding: utf-8 -*-
"""Voice notes typed out.

A voice note sent to the Chat2Work number is typed out by Vulavula (Lelapa
AI), which hears isiZulu, Sesotho, Afrikaans and South African English, and
is given in English beside it. One request does both.

Vulavula hears a note as one language. Left to pick it, it picks badly, so it
is always told: isiZulu unless the system parameter chat2work.voice_language
says otherwise (zul, sot, afr or eng). English mixed into the language is
heard; two of the other languages in one note are not. An agent who sees the
wrong language was used types the note out again in another.

The API key is the system parameter chat2work.vulavula_api_key. Without it
nothing is sent anywhere. The audio leaves this server only when a voice note
is typed out, and what comes back is kept here so each note is sent once.

An agent types a note out with "Show text" in the workspace. With the system
parameter chat2work.voice_answers set to 1, a job seeker's voice note is also
an answer: from someone with no CV yet it fills in the CV form, which is sent
to them to check, and at the "what work do you want" question it is the work
they want. Nothing heard is used for a CV until the person has confirmed it.
"""
import logging
import re
from datetime import timedelta

import requests

from odoo import _, api, fields, models
from odoo.tools import config

from .chat2work_cv_rebuild import PHONE_LIKE
from .chat2work_ussd import ID_LIKE, ID_REDACTED, OTHER_WORK_MAX, msisdn_variants, normalize_msisdn

_logger = logging.getLogger(__name__)

API_KEY_PARAM = 'chat2work.vulavula_api_key'
ANSWERS_PARAM = 'chat2work.voice_answers'
LANGUAGE_PARAM = 'chat2work.voice_language'
DEFAULT_LANGUAGE = 'zul'
# Fewer words than this cannot be a work history.
CV_MIN_WORDS = 12
# A note still waiting after this long is given up on, so nobody is answered hours later.
WAIT_LIMIT = timedelta(minutes=30)
BATCH = 5
CV_DONE = ('uploaded', 'built')
SESSION_MINUTES = 30

ACK = "Thanks for the voice note 🎧 Give us a minute to listen."
NOT_HEARD = ("Sorry, we couldn't make out that voice note. Please send it again from somewhere quieter, "
             "or type your answer.")
TOO_SHORT = ("Thanks. To fill in your CV we need a bit more: in one voice note, tell us the jobs you have "
             "done, where you went to school and what you are good at.")
KEPT = "Thanks, we have your voice note. Our team will use it to help you with your CV."
API_URL = 'https://api.lelapa.ai/v1/transcribe/sync'
# Under the 100 seconds the public address (Cloudflare) gives a request. A
# voice note that needs longer is reported as failed and can be tried again.
TIMEOUT = 90
MAX_BYTES = 16 * 1024 * 1024  # the most WhatsApp accepts for audio
LANGUAGES = [
    ('zul', 'isiZulu'), ('sot', 'Sesotho'), ('afr', 'Afrikaans'), ('eng', 'English'), ('fra', 'French'),
]
# The languages an agent can ask for.
CHOICES = ('zul', 'sot', 'afr', 'eng')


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
    state = fields.Selection([('waiting', 'Waiting'), ('done', 'Typed out'), ('failed', 'Failed')],
                             required=True, default='failed')
    purpose = fields.Selection(
        [('agent', 'Asked for by an agent'), ('cv', 'CV details'), ('work', 'Work wanted')],
        required=True, default='agent', help='What the voice note is used for once it is typed out.')
    handled = fields.Boolean(help='The job seeker has been answered.')
    language = fields.Selection(LANGUAGES, help='The language the note was typed out as.')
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
    def _answers_on(self):
        """A job seeker's voice note is used as an answer. Off unless switched on."""
        value = self.env['ir.config_parameter'].sudo().get_param(ANSWERS_PARAM) or ''
        return self._enabled() and value.strip().lower() in ('1', 'on', 'true', 'yes')

    @api.model
    def _language(self):
        """The language a voice note is typed out as when nobody has chosen one."""
        value = (self.env['ir.config_parameter'].sudo().get_param(LANGUAGE_PARAM) or '').strip().lower()
        return value if value in CHOICES else DEFAULT_LANGUAGE

    @api.model
    def _languages(self):
        """What a screen offers: [{'code', 'name'}], and the one used first."""
        names = dict(LANGUAGES)
        return {'choices': [{'code': code, 'name': names[code]} for code in CHOICES], 'first': self._language()}

    @api.model
    def _call(self, name, content, mimetype, language=None):
        """Send one audio file, to be heard as one language. Returns Vulavula's
        answer as a dict, or raises VoiceError."""
        key = self._api_key()
        if not key:
            raise VoiceError(_("No Vulavula API key is entered."))
        try:
            response = requests.post(
                API_URL, params={'translate': 'true', 'lang_code': language or self._language()},
                headers={'X-CLIENT-TOKEN': key},
                files={'file': (name or 'voice-note.ogg', content, (mimetype or 'audio/ogg').split(';')[0])},
                timeout=TIMEOUT)
        except requests.Timeout:
            raise VoiceError(_("Vulavula took too long. Long or noisy voice notes can fail; try again."))
        except requests.RequestException:
            raise VoiceError(_why(0))
        if response.status_code != 200:
            asked = language or self._language()
            _logger.warning("chat2work: Vulavula answered %s for %s", response.status_code, asked)
            if response.status_code == 503:
                # Vulavula runs each language apart: one can be full while the others answer.
                raise VoiceError(_(
                    "Vulavula has no room for %s right now. That is on their side. Try another language, "
                    "or try again later.", dict(LANGUAGES).get(asked, asked)))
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
    def _type_out(self, message, language=None):
        """Type out one incoming voice note and keep the result. A note already
        typed out is not sent again, unless a language is asked for: then it is
        typed out again as that language and the new text replaces the old. One
        that failed is tried again."""
        message = message.sudo()
        language = language if language in CHOICES else None
        record = self.sudo().search([('message_id', '=', message.id)], limit=1)
        if record.state == 'done' and not language:
            return record
        asked = language or self._language()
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
            data = self._call(attachment.name, content, attachment.mimetype, asked)
            text = (data.get('transcription_text') or '').strip()
            if not text:
                raise VoiceError(_("Vulavula heard no words in this voice note."))
            english = (data.get('translated_text') or '').strip()
            # An ID number said aloud is not kept, like one typed in the chat.
            text = ID_LIKE.sub(ID_REDACTED, text)
            english = ID_LIKE.sub(ID_REDACTED, english)
            vals.update({
                'state': 'done',
                'text': text,
                'language': asked,
                # English beside English says nothing new.
                'english': english if asked != 'eng' and english != text else False,
                'seconds': data.get('audio_length_seconds') or 0,
            })
        except VoiceError as error:
            vals['error'] = str(error)
            if record.state == 'done':
                # The text it already has stays; only the reason is added.
                vals = {'error': vals['error']}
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
            'language_code': self.language or '',
            'error': self.error or '',
        }


class Chat2workVoiceAnswers(models.Model):
    """A job seeker's voice note as an answer."""
    _inherit = 'chat2work.voice.text'

    def _candidate(self):
        self.ensure_one()
        wa_id = re.sub(r'\D', '', self.message_id.wa_id or '')
        return self.env['chat2work.candidate'].sudo().search(
            [('phone', 'in', msisdn_variants(normalize_msisdn(wa_id)))], limit=1) if wa_id else \
            self.env['chat2work.candidate']

    @api.model
    def _cron_voice_answers(self):
        """Type out the voice notes that are answers, and answer each person once."""
        todo = self.sudo().search([('purpose', '!=', 'agent'), ('handled', '=', False)], order='id', limit=BATCH)
        for record in todo:
            try:
                with self.env.cr.savepoint():
                    record._answer()
            except Exception:
                _logger.exception("chat2work: voice note %s could not be answered", record.id)
            record.handled = True
            if not config['test_enable']:
                self.env.cr.commit()  # one person's answer never waits on another's

    def _answer(self):
        self.ensure_one()
        candidate = self._candidate()
        if not candidate:
            return
        if self.state == 'waiting':
            if self.create_date < fields.Datetime.now() - WAIT_LIMIT:
                self.write({'state': 'failed', 'error': _("It waited too long to be typed out.")})
                return  # too late to answer: an agent sees it on the thread
            self._type_out(self.message_id)
        if self.state != 'done':
            candidate._c2w_voice_reply(NOT_HEARD)
            return
        heard = self.english or self.text
        if self.purpose == 'work':
            candidate._c2w_voice_work(heard)
        else:
            candidate._c2w_voice_cv(heard)


class Chat2workCandidateVoice(models.Model):
    _inherit = 'chat2work.candidate'

    def _c2w_voice_reply(self, text):
        self.ensure_one()
        res = self.env['whatsapp.message'].sudo().send_whatsapp_payload(
            self.phone, {'type': 'text', 'text': {'body': text}}, log_body=text, log_type='text')
        self._c2w_log_event('whatsapp', 'outbound', text, None if res.get('success') else 'failed',
                            res.get('message_id'))
        return res

    def _c2w_voice_work(self, heard):
        """The work they want, said aloud at the question that asks for it."""
        self.ensure_one()
        wa_id = re.sub(r'\D', '', self.phone or '')
        session = self.env['chat2work.wa.session'].sudo().search([('wa_id', '=', wa_id)], limit=1)
        if session and session.screen == 'S12':
            session._note_input(heard)
            body, end = session._advance(heard)
            session._send_turn(body, end)
            return
        work = re.sub(r'\s+', ' ', heard).strip(' .,-')
        if self.field == 'other' and not self.wanted_work and re.search(r'[A-Za-z]{3}', work):
            self.sudo().wanted_work = work[:OTHER_WORK_MAX]
            self._c2w_voice_reply("Thanks, we have noted the work you want: %s" % self.wanted_work)

    def _c2w_voice_cv(self, heard):
        """Fill in the CV form from what they said, and send it to them to check."""
        self.ensure_one()
        if len(heard.split()) < CV_MIN_WORDS:
            self._c2w_voice_reply(TOO_SHORT)
            return
        api_key = (self.env['ir.config_parameter'].sudo().get_param('comm_chatbot.anthropic_api_key') or '').strip()
        Agent = self.env.get('piodoo.ai.agent')
        details = None
        if api_key and not (Agent is not None and Agent._stopped('cv_reader')):
            try:
                details = self._c2w_details_from_ai(self._c2w_ai_read_cv(PHONE_LIKE.sub('[phone]', heard), api_key))
            except (requests.RequestException, ValueError, AttributeError, TypeError) as error:
                _logger.warning("chat2work: voice note of candidate %s could not be read: %s", self.id, error)
        if not details or not (details['experience'] or details['education'] or details['skills']
                               or details['summary']):
            # Kept for an agent, who sees the note typed out on the thread.
            self.sudo().message_post(body="A voice note about their work was received but could not be turned "
                                          "into CV details. It is typed out on their thread in the workspace.")
            self._c2w_voice_reply(KEPT)
            return
        before = self.cv_data or {}
        details['full_name'] = details['full_name'] or before.get('full_name') or ''
        self.sudo().write({'cv_data': details})
        self.sudo().message_post(body="CV details filled in from a voice note. They have been sent to the "
                                      "person to check; nothing is a CV until they confirm it.")
        res = self._c2w_send_cv_form(heard=True)
        if res and res.get('success'):
            return
        self._c2w_ensure_token()
        self._c2w_voice_reply("We filled in your CV details from your voice note. Check them and create your "
                              "CV here: %s" % self._c2w_cv_url())


class Chat2workWaSessionVoice(models.Model):
    _inherit = 'chat2work.wa.session'

    @api.model
    def _voice_candidate(self, wa_message):
        wa_id = re.sub(r'\D', '', wa_message.wa_id or '')
        return self.env['chat2work.candidate'].sudo().search(
            [('phone', 'in', msisdn_variants(normalize_msisdn(wa_id)))], limit=1) if wa_id else \
            self.env['chat2work.candidate']

    @api.model
    def wa_note_voice(self, wa_message):
        """Put a candidate's voice note on their timeline, so an agent sees it
        came in. It is not answered here: what happens next is unchanged."""
        candidate = self._voice_candidate(wa_message)
        if not candidate:
            return False
        candidate._c2w_log_event('whatsapp', 'inbound', 'Voice note', None, wa_message.message_id)
        return True

    @api.model
    def wa_take_voice(self, wa_message, value_data):
        """Use a candidate's voice note as an answer, when that is switched on.
        Returns True if Chat2Work took it. It is typed out by a scheduled job,
        so WhatsApp is not kept waiting."""
        self = self.sudo()
        Voice = self.env['chat2work.voice.text'].sudo()
        if not Voice._answers_on():
            return False
        phone_number_id = ((value_data or {}).get('metadata') or {}).get('phone_number_id')
        account = self.env['comm.whatsapp.account'].sudo().find_for_phone_number_id(phone_number_id)
        if not self._account_allowed(account):
            return False
        candidate = self._voice_candidate(wa_message)
        if not candidate:
            return False
        wa_id = re.sub(r'\D', '', wa_message.wa_id or '')
        session = self.search([('wa_id', '=', wa_id)], limit=1)
        if session and session.write_date < fields.Datetime.now() - timedelta(minutes=SESSION_MINUTES):
            session = self.browse()
        if session and session.screen == 'S12':
            purpose = 'work'
        elif not session and candidate.cv_state not in CV_DONE and candidate.whatsapp_opt_in:
            purpose = 'cv'
        else:
            return False
        if Voice.search_count([('message_id', '=', wa_message.id)]):
            return True  # WhatsApp delivered the same message twice
        Voice.create({'message_id': wa_message.id, 'state': 'waiting', 'purpose': purpose})
        if session:
            session.write({'screen': session.screen})  # keeps it open while we listen
        candidate._c2w_voice_reply(ACK)
        cron = self.env.ref('chat2work.ir_cron_chat2work_voice_answers', raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()
        return True

    def _screen(self, screen):
        prompt, options = super()._screen(screen)
        if screen == 'S12' and self.env['chat2work.voice.text']._answers_on():
            prompt += "\nYou can also answer with a voice note."
        return prompt, options
