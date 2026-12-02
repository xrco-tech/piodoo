# -*- coding: utf-8 -*-
"""Build my CV as a form inside WhatsApp: the form's shape against Meta's
limits, when it is sent, and what a submitted form does. Nothing here talks
to WhatsApp."""

import json
import re
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from ..models import chat2work_cv_form as form

WA = 'odoo.addons.comm_whatsapp.models.whatsapp_message.WhatsAppMessage.send_whatsapp_payload'
PDF = 'odoo.addons.base.models.ir_actions_report.IrActionsReport._render_qweb_pdf'
REF = re.compile(r'^\$\{screen\.([A-Z_]+)\.(form|data)\.(\w+)\}$')


def walk(children):
    for child in children:
        yield child
        for key in ('children', 'then', 'else'):
            if isinstance(child.get(key), list):
                yield from walk(child[key])


def submitted(wa_id, token, **answers):
    return {'from': wa_id, 'id': 'wamid.form', 'type': 'interactive', 'interactive': {
        'type': 'nfm_reply', 'nfm_reply': {'name': 'flow', 'body': 'Sent',
                                           'response_json': json.dumps(dict(answers, flow_token=token))}}}


@tagged('post_install', '-at_install', 'chat2work')
class TestChat2workCvForm(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Candidate = cls.env['chat2work.candidate']
        cls.Session = cls.env['chat2work.wa.session']
        ICP = cls.env['ir.config_parameter'].sudo()
        ICP.set_param('chat2work.public_base_url', 'https://c2w.example')
        ICP.set_param('chat2work.wa_phone_number_id', '')
        cls.flow = cls.Candidate._c2w_ensure_cv_form()
        cls.bongani = cls.Candidate.create({
            'name': 'Bongani Sithole', 'phone': '+27825550171', 'whatsapp_opt_in': True, 'location': 'Soweto'})

    def setUp(self):
        super().setUp()
        self.sent = []
        patch(WA, autospec=True, side_effect=self._fake_send).start()
        patch(PDF, autospec=True, return_value=(b'%PDF-1.4 made', 'pdf')).start()
        self.addCleanup(patch.stopall)

    def _fake_send(self, _self, recipient, content, account=None, log_body='', log_type='interactive'):
        self.sent.append(content)
        return {'success': True, 'message_id': 'wamid.out%d' % len(self.sent)}

    def _publish(self):
        self.flow.with_context(skip_flow_json_regen=True).write({'status': 'PUBLISHED', 'flow_id_meta': '998877'})

    # ── The form itself ──────────────────────────────────────────────────────

    def test_form_fits_whatsapp_limits(self):
        screens = form.flow_json()['screens']
        self.assertEqual([s['id'] for s in screens], list(form.SCREENS))
        self.assertTrue(screens[-1]['terminal'])
        names = {}
        for screen in screens:
            parts = list(walk(screen['layout']['children']))
            self.assertLessEqual(len(parts), 50, screen['id'])
            self.assertEqual(parts[-1]['type'], 'Footer', "every screen ends with its button")
            self.assertRegex(screen['id'], r'^[A-Z_]+$')
            for part in parts:
                if part['type'] in ('TextInput', 'TextArea'):
                    self.assertLessEqual(len(part['label']), 20, part['label'])
                    self.assertLessEqual(len(part.get('helper-text', '')), 80, part['label'])
                if 'data-source' in part:
                    self.assertLessEqual(len(part['data-source']), 200 if part['type'] == 'Dropdown' else 20)
                    self.assertTrue(all(len(option['title']) <= 30 for option in part['data-source']))
                if part.get('name'):
                    self.assertNotIn(part['name'], names, "a field name is used once")
                    names[part['name']] = screen['id']
                if part['type'] == 'Footer':
                    self.assertLessEqual(len(part['label']), 35)
                    action = part['on-click-action']
                    if action['name'] == 'navigate':
                        self.assertIn(action['next']['name'], form.SCREENS)
        self.assertNotIn('id_number', names)

    def test_every_reference_points_at_something(self):
        screens = {s['id']: s for s in form.flow_json()['screens']}
        fields_on = {sid: {p['name'] for p in walk(s['layout']['children']) if p.get('name')} for sid, s in screens.items()}
        handed = set(screens['ABOUT']['data'])
        checked = 0
        for sid, screen in screens.items():
            for part in walk(screen['layout']['children']):
                values = [part.get('init-value'), part.get('text')]
                values += list((part.get('on-click-action') or {}).get('payload', {}).values())
                for value in values:
                    if isinstance(value, str) and value.startswith('${data.'):
                        self.assertEqual(sid, 'ABOUT')
                        self.assertIn(value[7:-1], handed)
                        checked += 1
                    match = isinstance(value, str) and REF.match(value)
                    if match:
                        where = fields_on[match.group(1)] if match.group(2) == 'form' else handed
                        self.assertIn(match.group(3), where, value)
                        checked += 1
        self.assertGreater(checked, 40)
        answers = screens['CHECK']['layout']['children'][-1]['on-click-action']['payload']
        self.assertEqual(set(answers), set().union(*fields_on.values()))
        # What we hand over is exactly what the form says it expects.
        self.assertEqual(set(self.bongani._c2w_cv_form_data()), handed)

    def test_draft_is_made_once_and_a_form_on_meta_is_left_alone(self):
        self.assertEqual((self.flow.name, self.flow.status, self.flow.use_raw_json), ('chat2work_cv_form', 'DRAFT', True))
        self.assertEqual(json.loads(self.flow.flow_json), form.flow_json())
        self.assertEqual(self.Candidate._c2w_ensure_cv_form(), self.flow)
        self.flow.with_context(skip_flow_json_regen=True).write({'flow_json': '{"version": "7.0", "screens": []}'})
        self.Candidate._c2w_ensure_cv_form()
        self.assertEqual(json.loads(self.flow.flow_json), form.flow_json(), "a draft is brought up to date")
        self.flow.with_context(skip_flow_json_regen=True).write({
            'flow_json': '{"version": "7.0", "screens": []}', 'flow_id_meta': '998877'})
        self.Candidate._c2w_ensure_cv_form()
        self.assertEqual(json.loads(self.flow.flow_json)['screens'], [], "one already on Meta is not changed here")

    # ── Sending ──────────────────────────────────────────────────────────────

    def test_not_published_means_nothing_changes(self):
        self.assertFalse(self.Candidate._c2w_cv_form())
        self.assertFalse(self.bongani._c2w_send_cv_form())
        session = self.Session.create({'wa_id': '27825550171'})
        session._send_cv_link(self.bongani)
        self.assertEqual([c['interactive']['type'] for c in self.sent], ['cta_url'])

    def test_published_form_is_sent_filled_in(self):
        self._publish()
        self.bongani.cv_data = {
            'full_name': 'Bongani S. Sithole', 'skills': 'Packing, Driving, forklift', 'languages': 'isiZulu',
            'experience': [{'role': 'Packer', 'employer': 'Kopano Logistics', 'dates': '2023', 'duties': ''}]}
        session = self.Session.create({'wa_id': '27825550171'})
        session._send_cv_link(self.bongani)
        flow_message, text = self.sent
        self.assertEqual(flow_message['interactive']['type'], 'flow')
        params = flow_message['interactive']['action']['parameters']
        self.assertEqual((params['flow_id'], params['flow_token'], params['flow_action']),
                         ('998877', 'c2wcv:%d' % self.bongani.id, 'navigate'))
        self.assertLessEqual(len(params['flow_cta']), 20)
        data = params['flow_action_payload']['data']
        self.assertEqual(params['flow_action_payload']['screen'], 'ABOUT')
        self.assertEqual((data['full_name'], data['town'], data['job1_role'], data['job2_role']),
                         ('Bongani S. Sithole', 'Soweto', 'Packer', ''))
        self.assertEqual((data['skills'], data['skills_other'], data['languages']), (['s7', 's11'], 'forklift', ['l1']))
        self.assertIn(self.bongani._c2w_cv_url(), text['text']['body'])
        self.assertEqual(self.bongani.cv_link_state, 'wa_sent')

        self.env['ir.config_parameter'].sudo().set_param('chat2work.cv_wa_form', '0')
        self.assertFalse(self.Candidate._c2w_cv_form(), "one setting switches it off")

    def test_no_name_is_not_filled_in_with_the_phone_number(self):
        nameless = self.Candidate.create({'name': '+27825550199', 'phone': '+27825550199'})
        self.assertEqual(nameless._c2w_cv_form_data()['full_name'], '')

    # ── A submitted form ─────────────────────────────────────────────────────

    def test_submitted_form_makes_the_cv_and_sends_it_back(self):
        self._publish()
        took = self.Session.wa_take_cv_form(submitted(
            '27825550171', 'c2wcv:%d' % self.bongani.id,
            full_name='  Bongani   Sithole ', town='Soweto', email='', job1_role='Packer',
            job1_employer='Kopano Logistics, Germiston', job1_dates='2023 to 2024', job1_duties='',
            edu1_qualification='Matric', edu1_school='Thuto Secondary School', edu1_year='2021',
            skills=['s7', 's6', 'not-an-option'], skills_other='forklift', languages=['l0', 'l1'], licence='d3',
            summary='Hard-working packer.', id_number='9001015800087'), {})
        self.assertTrue(took)
        details = self.bongani.cv_data
        self.assertEqual(details['full_name'], 'Bongani Sithole')
        self.assertEqual(details['experience'], [{'role': 'Packer', 'employer': 'Kopano Logistics, Germiston',
                                                  'dates': '2023 to 2024', 'duties': ''}])
        self.assertEqual(details['education'], [{'school': 'Thuto Secondary School', 'qualification': 'Matric', 'year': '2021'}])
        self.assertEqual((details['skills'], details['languages'], details['licence'], details['no_experience']),
                         ('Stock taking, Packing, forklift', 'English, isiZulu', 'Code 10 (C1)', False))
        self.assertNotIn('id_number', details)
        self.assertEqual(self.bongani.cv_state, 'built')
        self.assertEqual(self.bongani.cv_attachment_id.name, 'CV - Bongani Sithole.pdf')
        self.assertEqual(self.bongani.cv_source, 'wa_form')
        reply = self.sent[-1]['interactive']
        self.assertEqual(reply['type'], 'button')
        self.assertEqual(reply['header']['document']['link'],
                         'https://c2w.example/cv/%s/download' % self.bongani.cv_token)
        self.assertEqual([b['reply']['id'] for b in reply['action']['buttons']], ['c2wcv:edit'])

    def test_who_it_is_comes_from_the_sender_not_the_form(self):
        other = self.Candidate.create({'name': 'Nomsa Dlamini', 'phone': '+27845550118'})
        # Bongani's phone sends a form carrying Nomsa's token: it is still Bongani's CV.
        self.Session.wa_take_cv_form(submitted('27825550171', 'c2wcv:%d' % other.id, full_name='Bongani Sithole'), {})
        self.assertEqual(self.bongani.cv_state, 'built')
        self.assertEqual(other.cv_state, 'none')

    def test_other_forms_and_buttons_are_not_ours(self):
        self.assertFalse(self.Session.wa_take_cv_form(submitted('27825550171', 'unused', full_name='X'), {}))
        self.assertFalse(self.Session.wa_take_cv_form({'from': '27825550171', 'type': 'text', 'text': {'body': 'hi'}}, {}))
        tap = {'from': '27825550171', 'type': 'interactive',
               'interactive': {'type': 'button_reply', 'button_reply': {'id': 'c2w:1', 'title': 'Yes'}}}
        self.assertFalse(self.Session.wa_take_cv_form(tap, {}))
        self.assertFalse(self.sent)
        self.assertEqual(self.bongani.cv_state, 'none')

    def test_no_name_and_no_profile_get_a_plain_answer(self):
        self.assertTrue(self.Session.wa_take_cv_form(submitted('27825550171', 'c2wcv:1', full_name=' '), {}))
        self.assertEqual(self.bongani.cv_state, 'none')
        self.assertIn('full name', self.sent[-1]['text']['body'])
        self.assertTrue(self.Session.wa_take_cv_form(submitted('27600000001', 'c2wcv:1', full_name='Stranger'), {}))
        self.assertIn('Ispani', self.sent[-1]['text']['body'])

    def test_change_something_reopens_the_form_and_keeps_what_does_not_fit(self):
        self._publish()
        jobs = [{'role': 'Job %d' % n, 'employer': 'E', 'dates': '', 'duties': ''} for n in range(1, 4)]
        self.bongani.cv_data = {'full_name': 'Bongani Sithole', 'experience': jobs, 'licence': 'Code 8 (B)'}
        tap = {'from': '27825550171', 'type': 'interactive',
               'interactive': {'type': 'button_reply', 'button_reply': {'id': 'c2wcv:edit', 'title': 'Change something'}}}
        self.assertTrue(self.Session.wa_take_cv_form(tap, {}))
        data = self.sent[-1]['interactive']['action']['parameters']['flow_action_payload']['data']
        self.assertEqual((data['job1_role'], data['job2_role']), ('Job 1', 'Job 2'))

        self.Session.wa_take_cv_form(submitted('27825550171', 'c2wcv:%d' % self.bongani.id, full_name='Bongani Sithole',
                                               job1_role='Driver', job1_employer='E', job2_role='Job 2', job2_employer='E'), {})
        details = self.bongani.cv_data
        self.assertEqual([job['role'] for job in details['experience']], ['Driver', 'Job 2', 'Job 3'])
        self.assertEqual(details['licence'], 'Code 8 (B)', "an empty drop-down keeps the licence they had")

    # ── "Update CV" on the welcome-back menu ─────────────────────────────────

    def _say(self, words):
        return self.Session.wa_handle({'from': '27825550171', 'type': 'text', 'text': {'body': words}}, {})

    def _tap(self, key):
        return self.Session.wa_handle({'from': '27825550171', 'type': 'interactive', 'interactive': {
            'type': 'button_reply', 'button_reply': {'id': 'c2w:%s' % key, 'title': 'x'}}}, {})

    def _menu(self):
        return [(b['reply']['id'], b['reply']['title']) for b in self.sent[-1]['interactive']['action']['buttons']]

    def test_menu_is_unchanged_while_the_form_is_not_published(self):
        self._say('Chat2Work')
        self.assertEqual(self._menu(), [('c2w:1', 'Update Status'), ('c2w:2', 'Request Callback'), ('c2w:0', 'Exit')])
        self._tap('3')
        self.assertEqual(self.sent[-1]['interactive']['type'], 'button', "the menu again, not a form")

    def test_menu_offers_update_cv_once_the_form_is_published(self):
        self._publish()
        self._say('Chat2Work')
        self.assertEqual(self.sent[-1]['interactive']['type'], 'button', "still buttons: three at most")
        self.assertEqual(self._menu(),
                         [('c2w:3', 'Update CV'), ('c2w:1', 'Update Status'), ('c2w:2', 'Request Callback')])

    def test_update_cv_sends_the_form_then_the_other_ways(self):
        self._publish()
        self._say('Chat2Work')
        before = len(self.sent)
        self.assertTrue(self._tap('3'))
        form_message, other_ways = self.sent[before:]
        action = form_message['interactive']['action']['parameters']
        self.assertEqual(form_message['interactive']['type'], 'flow')
        self.assertEqual(form_message['interactive']['header']['text'], "Build your CV here", "no CV yet: first-time wording")
        self.assertEqual(action['flow_token'], 'c2wcv:%d' % self.bongani.id)
        self.assertEqual(action['flow_action_payload']['data']['town'], 'Soweto')
        self.assertIn(self.bongani._c2w_cv_url(), other_ways['text']['body'])
        self.assertTrue(self.bongani.cv_token, "the page's link works")
        self.assertFalse(self.Session.search([('wa_id', '=', '27825550171')]), "the session is over")

    def test_update_cv_typed_and_with_a_cv_already(self):
        self._publish()
        self.bongani.cv_data = {'full_name': 'Bongani Sithole', 'town': 'Soweto'}
        self._say('Chat2Work')
        before = len(self.sent)
        self._say('update cv')
        self.assertEqual(self.sent[before]['interactive']['header']['text'], "Change your CV")

    def test_exit_still_works_when_typed(self):
        self._publish()
        for words in ('exit', '0'):
            self._say('Chat2Work')
            self._say(words)
            self.assertIn('Session ended', self.sent[-1]['text']['body'])

    def test_form_that_does_not_send_gives_the_page_link(self):
        self._publish()
        self._say('Chat2Work')
        patch.stopall()
        patch(WA, autospec=True, side_effect=lambda _s, _r, content, **kw: (
            self.sent.append(content) or {'success': content.get('type') == 'text', 'message_id': False})).start()
        self._tap('3')
        self.assertIn("You can update your CV on your personal CV page: https://c2w.example/cv/", self.sent[-1]['text']['body'])

    # ── A profile saved under a phone number takes the name from the CV ─────

    def test_phone_number_as_a_name_is_replaced_by_the_cv_name(self):
        self._publish()
        contact = self.env['res.partner'].create({'name': '082 555 0188', 'mobile': '+27825550188'})
        nameless = self.Candidate.create({'name': '0825550188', 'phone': '+27825550188', 'partner_id': contact.id})
        self.assertIn('Thanks, your CV is in', nameless._c2w_next_steps_whatsapp_text(), "never greeted by number")
        self.Session.wa_take_cv_form(submitted('27825550188', 'c2wcv:%d' % nameless.id, full_name='Themba London'), {})
        self.assertEqual((nameless.name, contact.name), ('Themba London', 'Themba London'))
        self.assertIn('Thanks Themba, your CV is in', nameless._c2w_next_steps_whatsapp_text())

    def test_a_real_name_is_never_replaced(self):
        self._publish()
        contact = self.env['res.partner'].create({'name': 'B. Sithole', 'mobile': '+27825550171'})
        self.bongani.partner_id = contact
        self.Session.wa_take_cv_form(submitted('27825550171', 'c2wcv:%d' % self.bongani.id, full_name='Bongs'), {})
        self.assertEqual((self.bongani.name, contact.name), ('Bongani Sithole', 'B. Sithole'))

    def test_menu_does_not_greet_by_phone_number(self):
        self.Candidate.create({'name': '0825550188', 'phone': '+27825550188'})
        self.Session.wa_handle({'from': '27825550188', 'type': 'text', 'text': {'body': 'Chat2Work'}}, {})
        self.assertTrue(self.sent[-1]['interactive']['body']['text'].startswith('Welcome back to Chat2Work.'))
