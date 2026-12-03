# -*- coding: utf-8 -*-
"""Campaigns: who may be messaged (opt-out, consent) and when (sending hours).

Nothing here reaches a provider: the three send methods are replaced.
"""

from datetime import date, datetime
from unittest.mock import patch

from odoo.tests import TransactionCase, tagged

from ..models import contact_centre_compliance as compliance
from ..models.contact_centre_compliance import marketing_allowed, sa_public_holidays

CAMPAIGN = 'odoo.addons.contact_centre.models.contact_centre_campaign.ContactCentreCampaign'
RULES = 'odoo.addons.contact_centre.models.contact_centre_compliance.ContactCentreCampaign'


@tagged('post_install', '-at_install')
class TestCampaignCompliance(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Contact = cls.env['contact.centre.contact']
        cls.template = cls.env['contact.centre.template'].create({
            'name': 'Zzq offer', 'channel': 'sms', 'body_text': 'Ten percent off this week.'})

    def _contact(self, name, phone, **vals):
        partner = self.env['res.partner'].create({'name': name, 'mobile': phone})
        return self.Contact.create(dict({'partner_id': partner.id}, **vals))

    def _campaign(self, contacts, **vals):
        campaign = self.env['contact.centre.campaign'].create(dict({
            'name': 'Zzq campaign', 'campaign_type': 'outbound', 'channel': 'sms',
            'template_id': self.template.id, 'contact_ids': [(6, 0, contacts.ids)]}, **vals))
        campaign.action_start()
        return campaign

    def _run(self, campaign, allowed=True):
        """One cron tick; returns the (contact, body) pairs that would have been sent by SMS."""
        sent = []
        with patch(RULES + '._marketing_allowed_now', return_value=allowed), \
                patch(CAMPAIGN + '._send_sms', autospec=True, side_effect=lambda self, contact, body: sent.append((contact, body))), \
                patch(CAMPAIGN + '._send_whatsapp', autospec=True, side_effect=lambda self, contact, body: sent.append((contact, body))):
            campaign._send_next_batch()
        return sent

    # ── Hours ────────────────────────────────────────────────────────────────
    def test_public_holidays(self):
        days = sa_public_holidays(2027)
        # Good Friday and Family Day follow Easter (28 March 2027).
        self.assertIn(date(2027, 3, 26), days)
        self.assertIn(date(2027, 3, 29), days)
        # 21 March 2027 is a Sunday, so the Monday is a holiday too.
        self.assertEqual(date(2027, 3, 21).weekday(), 6)
        self.assertIn(date(2027, 3, 22), days)
        self.assertIn(date(2027, 12, 16), days)
        self.assertNotIn(date(2027, 7, 14), days)

    def test_allowed_hours(self):
        at = lambda *a: datetime(*a)
        # Wednesday 14 July 2027
        self.assertFalse(marketing_allowed(at(2027, 7, 14, 7, 59)))
        self.assertTrue(marketing_allowed(at(2027, 7, 14, 8, 0)))
        self.assertTrue(marketing_allowed(at(2027, 7, 14, 19, 59)))
        self.assertFalse(marketing_allowed(at(2027, 7, 14, 20, 0)))
        # Saturday 17 July 2027
        self.assertFalse(marketing_allowed(at(2027, 7, 17, 8, 30)))
        self.assertTrue(marketing_allowed(at(2027, 7, 17, 9, 0)))
        self.assertFalse(marketing_allowed(at(2027, 7, 17, 13, 0)))
        # Sunday, a public holiday, and a day added by hand
        self.assertFalse(marketing_allowed(at(2027, 7, 18, 11, 0)))
        self.assertFalse(marketing_allowed(at(2027, 6, 16, 11, 0)))
        self.assertFalse(marketing_allowed(at(2027, 7, 14, 11, 0), extra_days={date(2027, 7, 14)}))

    def test_extra_days_setting(self):
        self.env['ir.config_parameter'].sudo().set_param(compliance.EXTRA_DAYS_PARAM, '2027-07-14, nonsense;2027-11-03')
        self.assertEqual(self.env['contact.centre.campaign']._extra_no_marketing_days(), {date(2027, 7, 14), date(2027, 11, 3)})

    def test_marketing_waits_outside_hours(self):
        thabo = self._contact('Zzq Thabo', '27990001001', marketing_consent='given')
        campaign = self._campaign(thabo)
        self.assertEqual(self._run(campaign, allowed=False), [])
        self.assertEqual((campaign.state, campaign.send_progress), ('running', 0))
        with patch(RULES + '._marketing_allowed_now', return_value=False):
            campaign.invalidate_recordset(['send_note'])
            self.assertIn('Waiting', campaign.send_note)
        self.assertEqual([c for c, _b in self._run(campaign)], [thabo])
        self.assertEqual(campaign.state, 'done')

    def test_service_message_goes_at_any_time(self):
        thabo = self._contact('Zzq Thabo', '27990001002')
        campaign = self._campaign(thabo, purpose='service')
        sent = self._run(campaign, allowed=False)
        self.assertEqual(sent, [(thabo, 'Ten percent off this week.')])
        self.assertFalse(campaign.send_note)

    # ── Consent and opt-out ──────────────────────────────────────────────────
    def test_marketing_needs_consent(self):
        agreed = self._contact('Zzq Agreed', '27990001003', marketing_consent='given')
        customer = self._contact('Zzq Customer', '27990001004', marketing_consent='customer')
        unknown = self._contact('Zzq Unknown', '27990001005')
        stopped = self._contact('Zzq Stopped', '27990001006', marketing_consent='given', opted_out=True)
        campaign = self._campaign(agreed | customer | unknown | stopped)
        sent = self._run(campaign)
        self.assertEqual({c for c, _b in sent}, set(agreed | customer))
        self.assertEqual(campaign.left_out, {'no_consent': 1, 'opted_out': 1})
        self.assertEqual(campaign.left_out_count, 2)
        self.assertEqual((campaign.state, campaign.send_progress), ('done', 4))
        note = self.env['mail.message'].search([('model', '=', campaign._name), ('res_id', '=', campaign.id), ('body', 'ilike', 'Left out')])
        self.assertIn('1 asked us to stop', note.body)
        self.assertIn('1 with no consent on record', note.body)

    def test_service_message_skips_only_opt_outs(self):
        unknown = self._contact('Zzq Unknown', '27990001007')
        stopped = self._contact('Zzq Stopped', '27990001008', opted_out=True)
        campaign = self._campaign(unknown | stopped, purpose='service')
        self.assertEqual([c for c, _b in self._run(campaign)], [unknown])
        self.assertEqual(campaign.left_out, {'opted_out': 1})

    def test_left_out_counts_add_up_over_batches_and_reset(self):
        people = self.Contact
        for number in range(4):
            people |= self._contact('Zzq Person %s' % number, '2799000101%s' % number)
        campaign = self._campaign(people, batch_send=True, batch_size=2, batch_delay=0)
        self._run(campaign)
        self.assertEqual((campaign.left_out, campaign.send_progress, campaign.state), ({'no_consent': 2}, 2, 'running'))
        self._run(campaign)
        self.assertEqual((campaign.left_out, campaign.state), ({'no_consent': 4}, 'done'))
        LeftOut = self.env['contact.centre.campaign.left.out']
        self.assertEqual(LeftOut.search([('campaign_id', '=', campaign.id)]).mapped('contact_id'), people)
        campaign.action_reset_draft()
        campaign.action_start()
        self.assertFalse(campaign.left_out)
        self.assertFalse(LeftOut.search([('campaign_id', '=', campaign.id)]))

    def test_next_opening(self):
        at = lambda *a: datetime(*a)
        nxt = compliance.next_marketing_opening
        # Wednesday 14 July 2027, mid-morning: now.
        self.assertEqual(nxt(at(2027, 7, 14, 10, 30)), at(2027, 7, 14, 10, 30))
        # Friday evening: Saturday 09:00. Saturday afternoon: Monday 08:00.
        self.assertEqual(nxt(at(2027, 7, 16, 21, 15)), at(2027, 7, 17, 9, 0))
        self.assertEqual(nxt(at(2027, 7, 17, 13, 5)), at(2027, 7, 19, 8, 0))
        # Tuesday 15 June 2027 after hours: the 16th is a holiday, so Thursday 08:00.
        self.assertEqual(nxt(at(2027, 6, 15, 20, 0)), at(2027, 6, 17, 8, 0))

    def test_marketing_text_says_how_to_opt_out(self):
        thabo = self._contact('Zzq Thabo', '27990001020', marketing_consent='given')
        self.assertEqual(self._run(self._campaign(thabo)), [(thabo, 'Ten percent off this week. Reply STOP to opt out.')])
        self.template.body_text = 'Ten percent off. Send stop to end.'
        self.assertEqual(self._run(self._campaign(thabo)), [(thabo, 'Ten percent off. Send stop to end.')])
        self.assertEqual(self._campaign(thabo)._campaign_body('email'), 'Ten percent off. Send stop to end.')

    # ── Recording consent and STOP ───────────────────────────────────────────
    def test_consent_and_opt_out_are_dated(self):
        thabo = self._contact('Zzq Thabo', '27990001030')
        self.assertEqual((thabo.marketing_consent, thabo.marketing_consent_date, thabo.opted_out_at), ('none', False, False))
        thabo.marketing_consent = 'given'
        self.assertTrue(thabo.marketing_consent_date)
        thabo.opted_out = True
        self.assertTrue(thabo.opted_out_at)
        thabo.write({'opted_out': False})
        self.assertFalse(thabo.opted_out_at)

    def test_stop_and_start_words(self):
        thabo = self._contact('Zzq Thabo', '27990001040', marketing_consent='given')
        self.assertFalse(thabo._cc_stop_word('sms', 'Please stop by the shop'))
        self.assertFalse(thabo._cc_stop_word('sms', 'START'))
        self.assertEqual(thabo._cc_stop_word('sms', ' stop. '), 'stop')
        self.assertTrue(thabo.opted_out)
        self.assertEqual(thabo.opted_out_how, 'Sent STOP on sms')
        self.assertEqual(thabo._cc_stop_word('whatsapp', 'Unsubscribe'), 'stop')
        self.assertEqual(thabo.opted_out_how, 'Sent STOP on sms')
        self.assertEqual(thabo._cc_stop_word('whatsapp', 'Start'), 'start')
        self.assertFalse(thabo.opted_out)
        self.assertEqual(thabo.marketing_consent, 'given')

    def test_stop_is_confirmed_on_the_same_channel(self):
        thabo = self._contact('Zzq Thabo', '27990001050')
        Automation = type(self.env['contact.centre.automation'])
        with patch.object(Automation, '_fire_sms', autospec=True) as sms, patch.object(Automation, '_fire_whatsapp', autospec=True) as wa:
            self.env['contact.centre.automation']._cc_confirm_stop_word(thabo, 'sms', 'stop')
            self.env['contact.centre.automation']._cc_confirm_stop_word(thabo, 'whatsapp', 'start')
        self.assertEqual(sms.call_args[0][1:], (thabo, compliance.STOPPED_REPLY))
        self.assertEqual(wa.call_args[0][1:], (thabo, compliance.STARTED_REPLY))
