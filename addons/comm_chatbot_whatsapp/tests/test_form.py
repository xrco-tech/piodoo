# -*- coding: utf-8 -*-
import json
from unittest.mock import patch

from odoo import fields
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.comm_chatbot.models.runtime.adapter_registry import get_adapter
from odoo.addons.comm_chatbot_whatsapp.models.adapter import build_form_content

FLOW_JSON = {
    'version': '7.0',
    'screens': [
        {'id': 'ABOUT', 'title': 'About you', 'layout': {'type': 'SingleColumnLayout', 'children': [
            {'type': 'Form', 'name': 'form', 'children': [
                {'type': 'TextInput', 'name': 'town', 'label': 'Town'},
                {'type': 'Footer', 'label': 'Next', 'on-click-action': {
                    'name': 'navigate', 'next': {'type': 'screen', 'name': 'MORE'}}},
            ]}]}},
        {'id': 'MORE', 'title': 'More', 'terminal': True, 'layout': {
            'type': 'SingleColumnLayout', 'children': [
                {'type': 'Form', 'name': 'form', 'children': [
                    {'type': 'TextInput', 'name': 'age', 'label': 'Age'},
                    {'type': 'Footer', 'label': 'Send', 'on-click-action': {
                        'name': 'complete', 'payload': {
                            'town': '${screen.ABOUT.form.town}', 'age': '${form.age}'}}},
                ]}]}},
    ],
}


@tagged('post_install', '-at_install')
class TestWhatsappFormStep(TransactionCase):
    """A Form step on WhatsApp: the message that opens the form, and the
    answers finding their way back. Nothing is sent."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Account = cls.env['comm.whatsapp.account']
        Account.search([]).write({'active': False})
        cls.account = Account.create({
            'name': 'Main line', 'phone_number': '+27 10 000 0001',
            'phone_number_id': 'test-pnid-1', 'is_default': True})
        cls.wa = cls.env.ref('comm_chatbot.channel_whatsapp')
        cls.flow = cls.env['whatsapp.flow'].create({
            'name': 'test_details_form', 'use_raw_json': True,
            'flow_json': json.dumps(FLOW_JSON)})
        cls.partner = cls.env['res.partner'].create({
            'name': 'Thabo M', 'mobile': '+27 83 111 2222', 'whatsapp_id': '27831112222'})
        cls.bot = cls.env['comm.bot'].create({
            'name': 'Details', 'engine_mode': 'draft',
            'channel_ids': [(6, 0, cls.wa.ids)],
            'whatsapp_account_id': cls.account.id})
        Step = cls.env['comm.bot.step']
        cls.end = Step.create({'bot_id': cls.bot.id, 'name': 'end', 'kind': 'end'})
        cls.step = Step.create({
            'bot_id': cls.bot.id, 'name': 'form', 'kind': 'form',
            'header': 'Your details', 'body': 'A few questions.', 'footer': 'Takes a minute',
            'form_button': 'Fill in the form now please', 'input_save_to': 'details',
            'form_prefill': {'name': '{{contact.name}}'},
            'whatsapp_flow_id': cls.flow.id, 'next_step_id': cls.end.id})
        cls.bot.write({'entry_step_id': cls.step.id, 'engine_mode': 'live'})
        cls.adapter = get_adapter('whatsapp')()
        cls.Exec = cls.env['comm.chatbot.executor']

    def _publish(self):
        self.flow.write({'status': 'PUBLISHED', 'flow_id_meta': 'meta-123'})

    def _start(self):
        """Start the flow; returns (conversation, what was handed to WhatsApp)."""
        sent = []

        def fake_send(model, to, content, account=None, log_body='', log_type=''):
            sent.append({'to': to, 'content': content, 'account': account, 'log': log_body})
            return {'success': True, 'message_id': 'wamid.test'}

        with patch.object(type(self.env['whatsapp.message']), 'send_whatsapp_payload', fake_send):
            conversation = self.Exec.start(self.bot, self.partner, 'whatsapp')
        return conversation, sent

    def _reply(self, token, answers, sender='27831112222'):
        return self.env['whatsapp.message'].create({
            'message_id': 'wamid.in.%s' % len(self.env['whatsapp.message'].search([])),
            'wa_id': sender, 'phone_number': sender, 'message_type': 'interactive',
            'message_body': 'Form submitted', 'is_incoming': True,
            'message_timestamp': fields.Datetime.now(),
            'interactive_type': 'nfm_reply',
            'interactive_data': json.dumps({'type': 'nfm_reply', 'nfm_reply': {
                'name': 'flow', 'body': 'Sent',
                'response_json': json.dumps(dict(answers, flow_token=token))}}),
        })

    def test_the_form_lists_its_answers(self):
        form = self.flow._bot_form()
        self.assertEqual(form['fields'], ['town', 'age'])
        self.assertFalse(form['ready'], "a draft cannot be sent")
        self.assertIsNone(self.adapter.step_form(self.env, self.step))
        self._publish()
        self.assertTrue(self.adapter.step_form(self.env, self.step)['ready'])
        self.assertIn(self.flow.id, [f['id'] for f in self.adapter.forms(self.env)])

    def test_a_form_without_a_last_button_lists_its_fields(self):
        definition = json.loads(json.dumps(FLOW_JSON))
        del definition['screens'][1]['layout']['children'][0]['children'][1]
        self.flow.flow_json = json.dumps(definition)
        self.assertEqual(self.flow._bot_fields(), ['town', 'age'])

    def test_the_message_that_opens_the_form(self):
        self._publish()
        conversation, sent = self._start()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['to'], '27831112222')
        self.assertEqual(sent[0]['account'], self.account)
        self.assertIn('[Form: test_details_form]', sent[0]['log'])
        inter = sent[0]['content']['interactive']
        self.assertEqual(inter['type'], 'flow')
        self.assertEqual(inter['header'], {'type': 'text', 'text': 'Your details'})
        self.assertEqual(inter['body'], {'text': 'A few questions.'})
        self.assertEqual(inter['footer'], {'text': 'Takes a minute'})
        params = inter['action']['parameters']
        self.assertEqual(params['flow_id'], 'meta-123')
        self.assertEqual(params['flow_cta'], 'Fill in the form now', "20 characters at most")
        self.assertEqual(params['flow_action_payload'],
                         {'screen': 'ABOUT', 'data': {'name': 'Thabo M'}})
        self.assertEqual(self.Exec.form_token_target(params['flow_token']),
                         (conversation, self.step))
        self.assertEqual(conversation.lifecycle_state, 'waiting')

    def test_no_values_no_data(self):
        self._publish()
        self.step.form_prefill = {}
        payload = self.env['comm.chatbot.renderer'].render(
            self.step, self._start()[0])
        self.assertNotIn('data', build_form_content(payload, self.flow)[
            'interactive']['action']['parameters']['flow_action_payload'])

    def test_a_draft_form_is_left_out(self):
        conversation, sent = self._start()
        self.assertFalse(sent)
        self.assertEqual(conversation.lifecycle_state, 'closed')

    def test_the_answers_come_back_to_the_step(self):
        self._publish()
        conversation, sent = self._start()
        token = sent[0]['content']['interactive']['action']['parameters']['flow_token']
        self._reply(token, {'town': 'Durban', 'age': '31'})
        self.assertEqual(conversation.state['details'], {'town': 'Durban', 'age': '31'})
        self.assertEqual(conversation.lifecycle_state, 'closed')

    def test_another_form_or_another_sender_is_not_taken(self):
        self._publish()
        conversation, sent = self._start()
        token = sent[0]['content']['interactive']['action']['parameters']['flow_token']
        with patch.object(type(self.env['whatsapp.message']), 'send_whatsapp_payload',
                          lambda *a, **k: self.fail("nothing is sent")):
            self._reply('c2wcv:77', {'town': 'Durban'})
            self._reply(token, {'town': 'Durban'}, sender='27830009999')
            self._reply('flowstep:%s:%s' % (conversation.id, self.end.id), {'town': 'Durban'})
        self.assertEqual(conversation.lifecycle_state, 'waiting')
        self.assertNotIn('details', conversation.state or {})

    def test_choosing_the_form_from_the_builder(self):
        self.adapter.set_step_form(self.env, self.step, False)
        self.assertFalse(self.adapter.step_form_id(self.env, self.step))
        self.adapter.set_step_form(self.env, self.step, self.flow.id)
        self.assertEqual(self.adapter.step_form_id(self.env, self.step), self.flow.id)
