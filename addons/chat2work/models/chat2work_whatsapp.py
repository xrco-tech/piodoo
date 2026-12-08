# -*- coding: utf-8 -*-
"""Chat2Work on WhatsApp: the USSD conversation with WhatsApp controls.

Same screens and rules as USSD (chat2work.flow), shown as reply buttons (up to
3 options) or a list (more), with a welcome image on the first screen. Typed
replies work too: the option number or its label.

Routing: a message starting with a start keyword (chat2work.wa_triggers,
default "chat2work"; a greeting first is fine, so "Hi Chat2Work FLYER" works)
opens a session, and so does a short greeting on its own ("Hii", "Hello",
"Good morning") from someone we haven't messaged in the last day; while a session is active, every message from that number
comes here. Nothing else reaches the generic chatbot engine, which would create
a contact for the sender before consent. The word after the keyword is kept as
the campaign source tag when it's a known code (chat2work.source_tags: FLYER,
CAR, ...).
"""

import logging
import re
from datetime import timedelta

from odoo import SUPERUSER_ID, api, fields, models

from .chat2work_ussd import ID_LIKE, ID_REDACTED, normalize_msisdn

_logger = logging.getLogger(__name__)

# Long enough to fetch an ID book or come back after a break; WhatsApp's own
# reply window is 24 hours.
SESSION_MINUTES = 24 * 60
RESTART_KEYWORD = 'Ispani'
ID_PREFIX = 'c2w:'  # on button/list ids, so taps on an expired session's buttons are recognisably ours
BUTTON_TITLE_MAX = 20
ROW_TITLE_MAX = 24
BODY_MAX = 1024
# Words allowed before a start keyword ("Hi Chat2Work", "Sawubona Sebenza").
GREETINGS = ('hi', 'hello', 'hey', 'hallo', 'howzit', 'heita', 'sawubona', 'molo', 'dumela', 'avuxeni', 'aweh')
# A message that opens with one of these and is at most GREETING_MAX_WORDS long starts a session.
GREETING_STARTS = GREETINGS + (
    'hola', 'yo', 'sho', 'greetings', 'morning', 'afternoon', 'evening', 'good', 'goeie', 'goeiemore',
    'sanibonani', 'molweni', 'dumelang', 'lumela', 'thobela', 'lotjhani', 'ndaa', 'abuxeni', 'kunjani', 'unjani')
GREETING_MAX_WORDS = 5
# Shortest start keyword that still counts when it's typed one letter out.
FUZZY_MIN_LENGTH = 5
# Campaign codes kept as candidate.source_tag; anything else after the keyword is ignored.
DEFAULT_SOURCE_TAGS = 'FLYER,POSTER,CAR,TAXI,SOCIAL,QR,RADIO,SMS,WEB,REFERRAL'

# WhatsApp wording where the USSD text doesn't fit a chat.
WA_PROMPTS = {
    'S01B': ("Welcome to Chat2Work! 👋\n\n"
             "Join our workforce database and get help with a polished CV, free.\n\n"
             "What would you like to do?"),
    'S04': "Please type your 13-digit SA ID number. We'll check it with Home Affairs to confirm it's valid.",
    'S10': "Which province would you most like to work in?",
    'S11': "What kind of work are you looking for?",
    'S12': "What kind of work would you like? Type it in a few words, e.g. cleaner, cook or security guard.",
}
WA_OPTIONS = {
    'S10': [('1', 'Gauteng'), ('2', 'KwaZulu-Natal'), ('3', 'Western Cape'), ('4', 'Eastern Cape'),
            ('5', 'Limpopo'), ('6', 'Mpumalanga'), ('7', 'North West'), ('8', 'Free State'),
            ('9', 'Northern Cape'), ('0', 'Skip')],
    'S11': [('1', 'Call centre'), ('2', 'Retail'), ('3', 'Warehouse / Driver'),
            ('4', 'Admin / General'), ('5', 'Other'), ('0', 'Skip')],
}


def _one_letter_out(word, target):
    """True when `word` is `target` with one letter changed, added or dropped."""
    if word == target or abs(len(word) - len(target)) > 1:
        return False
    if len(word) == len(target):
        return sum(a != b for a, b in zip(word, target)) == 1
    short, long_ = sorted((word, target), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


class Chat2workWaSession(models.Model):
    _name = 'chat2work.wa.session'
    _inherit = 'chat2work.flow'
    _description = 'Chat2Work WhatsApp Session'
    _order = 'write_date desc'
    _rec_name = 'wa_id'
    _channel = 'whatsapp'

    wa_id = fields.Char('WhatsApp ID', required=True, index=True, readonly=True)
    account_id = fields.Many2one('comm.whatsapp.account', readonly=True, ondelete='set null')
    source_tag = fields.Char(readonly=True)

    _sql_constraints = [
        ('wa_id_unique', 'UNIQUE(wa_id)', 'One Chat2Work WhatsApp session per number.'),
    ]

    # ── Channel specifics ────────────────────────────────────────────────────

    def _restart_phrase(self):
        return 'send "%s"' % RESTART_KEYWORD

    def _after_consent(self):
        # They're messaging us on WhatsApp, so the USSD "do you use WhatsApp?"
        # question answers itself.
        self._set(whatsapp=True)
        return self._goto('S04')

    def _back_from_id(self):
        return self._goto('S02')

    def _candidate_extra_vals(self):
        return {'source_tag': self.source_tag or False}

    def _after_profile_created(self, candidate):
        # The CV link goes out in this conversation (see _send_turn).
        candidate._c2w_ensure_token()

    def _profile_created_text(self, candidate):
        return "Profile created! ✅ We'll contact you here on WhatsApp or by SMS."

    def _screen(self, screen):
        prompt, options = super()._screen(screen)
        return WA_PROMPTS.get(screen, prompt), WA_OPTIONS.get(screen, options)

    def unlink(self):
        # Left during the questions after the profile was saved: the CV link
        # that ends the conversation was never sent, so send it another way.
        for session in self:
            candidate = self.env['chat2work.candidate'].browse(
                (session.data or {}).get('created_candidate_id')).exists()
            if candidate and candidate.cv_link_state == 'none':
                candidate._c2w_queue_cv_link()
        return super().unlink()

    # ── Config ───────────────────────────────────────────────────────────────

    @api.model
    def _triggers(self):
        raw = self.env['ir.config_parameter'].sudo().get_param('chat2work.wa_triggers', 'chat2work')
        return [t.strip().lower() for t in raw.split(',') if t.strip()]

    @api.model
    def _source_tags(self):
        raw = self.env['ir.config_parameter'].sudo().get_param('chat2work.source_tags', DEFAULT_SOURCE_TAGS)
        return {t.strip().upper() for t in raw.split(',') if t.strip()}

    @api.model
    def _match_trigger(self, text):
        """The source tag ('' if none) when `text` starts a session, else None.

        A keyword only counts as a whole word at the start of the message,
        optionally after a greeting ("Jobs", "Hi Sebenza CAR"), so everyday
        words like "jobs" mid-sentence still reach the normal chatbot. The
        next word is the source tag if it's a known one.
        """
        triggers = self._triggers()
        if not triggers:
            return None
        # Stray marks before the first word ("'Ispani", "*jobs") come from
        # keyboards and copy-paste, not from the person.
        text = re.sub(r'^[\W_]+', '', (text or '').strip())
        pattern = r'^(?:(?:%s)\b[\s,!.]*)?(?:%s)\b(.*)$' % (
            '|'.join(GREETINGS), '|'.join(re.escape(t) for t in triggers))
        m = re.match(pattern, text, re.IGNORECASE | re.DOTALL)
        rest = m.group(1) if m else self._match_misspelt_trigger(text, triggers)
        if rest is None:
            return None
        words = re.findall(r'[A-Za-z0-9_-]+', rest)
        tag = words[0].upper() if words else ''
        return tag if tag in self._source_tags() else ''

    @api.model
    def _match_misspelt_trigger(self, text, triggers):
        """What follows a keyword typed one letter out ("Ispann", "Sebenzza"),
        or None. Only keywords of FUZZY_MIN_LENGTH letters or more: one letter
        out of "jobs" or "hi" is too often a different word."""
        words = re.findall(r'\S+', text)
        if words and re.sub(r'[\W_]+$', '', words[0]).lower() in GREETINGS:
            words = words[1:]
        if not words:
            return None
        first = re.sub(r'^[\W_]+|[\W_]+$', '', words[0]).lower()
        if any(len(t) >= FUZZY_MIN_LENGTH and _one_letter_out(first, t) for t in triggers):
            return ' '.join(words[1:])
        return None

    @api.model
    def _is_greeting(self, text):
        """A short message that opens with a greeting, stretched or not ("Hii", "Helloo")."""
        words = re.findall(r"[^\W\d_]+", (text or '').lower())
        if not words or len(words) > GREETING_MAX_WORDS:
            return False
        squash = lambda w: re.sub(r'(.)\1+', r'\1', w)
        return squash(words[0]) in {squash(g) for g in GREETING_STARTS}

    @api.model
    def _recently_messaged(self, wa_id):
        """True when an agent has messaged this number in the last day, so a "Hello"
        there is a reply to them and not a new visitor. Automatic messages (the bot,
        CV links, reminders) don't count: a "Hello" to those should get the bot."""
        since = fields.Datetime.now() - timedelta(minutes=SESSION_MINUTES)
        return bool(self.env['whatsapp.message'].sudo().search_count([
            ('wa_id', '=', wa_id), ('is_incoming', '=', False), ('create_date', '>=', since),
            ('create_uid.share', '=', False), ('create_uid', '!=', SUPERUSER_ID)], limit=1))

    @api.model
    def _account_allowed(self, account):
        only = self.env['ir.config_parameter'].sudo().get_param('chat2work.wa_phone_number_id')
        return not only or (account and account.phone_number_id == only)

    def _welcome_image_url(self):
        ICP = self.env['ir.config_parameter'].sudo()
        url = ICP.get_param('chat2work.wa_welcome_image_url')
        if not url:  # unset → the bundled image; set to "none" to send no image
            base = self.env['chat2work.candidate']._c2w_base_url()
            url = base + '/chat2work/static/src/img/wa_welcome.png' if base else ''
        return url if url and url != 'none' else ''

    # ── Inbound ──────────────────────────────────────────────────────────────

    @api.model
    def _reply_input(self, webhook_message):
        """(input, is_text) from a webhook message: a button/list id, or the typed text."""
        mtype = webhook_message.get('type')
        if mtype == 'interactive':
            inter = webhook_message.get('interactive') or {}
            reply = inter.get('button_reply') or inter.get('list_reply') or {}
            return (reply.get('id') or reply.get('title') or '').strip(), False
        if mtype == 'button':  # quick-reply on a template
            btn = webhook_message.get('button') or {}
            return (btn.get('payload') or btn.get('text') or '').strip(), False
        if mtype == 'text':
            return ((webhook_message.get('text') or {}).get('body') or '').strip(), True
        return '', True

    def _normalise_choice(self, inp):
        """Map a typed label ('yes', 'Create profile') to its option key."""
        if self.screen in ('S04', 'S04-ERR1'):
            digits = re.sub(r'[\s.-]', '', inp)
            if self.screen == 'S04' or re.fullmatch(r'\d{13}', digits):
                return digits
        _prompt, options = self._screen(self.screen)
        low = inp.strip().lower().rstrip('.')
        for key, label in options:
            if low in (key, label.lower()):
                return key
        return inp.strip()

    @api.model
    def wa_handle(self, webhook_message, value_data):
        """Handle one inbound WhatsApp message. Returns True if Chat2Work took it."""
        self = self.sudo()
        wa_id = re.sub(r'\D', '', webhook_message.get('from') or '')
        if not wa_id:
            return False
        phone_number_id = ((value_data or {}).get('metadata') or {}).get('phone_number_id')
        account = self.env['comm.whatsapp.account'].sudo().find_for_phone_number_id(phone_number_id)
        if not self._account_allowed(account):
            return False
        inp, is_text = self._reply_input(webhook_message)

        session = self.search([('wa_id', '=', wa_id)], limit=1)
        if session and session.write_date < fields.Datetime.now() - timedelta(minutes=SESSION_MINUTES):
            session.unlink()
            session = self.browse()
        tag = self._match_trigger(inp) if is_text else None
        if tag is None and not session and is_text and self._is_greeting(inp) \
                and not self._recently_messaged(wa_id):
            tag = ''
        ours = inp.startswith(ID_PREFIX)
        inp = inp[len(ID_PREFIX):] if ours else inp
        if not session and tag is None:
            if not ours and not (is_text and ID_LIKE.search(inp)):
                return False
            # A tap on a button, or an ID number, from a session that has since
            # expired. Taking the ID here also keeps it out of the chatbot engine.
            self.env['whatsapp.message'].send_whatsapp_payload(
                wa_id, {'type': 'text', 'text': {
                    'body': 'Your session expired. Send "%s" to start again.' % RESTART_KEYWORD}},
                account=account or None, log_body='Chat2Work session expired', log_type='text')
            return True
        try:
            if tag is not None:
                # A start keyword always starts over, even mid-session.
                session.unlink()
                session = self.create({
                    'wa_id': wa_id,
                    'msisdn': normalize_msisdn(wa_id),
                    'account_id': account.id or False,
                    'source_tag': tag or False,
                })
                session._note('inbound', inp)
                body, end = session._start()
            else:
                choice = session._normalise_choice(inp)
                session._note_input(choice)
                body, end = session._advance(choice)
            session._send_turn(body, end)
        except Exception:
            _logger.exception("chat2work WhatsApp error for %s", wa_id)
            self.env['whatsapp.message'].send_whatsapp_payload(
                wa_id, {'type': 'text', 'text': {'body': 'Service unavailable. Please try again later.'}},
                account=account or None, log_body='Service unavailable', log_type='text')
            session.exists().unlink()
        return True

    # ── Outbound ─────────────────────────────────────────────────────────────

    def _send(self, content, log_body, log_type='interactive'):
        res = self.env['whatsapp.message'].sudo().send_whatsapp_payload(
            self.wa_id, content, account=self.account_id or None, log_body=log_body, log_type=log_type)
        self._note('outbound', log_body, res.get('message_id'))
        if not res.get('success'):
            _logger.warning("chat2work WhatsApp send to %s failed: %s", self.wa_id, res.get('error'))
        return res

    def _send_turn(self, body, end):
        self.ensure_one()
        if end:
            self._send({'type': 'text', 'text': {'body': body[:4096]}}, body, 'text')
            candidate = self.env['chat2work.candidate'].browse((self.data or {}).get('created_candidate_id')).exists()
            if candidate:
                self._send_cv_link(candidate)
            self.with_context(c2w_flow_finished=True).unlink()
            return
        prompt, options = self._screen(self.screen)
        if body.startswith("Invalid choice"):
            prompt = ("Sorry, I didn't get that. " + (
                "Please type the work in a few words." if self.screen == 'S12'
                else "Please choose an option below.") + "\n\n" + prompt)
        header_image = self.screen in ('S01A', 'S01B') and self._welcome_image_url()
        self._send(self._interactive(prompt, options, header_image), prompt)

    @api.model
    def _interactive(self, prompt, options, header_image=''):
        body = {'text': prompt[:BODY_MAX]}
        if len(options) <= 3:
            inter = {
                'type': 'button',
                'body': body,
                'action': {'buttons': [
                    {'type': 'reply', 'reply': {'id': ID_PREFIX + key, 'title': label[:BUTTON_TITLE_MAX]}}
                    for key, label in options
                ]},
            }
            if header_image:
                inter['header'] = {'type': 'image', 'image': {'link': header_image}}
        else:
            inter = {
                'type': 'list',
                'body': body,
                'action': {
                    'button': 'Choose',
                    'sections': [{'title': 'Options', 'rows': [
                        {'id': ID_PREFIX + key, 'title': label[:ROW_TITLE_MAX]} for key, label in options
                    ]}],
                },
            }
        return {'type': 'interactive', 'interactive': inter}

    def _send_cv_link(self, candidate):
        url = candidate._c2w_cv_url()
        content = {
            'type': 'interactive',
            'interactive': {
                'type': 'cta_url',
                'body': {'text': ("Next step: add your CV. Upload one you already have, or answer a few "
                                  "questions and we'll create a polished CV for you. You can also ask "
                                  "us to help.\n\nOr send your CV here in this chat, as a PDF or Word "
                                  "document or a photo of each page.\n\nThe link is personal and works for "
                                  "30 days.")},
                'footer': {'text': 'Chat2Work never asks for money.'},
                'action': {'name': 'cta_url', 'parameters': {'display_text': 'Add my CV', 'url': url}},
            },
        }
        res = self._send(content, 'Add my CV: %s' % url)
        candidate.sudo().write({
            # 'wa_sent' until Meta reports delivery; the cron falls back to SMS otherwise.
            'cv_link_state': 'wa_sent' if res.get('success') else 'queued',
            'cv_link_sent_at': fields.Datetime.now(),
            'cv_link_wa_message_id': res.get('message_id') or False,
        })
        if not res.get('success'):
            # Couldn't reach them in the chat: fall back to template/SMS.
            candidate._c2w_queue_cv_link()

    @api.model
    def _gc_stale_sessions(self):
        cutoff = fields.Datetime.now() - timedelta(minutes=SESSION_MINUTES)
        self.sudo().search([('write_date', '<', cutoff)]).unlink()


def redact_id_numbers(wa_message):
    """Blank ID numbers out of a stored inbound message. The flow has already
    hashed and encrypted the ID; the plain copy must not stay in the WhatsApp log."""
    vals = {}
    for fname in ('message_body', 'raw_message_data'):
        value = wa_message[fname]
        if value and ID_LIKE.search(value):
            vals[fname] = ID_LIKE.sub(ID_REDACTED, value)
    if vals:
        wa_message.sudo().write(vals)


class WhatsAppChatbotMessageChat2work(models.Model):
    _inherit = 'whatsapp.chatbot.message'

    def process_incoming_webhook_message(self, wa_message, webhook_message, value_data, entry_data):
        if wa_message and wa_message.is_incoming:
            try:
                Session = self.env['chat2work.wa.session'].sudo()
                if wa_message.message_type in ('document', 'image') and Session.wa_take_cv(wa_message, value_data):
                    return
                if wa_message.message_type == 'audio':
                    Session.wa_note_voice(wa_message)
                    if Session.wa_take_voice(wa_message, value_data):
                        return
                if Session.wa_take_cv_form(webhook_message, value_data):
                    return
                if Session.wa_handle(webhook_message, value_data):
                    redact_id_numbers(wa_message)
                    return
            except Exception:
                _logger.exception("chat2work WhatsApp routing failed; passing to the chatbot engine")
        return super().process_incoming_webhook_message(wa_message, webhook_message, value_data, entry_data)
