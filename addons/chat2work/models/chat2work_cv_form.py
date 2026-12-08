# -*- coding: utf-8 -*-
"""Build my CV as a form inside WhatsApp.

The same questions as the CV page's guided form (/cv/<token>), shown by
WhatsApp as a form (Meta calls it a Flow). The form is one `whatsapp.flow`
record, kept as a draft here until an administrator creates and publishes it
on Meta. Until then nothing changes: people get the CV link as before.

It is a plain form with no data endpoint, so:
* what we already know is sent with it and shown filled in;
* a second job and a second school sit lower on the same screen (a form has
  no "add another");
* nothing is kept if the person closes it halfway. The CV page still saves as
  you go, and its link is sent along for that reason.

The answers come back as one WhatsApp message (`nfm_reply`). We turn them into
the same `cv_data` the CV page writes, make the same PDF and send it back.
Nothing here asks for the ID number.
"""

import json
import logging
import re

from odoo import api, fields, models

from .chat2work_ussd import first_name, msisdn_variants, normalize_msisdn

_logger = logging.getLogger(__name__)

FLOW_NAME = 'chat2work_cv_form'
FLOW_VERSION = '7.0'
TOKEN_PREFIX = 'c2wcv:'
BUTTON_EDIT = 'c2wcv:edit'
# The welcome-back menu's "Update CV" choice.
CHOICE_UPDATE_CV = '3'
FORM_ROWS = 2
LICENCES = ['None', "Learner's", 'Code 8 (B)', 'Code 10 (C1)', 'Code 14 (EC)']
SCREENS = ('ABOUT', 'WORK', 'EDUCATION', 'SKILLS', 'CHECK')
# Meta's limits for one field: label 20 characters, helper text 80.
LABEL_MAX = 20
HELPER_MAX = 80

# (name, screen, label, helper, kind, required, most characters)
TEXT_FIELDS = [
    ('full_name', 'ABOUT', "Full name", "", 'text', True, 80),
    ('town', 'ABOUT', "Town or area", "For example: Soweto", 'text', False, 80),
    ('email', 'ABOUT', "Email", "Optional", 'email', False, 120),
    ('job1_role', 'WORK', "What was the job?", "For example: Cashier", 'text', False, 120),
    ('job1_employer', 'WORK', "Where did you work?", "The business or person's name", 'text', False, 120),
    ('job1_dates', 'WORK', "When?", "For example: 2023 to 2024", 'text', False, 120),
    ('job1_duties', 'WORK', "What did you do?", "Optional", 'area', False, 400),
    ('job2_role', 'WORK', "What was the job?", "", 'text', False, 120),
    ('job2_employer', 'WORK', "Where did you work?", "", 'text', False, 120),
    ('job2_dates', 'WORK', "When?", "", 'text', False, 120),
    ('job2_duties', 'WORK', "What did you do?", "Optional", 'area', False, 400),
    ('edu1_qualification', 'EDUCATION', "What you finished", "For example: Matric, or Grade 11", 'text', False, 120),
    ('edu1_school', 'EDUCATION', "School or college", "", 'text', False, 120),
    ('edu1_year', 'EDUCATION', "Year", "Optional", 'text', False, 20),
    ('edu2_qualification', 'EDUCATION', "What you finished", "", 'text', False, 120),
    ('edu2_school', 'EDUCATION', "School or college", "", 'text', False, 120),
    ('edu2_year', 'EDUCATION', "Year", "Optional", 'text', False, 20),
    ('skills_other', 'SKILLS', "Anything else?", "Optional. For example: forklift, hair braiding", 'text', False, 200),
    ('languages_other', 'SKILLS', "Other languages", "Optional", 'text', False, 100),
    ('summary', 'CHECK', "About you", "Optional: 2 or 3 sentences about your strengths", 'area', False, 600),
]
LIST_FIELDS = ('skills', 'languages')


def _options():
    # Kept with the CV page, so both forms always offer the same choices.
    from ..controllers import cv
    return cv


def _option_id(prefix, index):
    return '%s%d' % (prefix, index)


def _choices(prefix, names):
    return [{'id': _option_id(prefix, index), 'title': name[:30]} for index, name in enumerate(names)]


def _field(name, label, helper, kind, required, limit):
    node = {
        'type': 'TextArea' if kind == 'area' else 'TextInput',
        'name': name,
        'label': label[:LABEL_MAX],
        'required': bool(required),
        'init-value': '${screen.ABOUT.data.%s}' % name if name not in ('full_name', 'town', 'email')
                      else '${data.%s}' % name,
    }
    if kind == 'area':
        node['max-length'] = limit
    else:
        node['input-type'] = 'email' if kind == 'email' else 'text'
        node['max-chars'] = limit
    if helper:
        node['helper-text'] = helper[:HELPER_MAX]
    return node


def _next(label, screen):
    return {'type': 'Footer', 'label': label,
            'on-click-action': {'name': 'navigate', 'next': {'type': 'screen', 'name': screen}, 'payload': {}}}


def flow_json():
    """The form, as the JSON Meta takes. Everything we pre-fill is handed to the
    first screen; the later screens read it from there."""
    options = _options()
    fields_on = {screen: [_field(name, label, helper, kind, required, limit)
                          for name, on, label, helper, kind, required, limit in TEXT_FIELDS if on == screen]
                 for screen in SCREENS}
    about, work, education, skills, check = (fields_on[screen] for screen in SCREENS)

    data = {name: {'type': 'string', '__example__': ''} for name, *_rest in TEXT_FIELDS}
    data['full_name']['__example__'] = 'Thandi Mokoena'
    data['town']['__example__'] = 'Soweto'
    for name in LIST_FIELDS:
        data[name] = {'type': 'array', 'items': {'type': 'string'}, '__example__': []}

    answers = {name: '${screen.%s.form.%s}' % (screen, name) for name, screen, *_rest in TEXT_FIELDS}
    answers.update({
        'skills': '${screen.SKILLS.form.skills}',
        'languages': '${screen.SKILLS.form.languages}',
        'licence': '${screen.SKILLS.form.licence}',
    })

    screens = [
        {'id': 'ABOUT', 'title': "About you", 'data': data, 'layout': {'type': 'SingleColumnLayout', 'children': [
            {'type': 'TextBody', 'text': "Step 1 of 5. We filled in what we already know. Change anything that is wrong."},
            *about,
            {'type': 'TextCaption', 'text': "Your phone number goes on the CV by itself. We never ask for your ID number here."},
            _next("Next", 'WORK'),
        ]}},
        {'id': 'WORK', 'title': "Work experience", 'layout': {'type': 'SingleColumnLayout', 'children': [
            {'type': 'TextBody', 'text': "Step 2 of 5. Not worked yet? Leave this empty and choose Next."},
            {'type': 'TextSubheading', 'text': "Your latest job"},
            *work[:4],
            {'type': 'TextSubheading', 'text': "Another job (optional)"},
            *work[4:],
            _next("Next", 'EDUCATION'),
        ]}},
        {'id': 'EDUCATION', 'title': "Education", 'layout': {'type': 'SingleColumnLayout', 'children': [
            {'type': 'TextBody', 'text': "Step 3 of 5. Start with the highest grade or course you finished."},
            *education[:3],
            {'type': 'TextSubheading', 'text': "Another school or course (optional)"},
            *education[3:],
            _next("Next", 'SKILLS'),
        ]}},
        {'id': 'SKILLS', 'title': "Your skills", 'layout': {'type': 'SingleColumnLayout', 'children': [
            {'type': 'TextBody', 'text': "Step 4 of 5."},
            {'type': 'ChipsSelector', 'name': 'skills', 'label': "What can you do?", 'description': "Tap all that fit.",
             'required': False, 'data-source': _choices('s', options.SKILL_OPTIONS),
             'init-value': '${screen.ABOUT.data.skills}'},
            skills[0],
            {'type': 'ChipsSelector', 'name': 'languages', 'label': "Languages you speak", 'required': False,
             'data-source': _choices('l', options.LANGUAGE_OPTIONS), 'init-value': '${screen.ABOUT.data.languages}'},
            skills[1],
            {'type': 'Dropdown', 'name': 'licence', 'label': "Driver's licence", 'required': False,
             'data-source': _choices('d', LICENCES)},
            _next("Next", 'CHECK'),
        ]}},
        {'id': 'CHECK', 'title': "Check your CV", 'terminal': True, 'success': True,
         'layout': {'type': 'SingleColumnLayout', 'children': [
             {'type': 'TextBody', 'text': "Step 5 of 5. Something wrong? Use the back arrow to change it."},
             *check,
             {'type': 'TextCaption', 'text': "Name on your CV"},
             {'type': 'TextBody', 'text': '${screen.ABOUT.form.full_name}'},
             {'type': 'TextCaption', 'text': "We make your CV as a PDF and send it to you in this chat."},
             {'type': 'Footer', 'label': "Create my CV", 'on-click-action': {'name': 'complete', 'payload': answers}},
         ]}},
    ]
    return {'version': FLOW_VERSION, 'screens': screens}


def _clean(value, limit=200):
    return ' '.join(str(value or '').split())[:limit]


def _picked(value, prefix, names):
    """The names behind the ids a chips list or drop-down sent back."""
    ids = value if isinstance(value, list) else [value] if value else []
    by_id = {_option_id(prefix, index): name for index, name in enumerate(names)}
    return [by_id[i] for i in ids if isinstance(i, str) and i in by_id]


class Chat2workCandidateCvForm(models.Model):
    _inherit = 'chat2work.candidate'

    # ── The form record ──────────────────────────────────────────────────────

    @api.model
    def _c2w_ensure_cv_form(self):
        """Keep the form's draft in step with this code. A form that is already
        on Meta is left alone: changing it there is an administrator's step."""
        Flow = self.env['whatsapp.flow'].sudo()
        wanted = json.dumps(flow_json(), indent=2)
        flow = Flow.search([('name', '=', FLOW_NAME)], limit=1)
        if not flow:
            return Flow.create({
                'name': FLOW_NAME, 'use_raw_json': True, 'flow_version': FLOW_VERSION, 'flow_json': wanted,
                'category': 'OTHER', 'first_page_id': SCREENS[0],
                'description': "Chat2Work: Build my CV, as a form inside WhatsApp. Made by the chat2work add-on.",
            })
        if flow.flow_json != wanted:
            if flow.flow_id_meta:
                _logger.info("chat2work: the CV form on Meta is older than the code; upload it again to update it")
            else:
                flow.write({'flow_json': wanted, 'flow_version': FLOW_VERSION})
        return flow

    @api.model
    def _c2w_cv_form(self):
        """The form, once it is published on Meta and not switched off."""
        if self.env['ir.config_parameter'].sudo().get_param('chat2work.cv_wa_form', '1') in ('0', 'off', 'false'):
            return self.env['whatsapp.flow']
        return self.env['whatsapp.flow'].sudo().search(
            [('name', '=', FLOW_NAME), ('status', '=', 'PUBLISHED'), ('flow_id_meta', '!=', False)], limit=1)

    # ── Sending it ───────────────────────────────────────────────────────────

    def _c2w_cv_form_data(self):
        """What we already know, for the form to show filled in."""
        self.ensure_one()
        options = _options()
        details = self.cv_data or {}
        data = {name: '' for name, *_rest in TEXT_FIELDS}
        data.update({
            # Someone who gave no name is saved under their phone number.
            'full_name': _clean(details.get('full_name') or ('' if re.fullmatch(r'[\d+\s]*', self.name or '') else self.name), 80),
            'town': _clean(details.get('town') or self.location, 80),
            'email': _clean(details.get('email'), 120),
            'summary': _clean(details.get('summary'), 600),
        })
        for index, job in enumerate((details.get('experience') or [])[:FORM_ROWS], start=1):
            for key, limit in (('role', 120), ('employer', 120), ('dates', 120), ('duties', 400)):
                data['job%d_%s' % (index, key)] = _clean(job.get(key), limit)
        for index, edu in enumerate((details.get('education') or [])[:FORM_ROWS], start=1):
            for key, limit in (('qualification', 120), ('school', 120), ('year', 20)):
                data['edu%d_%s' % (index, key)] = _clean(edu.get(key), limit)
        for name, prefix, names in (('skills', 's', options.SKILL_OPTIONS), ('languages', 'l', options.LANGUAGE_OPTIONS)):
            ticked, other = options._split_saved(details.get(name), names)
            data[name] = [_option_id(prefix, names.index(tick)) for tick in ticked]
            data['%s_other' % name] = _clean(other, 200 if name == 'skills' else 100)
        return data

    def _c2w_cv_form_message(self, flow, again=False, heard=False):
        self.ensure_one()
        name = first_name(self.name) if self.name else ''
        hello = "Hi %s. " % name if name and not name.lstrip('+').isdigit() else ""
        body = ("We filled this in from your voice note. Check it, fix anything we got wrong, then choose "
                "Create my CV." if heard else
                "Change what you need to, then choose Create my CV again. We will send you the new one."
                if again else
                "%sAnswer a few short questions here in WhatsApp and we will make your CV as a PDF. "
                "It takes about 5 minutes and uses very little data." % hello)
        if not again and not heard and self.env['chat2work.voice.text']._answers_on():
            body += (" Rather talk? Send a voice note about your jobs, schooling and skills and we will "
                     "fill it in for you.")
        return {'type': 'interactive', 'interactive': {
            'type': 'flow',
            'header': {'type': 'text', 'text': "Check your CV details" if heard else
                       "Change your CV" if again else "Build your CV here"},
            'body': {'text': body},
            'footer': {'text': "Chat2Work never asks for money."},
            'action': {'name': 'flow', 'parameters': {
                'flow_message_version': '3',
                'flow_id': flow.flow_id_meta,
                'flow_cta': "Build my CV",
                'flow_token': '%s%d' % (TOKEN_PREFIX, self.id),
                'flow_action': 'navigate',
                'flow_action_payload': {'screen': SCREENS[0], 'data': self._c2w_cv_form_data()},
            }},
        }}

    def _c2w_send_cv_form(self, account=None, again=False, heard=False):
        """Send the form in the chat. Returns WhatsApp's answer, or False when
        the form is not published. Only works inside the 24-hour window."""
        self.ensure_one()
        flow = self._c2w_cv_form()
        if not flow:
            return False
        res = self.env['whatsapp.message'].sudo().send_whatsapp_payload(
            self.phone, self._c2w_cv_form_message(flow, again=again, heard=heard), account=account or flow.account_id or None,
            log_body="Build my CV (form)", log_type='interactive')
        self._c2w_log_event('whatsapp', 'outbound', "Sent the Build my CV form.",
                            None if res.get('success') else 'failed', res.get('message_id'))
        return res

    # ── Reading the answers ──────────────────────────────────────────────────

    def _c2w_cv_form_details(self, answers):
        """The form's answers as the CV page's `cv_data`. Jobs and schools the
        form has no room for are kept from the CV they already have."""
        self.ensure_one()
        options = _options()
        before = self.cv_data or {}
        licence = _picked(answers.get('licence'), 'd', LICENCES)
        details = {
            'full_name': _clean(answers.get('full_name'), 80),
            'email': _clean(answers.get('email'), 120),
            'town': _clean(answers.get('town'), 80),
            'summary': _clean(answers.get('summary'), options.TEXT_MAX),
            'skills': options._combine(_picked(answers.get('skills'), 's', options.SKILL_OPTIONS),
                                       options.SKILL_OPTIONS, answers.get('skills_other'), options.SKILLS_MAX),
            'languages': options._combine(_picked(answers.get('languages'), 'l', options.LANGUAGE_OPTIONS),
                                          options.LANGUAGE_OPTIONS, answers.get('languages_other'), options.LANGUAGES_MAX),
            # The drop-down cannot be shown filled in, so an empty one means "as it was".
            'licence': licence[0] if licence else _clean(before.get('licence'), 40),
            'education': [], 'experience': [],
        }
        for index in range(1, FORM_ROWS + 1):
            job = {key: _clean(answers.get('job%d_%s' % (index, key)), 400 if key == 'duties' else 120)
                   for key in ('role', 'employer', 'dates', 'duties')}
            if any(job.values()):
                details['experience'].append(job)
            edu = {key: _clean(answers.get('edu%d_%s' % (index, key)), 20 if key == 'year' else 120)
                   for key in ('school', 'qualification', 'year')}
            if any(edu.values()):
                details['education'].append(edu)
        details['experience'] += (before.get('experience') or [])[FORM_ROWS:options.MAX_ROWS]
        details['education'] += (before.get('education') or [])[FORM_ROWS:options.MAX_ROWS]
        details['no_experience'] = not details['experience']
        return details

    def _c2w_cv_from_form(self, answers, account=None):
        """Make the CV from a submitted form and send it back in the chat."""
        self.ensure_one()
        details = self._c2w_cv_form_details(answers)
        if not details['full_name']:
            self._c2w_reply(account, "We need your full name to make the CV. Please open the form again and fill it in.")
            return False
        try:
            with self.env.cr.savepoint():
                self.with_context(c2w_cv_source='wa_form')._c2w_build_cv(details)
        except Exception:
            _logger.exception("chat2work: CV build from the WhatsApp form failed for candidate %s", self.id)
            self._c2w_reply(account, "Sorry, we couldn't make your CV just now. Please try again in a few minutes, "
                                     "or use your CV page: %s" % self._c2w_cv_url())
            return False
        self._c2w_send_built_cv(account)
        return True

    def _c2w_reply(self, account, text):
        self.env['whatsapp.message'].sudo().send_whatsapp_payload(
            self.phone, {'type': 'text', 'text': {'body': text}}, account=account or None,
            log_body=text, log_type='text')
        self._c2w_log_event('whatsapp', 'outbound', text)

    def _c2w_send_built_cv(self, account=None):
        """The CV as a PDF in the chat, with a button to change it."""
        self.ensure_one()
        token = self._c2w_ensure_token()
        name = self.cv_attachment_id.sudo().name or 'CV.pdf'
        text = ("Here is your CV. Keep this file: you can send it to any employer. We will also use it to "
                "find jobs that fit you.")
        content = {'type': 'interactive', 'interactive': {
            'type': 'button',
            'header': {'type': 'document', 'document': {
                'link': '%s/cv/%s/download' % (self._c2w_base_url(), token), 'filename': name}},
            'body': {'text': text},
            'footer': {'text': "Chat2Work never asks for money."},
            'action': {'buttons': [{'type': 'reply', 'reply': {'id': BUTTON_EDIT, 'title': "Change something"}}]},
        }}
        res = self.env['whatsapp.message'].sudo().send_whatsapp_payload(
            self.phone, content, account=account or None, log_body="%s [%s]" % (text, name), log_type='interactive')
        if res.get('success'):
            self._c2w_log_event('whatsapp', 'outbound', "%s\n[%s]" % (text, name), None, res.get('message_id'))
        else:
            # WhatsApp fetches the file from our address; if it cannot, the page still has it.
            self._c2w_reply(account, "Your CV is ready. Download it here: %s" % self._c2w_cv_url())
        return res


class Chat2workWaSessionCvForm(models.Model):
    _inherit = 'chat2work.wa.session'

    def _send_cv_link(self, candidate):
        """With the form published, the next step after signing up is the form
        in the chat; the CV page's link follows as plain text, for uploads,
        longer CVs and asking for help."""
        flow = candidate._c2w_cv_form()
        if not flow:
            return super()._send_cv_link(candidate)
        res = self._send(candidate._c2w_cv_form_message(flow), "Build my CV (form)")
        if not res.get('success'):
            return super()._send_cv_link(candidate)
        url = candidate._c2w_cv_url()
        text = ("Already have a CV? Send the file or a photo of it in this chat.\n\n"
                "Prefer a web page, or want us to help? Use your personal CV page: %s" % url)
        self._send({'type': 'text', 'text': {'body': text}}, text, 'text')
        candidate.sudo().write({
            'cv_link_state': 'wa_sent',
            'cv_link_sent_at': fields.Datetime.now(),
            'cv_link_wa_message_id': res.get('message_id') or False,
        })

    # ── "Update CV" on the menu for people we already know ──────────────────

    def _screen(self, screen):
        """With the form published, the welcome-back menu offers it. WhatsApp
        shows three buttons at most, so it takes Exit's place: in a chat there
        is nothing to exit from, and typing 0 or "exit" still ends the session."""
        prompt, options = super()._screen(screen)
        if screen == 'S01A' and self.candidate_id._c2w_cv_form():
            options = [(CHOICE_UPDATE_CV, "Update CV")] + [opt for opt in options if opt[0] != '0']
        return prompt, options

    def _normalise_choice(self, inp):
        # Exit is no longer a button on that menu, so its word is read here.
        if self.screen == 'S01A' and inp.strip().lower().rstrip('.') == 'exit':
            return '0'
        return super()._normalise_choice(inp)

    def _on_S01A(self, inp):
        if inp == CHOICE_UPDATE_CV and self.candidate_id._c2w_cv_form():
            return self._end_update_cv()
        return super()._on_S01A(inp)

    def _end_update_cv(self):
        """Send the form in the chat, filled in with what we hold, and end the
        session with the other ways to get a CV to us."""
        candidate = self.candidate_id
        res = candidate._c2w_send_cv_form(account=self.account_id, again=bool(candidate.cv_data))
        candidate._c2w_ensure_token()  # the page's link runs out after 30 days
        url = candidate._c2w_cv_url()
        if not res or not res.get('success'):
            return "You can update your CV on your personal CV page: %s" % url, True
        return ("Already have a CV as a file? Send the file or a photo of it in this chat.\n\n"
                "Prefer a web page, or want us to help? Use your personal CV page: %s" % url), True

    @api.model
    def wa_take_cv_form(self, webhook_message, value_data):
        """A submitted CV form, or a tap on "Change something". Returns True
        if Chat2Work took the message."""
        self = self.sudo()
        interactive = (webhook_message or {}).get('interactive') or {}
        kind = interactive.get('type')
        if kind not in ('nfm_reply', 'button_reply'):
            return False
        reply = interactive.get(kind) or {}
        answers = {}
        if kind == 'nfm_reply':
            try:
                answers = json.loads(reply.get('response_json') or '{}')
            except ValueError:
                return False
            if not isinstance(answers, dict) or not str(answers.get('flow_token') or '').startswith(TOKEN_PREFIX):
                return False
        elif reply.get('id') != BUTTON_EDIT:
            return False
        phone_number_id = ((value_data or {}).get('metadata') or {}).get('phone_number_id')
        account = self.env['comm.whatsapp.account'].sudo().find_for_phone_number_id(phone_number_id)
        if not self._account_allowed(account):
            return False
        wa_id = re.sub(r'\D', '', (webhook_message or {}).get('from') or '')
        # Who it is comes from the number WhatsApp says sent it, never from the form.
        candidate = self.env['chat2work.candidate'].sudo().search(
            [('phone', 'in', msisdn_variants(normalize_msisdn(wa_id)))], limit=1)
        if not candidate:
            self.env['whatsapp.message'].sudo().send_whatsapp_payload(
                wa_id, {'type': 'text', 'text': {'body': 'To make a CV, first create your free Chat2Work profile: send "Ispani".'}},
                account=account or None, log_body='No profile for this number', log_type='text')
            return True
        if kind == 'button_reply':
            candidate._c2w_log_event('whatsapp', 'inbound', "Button: Change something")
            res = candidate._c2w_send_cv_form(account=account, again=True)
            if not res or not res.get('success'):
                candidate._c2w_reply(account, "You can change your CV on your CV page: %s" % candidate._c2w_cv_url())
            return True
        candidate._c2w_log_event('whatsapp', 'inbound', "Filled in the Build my CV form.")
        candidate._c2w_cv_from_form(answers, account=account)
        return True
