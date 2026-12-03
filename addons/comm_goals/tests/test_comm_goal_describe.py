# -*- coding: utf-8 -*-
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase

POST = 'odoo.addons.comm_goals.models.comm_goal_describe.requests.post'


def ai(**answer):
    """A stand-in for the AI service's reply. No test calls the real one."""
    full = dict({'measurable': True, 'reason': '', 'name': 'Zzg count', 'record': 'chat2work.candidate',
                 'date': 'create_date', 'filters': [], 'note': ''}, **answer)
    response = MagicMock(status_code=200)
    response.json.return_value = {'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': json.dumps(full)}]}
    return response


@tagged('post_install', '-at_install')
class TestCommGoalDescribe(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'cgd_agent', groups='base.group_user,contact_centre.group_contact_centre_agent')
        cls.manager = new_test_user(cls.env, 'cgd_manager', groups='base.group_user,contact_centre.group_contact_centre_manager')
        cls.env['ir.config_parameter'].sudo().set_param('comm_chatbot.anthropic_api_key', 'test-key')
        cls.Measure = cls.env['comm.goal.measure']
        today = cls.env['comm.goal']._today()
        cls.goal = cls.env['comm.goal'].create({
            'name': 'Zzg described goal', 'date_start': today - timedelta(days=2), 'date_end': today + timedelta(days=7)})
        Candidate = cls.env['chat2work.candidate']
        cls.gauteng = Candidate.create([
            {'name': 'Zzg Anele', 'phone': '27990000711', 'province': 'gauteng', 'job_seeking': True},
            {'name': 'Zzg Bongani', 'phone': '27990000722', 'province': 'gauteng', 'job_seeking': False}])
        cls.other = Candidate.create({'name': 'Zzg Cebo', 'phone': '27990000733', 'province': 'limpopo', 'job_seeking': True})
        cls.base = Candidate.search_count([('province', '=', 'gauteng'), ('job_seeking', '=', True)]) - 1
        cls.filters = [{'field': 'province', 'op': 'is', 'values': ['gauteng']},
                       {'field': 'job_seeking', 'op': 'is', 'values': ['yes']}]

    def _wizard(self, ask='Job seekers in Gauteng who joined', user=None):
        return self.env['comm.goal.describe'].with_user(user or self.manager).create({'goal_id': self.goal.id, 'ask': ask})

    def test_words_become_a_count_only_when_added(self):
        wizard = self._wizard()
        with patch(POST, return_value=ai(filters=self.filters, name='Gauteng job seekers',
                                         note='Province is what the candidate gave.')) as post:
            wizard.action_work_out()
        self.assertEqual(post.call_count, 1)
        self.assertEqual(wizard.state, 'ready')
        self.assertEqual(wizard.so_far, str(self.base + 1))
        self.assertIn('Candidates whose "Joined" date falls in the goal\'s period', wizard.summary)
        self.assertIn('"Province" is Gauteng', wizard.summary)
        self.assertIn('is yes', wizard.summary)
        self.assertFalse(self.goal.measure_ids, "nothing joins the goal until the manager adds it")
        wizard.target = 20
        wizard.action_add()
        measure = self.goal.measure_ids
        self.assertEqual((measure.kind, measure.name, measure.target), ('custom', 'Gauteng job seekers', 20))
        self.assertEqual(measure.value, self.base + 1)
        self.assertEqual(measure.hint, wizard.summary, "the line says in plain words what it counts")
        self.assertEqual(measure.ask, 'Job seekers in Gauteng who joined')
        # From here it is a plain count: it moves with the records, without the AI.
        with patch(POST) as post:
            self.other.province = 'gauteng'
            self.env.invalidate_all()
            self.assertEqual(measure.value, self.base + 2)
            post.assert_not_called()

    def test_ai_is_shown_only_the_approved_list(self):
        wizard = self._wizard()
        with patch(POST, return_value=ai()) as post:
            wizard.action_work_out()
        sent = post.call_args.kwargs['json']
        system = sent['system'][0]['text']
        self.assertIn('chat2work.candidate', system)
        self.assertIn('gauteng=', system)
        for private in ('id_number', 'phone', 'cv_token', 'body_text', 'res.users', 'res.partner'):
            self.assertNotIn(private, system)
        self.assertIn('Job seekers in Gauteng', sent['messages'][0]['content'])

    def test_says_when_it_cannot_be_counted(self):
        wizard = self._wizard('How happy were the people we called?')
        with patch(POST, return_value=ai(measurable=False, reason='Nothing records how happy a person was.')):
            wizard.action_work_out()
        self.assertEqual(wizard.state, 'cannot')
        self.assertIn('how happy', wizard.reason)
        with self.assertRaises(UserError):
            wizard.action_add()
        self.assertFalse(self.goal.measure_ids)

    def test_an_answer_off_the_list_is_thrown_away(self):
        bad = [
            dict(record='res.users'),
            dict(date='write_date'),
            dict(filters=[{'field': 'phone', 'op': 'contains', 'values': ['2799']}]),
            dict(filters=[{'field': 'id_number_hash', 'op': 'has_value', 'values': []}]),
            dict(filters=[{'field': 'province', 'op': 'is', 'values': ['atlantis']}]),
            dict(filters=[{'field': 'province', 'op': 'contains', 'values': ['gau']}]),
            dict(filters=[{'field': 'job_seeking', 'op': 'is', 'values': ['maybe']}]),
            dict(filters=[{'field': 'province', 'op': 'is', 'values': []}]),
            dict(filters=[{'field': 'partner_id.email', 'op': 'contains', 'values': ['@']}]),
        ]
        for answer in bad:
            wizard = self._wizard()
            with patch(POST, return_value=ai(**answer)):
                wizard.action_work_out()
            self.assertEqual(wizard.state, 'cannot', answer)
            self.assertFalse(wizard.definition, answer)
        self.assertFalse(self.goal.measure_ids)

    def test_a_tampered_definition_is_not_added(self):
        wizard = self._wizard()
        with patch(POST, return_value=ai(filters=self.filters)):
            wizard.action_work_out()
        wizard.sudo().definition = {'model': 'res.users', 'date': 'create_date', 'filters': []}
        with self.assertRaises(UserError):
            wizard.action_add()
        with self.assertRaises(ValidationError):
            self.Measure.create({'goal_id': self.goal.id, 'kind': 'custom'})

    def test_without_ai_nothing_is_called_or_added(self):
        self.env['ir.config_parameter'].sudo().set_param('comm_chatbot.anthropic_api_key', '')
        with patch(POST) as post, self.assertRaises(UserError):
            self._wizard().action_work_out()
        post.assert_not_called()
        self.env['ir.config_parameter'].sudo().set_param('comm_chatbot.anthropic_api_key', 'test-key')
        failed = MagicMock(status_code=529)
        with patch(POST, return_value=failed), self.assertRaises(UserError):
            self._wizard().action_work_out()
        self.assertFalse(self.goal.measure_ids)

    def test_only_a_manager_may_describe(self):
        with patch(POST) as post, self.assertRaises(AccessError):
            self._wizard(user=self.agent).action_work_out()
        post.assert_not_called()

    def test_other_kinds_of_filter(self):
        definition = self.Measure._clean_definition({'model': 'chat2work.candidate', 'date': 'create_date', 'filters': [
            {'field': 'location', 'op': 'contains', 'values': ['Zzgtown', 'Zzgville']},
            {'field': 'province', 'op': 'is_not', 'values': ['limpopo']},
            {'field': 'consent_at', 'op': 'no_value', 'values': ['ignored']}]})
        self.assertEqual(self.Measure._definition_domain(definition), [
            '|', ('location', 'ilike', 'Zzgtown'), ('location', 'ilike', 'Zzgville'),
            ('province', 'not in', ['limpopo']), ('consent_at', '=', False)])
        summary = self.Measure._definition_summary(definition)
        self.assertIn('"Town / Area" contains Zzgtown or Zzgville', summary)
        self.assertIn('is not Limpopo', summary)
        self.assertIn('is empty', summary)

    def test_described_count_gets_a_prediction_and_a_split(self):
        campaign = self.env['contact.centre.campaign'].create({
            'name': 'Zzg list', 'campaign_type': 'inbound', 'channel': 'whatsapp'})
        partner = self.env['res.partner'].create({'name': 'Zzg Anele', 'mobile': '27990000711'})
        campaign.contact_ids = self.env['contact.centre.contact'].create({'partner_id': partner.id})
        self.goal.campaign_ids = campaign
        measure = self.Measure.create({'goal_id': self.goal.id, 'kind': 'custom', 'name': 'Zzg Gauteng', 'definition': {
            'model': 'chat2work.candidate', 'date': 'create_date',
            'filters': [{'field': 'province', 'op': 'is', 'values': ['gauteng']}]}})
        self.assertTrue(measure.prediction_note, "it is predicted from earlier periods like any other count")
        split = measure._split()
        self.assertEqual(split['campaigns'][str(campaign.id)], 1)
        messages = self.Measure.create({'goal_id': self.goal.id, 'kind': 'custom', 'name': 'Zzg messages', 'definition': {
            'model': 'contact.centre.message', 'date': 'message_timestamp',
            'filters': [{'field': 'direction', 'op': 'is', 'values': ['inbound']}]}})
        self.assertFalse(messages._split(), "messages are not people, so there is no split")
