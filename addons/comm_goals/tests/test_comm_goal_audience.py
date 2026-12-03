# -*- coding: utf-8 -*-
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase

POST = 'odoo.addons.comm_goals.models.comm_goal_describe.requests.post'


def ai(**answer):
    """A stand-in for the AI service's reply. No test calls the real one."""
    full = dict({'usable': True, 'reason': '', 'record': 'chat2work.candidate', 'filters': [],
                 'date': '', 'since': '', 'until': '', 'note': ''}, **answer)
    response = MagicMock(status_code=200)
    response.json.return_value = {'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': json.dumps(full)}]}
    return response


@tagged('post_install', '-at_install')
class TestCommGoalAudience(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'cga_agent', groups='base.group_user,contact_centre.group_contact_centre_agent')
        cls.manager = new_test_user(cls.env, 'cga_manager', groups='base.group_user,contact_centre.group_contact_centre_manager')
        cls.env['ir.config_parameter'].sudo().set_param('comm_chatbot.anthropic_api_key', 'test-key')
        cls.Contact = cls.env['contact.centre.contact']
        cls.Candidate = cls.env['chat2work.candidate']
        cls.campaign = cls.env['contact.centre.campaign'].create({
            'name': 'Zzg audience drive', 'campaign_type': 'outbound', 'channel': 'whatsapp'})
        # A field no real candidate has this value in, so the numbers below are exact.
        cls.rule = [{'field': 'wanted_work', 'op': 'is', 'values': ['zzg welding']}]
        known = cls.env['res.partner'].create({'name': 'Zzg Anele', 'mobile': '27990000811'})
        cls.known = cls.Contact.create({'partner_id': known.id})
        cls.people = cls.Candidate.create([
            # Already a Contact Centre contact, under the same number written another way.
            {'name': 'Zzg Anele', 'phone': '+27 99 000 0811', 'wanted_work': 'zzg welding', 'whatsapp_opt_in': True},
            {'name': 'Zzg Bongani', 'phone': '27990000822', 'wanted_work': 'zzg welding', 'whatsapp_opt_in': True},
            # Left out: no number, not on WhatsApp, and the same number as Bongani.
            {'name': 'Zzg Cebo', 'wanted_work': 'zzg welding', 'whatsapp_opt_in': True},
            {'name': 'Zzg Dudu', 'phone': '27990000844', 'wanted_work': 'zzg welding', 'whatsapp_opt_in': False},
            {'name': 'Zzg Eza', 'phone': '0990000822', 'wanted_work': 'zzg welding', 'whatsapp_opt_in': True},
        ])
        cls.Candidate.create({'name': 'Zzg Fikile', 'phone': '27990000866', 'wanted_work': 'zzg plumbing', 'whatsapp_opt_in': True})

    def _wizard(self, ask='People who want welding work', user=None, campaign=None):
        return self.env['comm.goal.audience'].with_user(user or self.manager).create(
            {'campaign_id': (campaign or self.campaign).id, 'ask': ask})

    def _found(self, wizard=None, **answer):
        wizard = wizard or self._wizard()
        with patch(POST, return_value=ai(**dict({'filters': self.rule}, **answer))) as post:
            wizard.action_find()
        return wizard, post

    def test_words_become_people_only_when_added(self):
        wizard, post = self._found(note='This is what they typed in themselves.')
        self.assertEqual(wizard.state, 'ready')
        self.assertEqual(wizard.found, '5')
        self.assertEqual(wizard.to_add, 2)
        self.assertIn('"Work They Want" is zzg welding', wizard.summary)
        self.assertIn('1 have no phone number', wizard.left_out)
        self.assertIn('1 are marked as not using WhatsApp', wizard.left_out)
        self.assertIn('1 share a number', wizard.left_out)
        self.assertIn('Zzg Anele', wizard.sample)
        self.assertIn('ending 0811', wizard.sample)
        self.assertNotIn('27990000811', wizard.sample)
        self.assertIn('1 of them are not Contact Centre contacts yet', wizard.adding)
        self.assertFalse(self.campaign.contact_ids, "Finding people adds nobody")
        self.assertFalse(self.Contact.search([('phone_number', '=', '27990000822')]), "and makes no contact")

        wizard.action_use()
        made = self.Contact.search([('phone_number', '=', '27990000822')])
        self.assertEqual(len(made), 1)
        self.assertEqual(made.name, 'Zzg Bongani')
        self.assertEqual(self.campaign.contact_ids, self.known | made)
        self.assertEqual(self.campaign.audience_ask, 'People who want welding work')
        # (On a campaign `message_ids` is its sent messages, so the note is looked up directly.)
        note = self.env['mail.message'].search(
            [('model', '=', 'contact.centre.campaign'), ('res_id', '=', self.campaign.id)], order='id desc', limit=1)
        self.assertIn('2 people added from a description', note.body)

        # Asking again finds the same people already there, and adds nobody twice.
        again, _post = self._found()
        self.assertEqual(again.to_add, 0)
        self.assertIn('2 more match but are already on it', again.adding)
        with self.assertRaises(UserError):
            again.action_use()
        self.assertEqual(len(self.campaign.contact_ids), 2)

    def test_the_ai_sees_the_list_of_people_and_today_but_no_person(self):
        _wizard, post = self._found()
        sent = post.call_args.kwargs['json']
        system = sent['system'][0]['text']
        self.assertIn('chat2work.candidate: Candidates', system)
        self.assertIn('contact.centre.contact: Contact Centre contacts', system)
        self.assertNotIn('contact.centre.message', system, "Messages are not people")
        self.assertNotIn('chat2work.interview.booking', system)
        said = json.dumps(sent)
        for private in ('Zzg Anele', '27990000811', '27990000822', 'id_number'):
            self.assertNotIn(private, said)
        self.assertIn('Today is %s.' % self.env['comm.goal']._today().isoformat(), sent['messages'][0]['content'])
        self.assertIn('<request>\nPeople who want welding work\n</request>', sent['messages'][0]['content'])

    def test_a_time_range_is_kept_to(self):
        today = self.env['comm.goal']._today()
        old = self.people[1]
        self.env.cr.execute("UPDATE chat2work_candidate SET create_date = create_date - interval '40 days' WHERE id = %s",
                            [old.id])
        self.env.invalidate_all()
        since = (today - timedelta(days=7)).isoformat()
        wizard, _post = self._found(date='create_date', since=since)
        self.assertEqual(wizard.found, '4')
        self.assertIn('"Joined" is on or after', wizard.summary)
        wizard, _post = self._found(date='create_date', since=(today - timedelta(days=60)).isoformat(),
                                    until=(today - timedelta(days=30)).isoformat())
        self.assertEqual(wizard.found, '1')
        self.assertIn('"Joined" is from', wizard.summary)

    def test_the_channel_decides_who_can_be_reached(self):
        sms = self.campaign.copy({'name': 'Zzg by sms', 'channel': 'sms'})
        wizard, _post = self._found(self._wizard(campaign=sms))
        self.assertEqual(wizard.to_add, 3, "Not using WhatsApp does not matter for an SMS")
        self.assertNotIn('WhatsApp', wizard.left_out)
        email = self.campaign.copy({'name': 'Zzg by email', 'channel': 'email'})
        self.known.partner_id.email = 'zzg.anele@example.com'
        self.people[0].partner_id = self.known.partner_id
        wizard, _post = self._found(self._wizard(campaign=email))
        self.assertEqual(wizard.to_add, 1)
        self.assertIn('4 have no email address', wizard.left_out)

    def test_contacts_can_be_described_too(self):
        wizard, _post = self._found(record='contact.centre.contact',
                                    filters=[{'field': 'email', 'op': 'no_value', 'values': []}])
        self.assertEqual(wizard.state, 'ready')
        self.assertIn('Contact Centre contacts where "Email" is empty', wizard.summary)
        before = self.Contact.search_count([])
        wizard.action_use()
        self.assertIn(self.known, self.campaign.contact_ids)
        self.assertEqual(self.Contact.search_count([]), before, "Contacts are added as they are, none made")

    def test_it_says_when_people_cannot_be_picked(self):
        wizard = self._wizard('People who were rude to an agent')
        with patch(POST, return_value=ai(usable=False, reason='The system does not record how someone behaved.')):
            wizard.action_find()
        self.assertEqual(wizard.state, 'cannot')
        self.assertIn('does not record', wizard.reason)
        with self.assertRaises(UserError):
            wizard.action_use()

    def test_answers_off_the_list_are_thrown_away(self):
        for answer in (
            {'record': 'res.users'},
            {'record': 'contact.centre.message', 'filters': []},
            {'filters': [{'field': 'id_number_hash', 'op': 'has_value', 'values': []}]},
            {'filters': [{'field': 'phone', 'op': 'contains', 'values': ['2799']}]},
            {'filters': [{'field': 'name', 'op': 'contains', 'values': ['Anele']}]},
            {'date': 'write_date', 'since': '2026-01-01'},
            {'date': 'create_date', 'since': 'yesterday'},
            {'date': 'create_date', 'since': '2026-05-01', 'until': '2026-04-01'},
            {'since': '2026-05-01'},
        ):
            wizard, _post = self._found(**dict({'filters': []}, **answer))
            self.assertEqual(wizard.state, 'cannot', answer)
            self.assertIn('not on the approved list', wizard.reason)
            self.assertFalse(wizard.definition)
        self.assertFalse(self.campaign.contact_ids)

    def test_a_tampered_definition_adds_nobody(self):
        wizard, _post = self._found()
        wizard.definition = {'model': 'res.partner', 'filters': [], 'date': '', 'since': '', 'until': ''}
        with self.assertRaises(UserError):
            wizard.action_use()
        self.assertFalse(self.campaign.contact_ids)

    def test_only_a_draft_campaign_and_only_a_manager(self):
        with self.assertRaises(AccessError):
            self._wizard(user=self.agent)
        wizard, _post = self._found()
        self.campaign.state = 'running'
        with self.assertRaises(UserError):
            wizard.action_use()
        with self.assertRaises(UserError), patch(POST) as post:
            self._wizard().action_find()
        post.assert_not_called()
        self.assertFalse(self.campaign.contact_ids)

    def test_no_key_or_no_service_adds_nobody(self):
        wizard = self._wizard()
        with patch(POST, return_value=MagicMock(status_code=529)), self.assertRaises(UserError):
            wizard.action_find()
        self.env['ir.config_parameter'].sudo().set_param('comm_chatbot.anthropic_api_key', '')
        with patch(POST) as post, self.assertRaises(UserError):
            wizard.action_find()
        post.assert_not_called()
        self.assertEqual(wizard.state, 'ask')

    def test_too_many_people_are_not_added_in_one_go(self):
        wizard, _post = self._found()
        with patch('odoo.addons.comm_goals.models.comm_goal_audience.MAX_PEOPLE', 1), self.assertRaises(UserError):
            wizard.action_use()
        self.assertFalse(self.campaign.contact_ids)
