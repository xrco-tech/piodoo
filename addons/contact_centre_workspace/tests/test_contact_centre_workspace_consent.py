# -*- coding: utf-8 -*-
"""Consent, opt-out and sending hours as the workspace shows them: on a
contact, in the contact list, and on a campaign before and after it sends."""

from datetime import datetime
from unittest.mock import patch

import pytz

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

RULES = 'odoo.addons.contact_centre.models.contact_centre_compliance.ContactCentreCampaign'
CAMPAIGN = 'odoo.addons.contact_centre.models.contact_centre_campaign.ContactCentreCampaign'


@tagged('post_install', '-at_install', 'contact_centre')
class TestContactCentreWorkspaceConsent(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'ccw_consent_agent', groups='base.group_user,contact_centre.group_contact_centre_agent')
        cls.manager = new_test_user(cls.env, 'ccw_consent_manager', groups='base.group_user,contact_centre.group_contact_centre_manager')
        cls.Ws = cls.env['contact.centre.workspace'].with_user(cls.agent)
        cls.Boss = cls.env['contact.centre.workspace'].with_user(cls.manager)
        cls.agreed = cls._contact('Zzq Agreed', '27990002001', marketing_consent='given', marketing_consent_note='Sign-up form')
        cls.unknown = cls._contact('Zzq Unknown', '27990002002')
        cls.stopped = cls._contact('Zzq Stopped', '27990002003', marketing_consent='customer', opted_out=True, opted_out_how='Sent STOP on sms')
        cls.people = cls.agreed | cls.unknown | cls.stopped
        cls.template = cls.env['contact.centre.template'].create({
            'name': 'Zzq offer', 'channel': 'sms', 'body_text': 'Ten percent off this week.'})
        cls.campaign = cls.env['contact.centre.campaign'].create({
            'name': 'Zzq Spring offer', 'campaign_type': 'outbound', 'channel': 'sms',
            'template_id': cls.template.id, 'contact_ids': [(6, 0, cls.people.ids)]})

    @classmethod
    def _contact(cls, name, phone, **vals):
        partner = cls.env['res.partner'].create({'name': name, 'mobile': phone})
        return cls.env['contact.centre.contact'].create(dict({'partner_id': partner.id}, **vals))

    def _send(self, campaign):
        with patch(RULES + '._marketing_allowed_now', return_value=True), \
                patch(CAMPAIGN + '._send_sms', autospec=True):
            campaign.sudo()._send_next_batch()

    # ── Contacts ─────────────────────────────────────────────────────────
    def test_list_rows_and_filters(self):
        rows = {row['id']: row for row in self.Ws.ws_contacts(search='Zzq')['rows']}
        self.assertEqual((rows[self.agreed.id]['consent'], rows[self.agreed.id]['stopped']), ('given', False))
        self.assertEqual((rows[self.unknown.id]['consent'], rows[self.stopped.id]['stopped']), ('none', True))
        ids = lambda pill: {row['id'] for row in self.Ws.ws_contacts(pill=pill, search='Zzq')['rows']}
        self.assertEqual(ids('consent'), set((self.agreed | self.stopped).ids))
        self.assertEqual(ids('no_consent'), set(self.unknown.ids))
        self.assertEqual(ids('stopped'), set(self.stopped.ids))

    def test_contact_card(self):
        card = self.Ws.ws_contact(self.agreed.id)['consent']
        self.assertEqual((card['value'], card['label'], card['note'], card['stopped']), ('given', 'They agreed', 'Sign-up form', False))
        self.assertTrue(card['date'])
        self.assertFalse(card['can_lift'])
        card = self.Boss.ws_contact(self.stopped.id)['consent']
        self.assertEqual((card['stopped'], card['stopped_how'], card['can_lift']), (True, 'Sent STOP on sms', True))
        self.assertTrue(card['stopped_at'])
        card = self.Ws.ws_contact(self.unknown.id)['consent']
        self.assertEqual((card['value'], card['date'], card['note']), ('none', False, ''))

    def test_recording_consent(self):
        with self.assertRaises(UserError):
            self.Ws.ws_contact_set_consent(self.unknown.id, 'given', '  ')
        with self.assertRaises(UserError):
            self.Ws.ws_contact_set_consent(self.unknown.id, 'maybe', 'x')
        card = self.Ws.ws_contact_set_consent(self.unknown.id, 'customer', ' Bought  cover in March ')
        self.assertEqual((card['value'], card['note']), ('customer', 'Bought cover in March'))
        self.assertTrue(self.unknown.marketing_consent_date)
        card = self.Ws.ws_contact_set_consent(self.unknown.id, 'none')
        self.assertEqual((card['value'], card['date'], card['note']), ('none', False, ''))
        self.assertFalse(self.unknown.marketing_consent_note)

    def test_marking_and_lifting_an_opt_out(self):
        card = self.Ws.ws_contact_set_stopped(self.agreed.id, True)
        self.assertTrue(card['stopped'])
        self.assertEqual(self.agreed.opted_out_how, 'Marked by %s' % self.agent.name)
        with self.assertRaises(AccessError):
            self.Ws.ws_contact_set_stopped(self.agreed.id, False)
        self.assertTrue(self.agreed.opted_out)
        self.assertFalse(self.Boss.ws_contact_set_stopped(self.agreed.id, False)['stopped'])
        self.assertEqual(self.agreed.marketing_consent, 'given')

    # ── Campaigns ────────────────────────────────────────────────────────
    def test_before_you_start(self):
        data = self.Ws.ws_campaign(self.campaign.id)
        self.assertEqual((data['purpose'], data['purpose_label'], data['can_set_purpose']), ('marketing', 'Marketing', False))
        self.assertEqual(data['check'], {'total': 3, 'ok': 1, 'left': 2, 'no_consent': 1, 'opted_out': 1})
        self.assertTrue(data['adds_stop_line'])
        self.assertFalse(data['waiting'])
        self.assertFalse(data['left_out'])
        by = {p['id']: (p['left_out'], p['left_out_label']) for p in data['people']}
        self.assertEqual(by[self.agreed.id], (False, ''))
        self.assertEqual(by[self.unknown.id], ('no_consent', 'Left out: no consent'))
        self.assertEqual(by[self.stopped.id], ('opted_out', 'Left out: asked to stop'))
        who = self.Ws.ws_campaign_left_out(self.campaign.id)
        self.assertEqual(({p['id'] for p in who['people']}, who['more']), (set((self.unknown | self.stopped).ids), 0))

    def test_purpose_is_a_managers_choice_on_a_draft(self):
        with self.assertRaises(AccessError):
            self.Ws.ws_campaign_set_purpose(self.campaign.id, 'service')
        with self.assertRaises(UserError):
            self.Boss.ws_campaign_set_purpose(self.campaign.id, 'other')
        self.assertTrue(self.Boss.ws_campaign(self.campaign.id)['can_set_purpose'])
        data = self.Boss.ws_campaign_set_purpose(self.campaign.id, 'service')
        self.assertEqual((data['purpose'], data['adds_stop_line']), ('service', False))
        self.assertEqual(data['check'], {'total': 3, 'ok': 2, 'left': 1, 'no_consent': 0, 'opted_out': 1})
        self.campaign.action_start()
        with self.assertRaises(UserError):
            self.Boss.ws_campaign_set_purpose(self.campaign.id, 'marketing')

    def test_after_sending(self):
        self.campaign.action_start()
        self._send(self.campaign)
        data = self.Ws.ws_campaign(self.campaign.id)
        self.assertFalse(data['check'])
        self.assertEqual(data['left_out'], {'count': 2, 'words': '1 asked us to stop, 1 with no consent on record'})
        self.assertEqual([s['value'] for s in data['stats'] if s['label'] == 'Left out'], [2])
        by = {p['id']: p['left_out'] for p in data['people']}
        self.assertEqual(by, {self.agreed.id: False, self.unknown.id: 'no_consent', self.stopped.id: 'opted_out'})
        # Consent recorded afterwards does not rewrite what happened.
        self.unknown.marketing_consent = 'given'
        who = self.Ws.ws_campaign_left_out(self.campaign.id)
        self.assertEqual({p['id']: p['left_out'] for p in who['people']}, {self.unknown.id: 'no_consent', self.stopped.id: 'opted_out'})

    def test_waiting_notice(self):
        self.campaign.action_start()
        saturday_afternoon = pytz.timezone('Africa/Johannesburg').localize(datetime(2027, 7, 17, 15, 0)).astimezone(pytz.utc).replace(tzinfo=None)
        with patch('odoo.fields.Datetime.now', return_value=saturday_afternoon):
            waiting = self.Ws.ws_campaign(self.campaign.id)['waiting']
        self.assertIn('Waiting.', waiting)
        self.assertIn('Sending carries on Monday at 08:00.', waiting)
        wednesday = pytz.timezone('Africa/Johannesburg').localize(datetime(2027, 7, 14, 10, 0)).astimezone(pytz.utc).replace(tzinfo=None)
        with patch('odoo.fields.Datetime.now', return_value=wednesday):
            self.assertFalse(self.Ws.ws_campaign(self.campaign.id)['waiting'])
        self.campaign.purpose = 'service'
        with patch('odoo.fields.Datetime.now', return_value=saturday_afternoon):
            self.assertFalse(self.Ws.ws_campaign(self.campaign.id)['waiting'])
