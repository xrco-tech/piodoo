# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestCommGoals(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'cg_agent', groups='base.group_user,contact_centre.group_contact_centre_agent')
        cls.manager = new_test_user(cls.env, 'cg_manager', groups='base.group_user,contact_centre.group_contact_centre_manager')
        cls.Goal = cls.env['comm.goal']
        cls.today = cls.Goal._today()
        cls.people = cls.env['contact.centre.contact']
        for name, mobile in (('Zzg Anele', '27990000611'), ('Zzg Bongani', '27990000622'), ('Zzg Cebo', '27990000633')):
            partner = cls.env['res.partner'].create({'name': name, 'mobile': mobile})
            cls.people |= cls.env['contact.centre.contact'].create({'partner_id': partner.id})
        cls.campaign = cls.env['contact.centre.campaign'].create({
            'name': 'Zzg sign-up drive', 'campaign_type': 'outbound', 'channel': 'whatsapp',
            'contact_ids': [(6, 0, cls.people.ids)]})

    def _goal(self, start, end, measures=(('new_contacts', 10),), **vals):
        return self.Goal.create({
            'name': 'Zzg goal', 'date_start': self.today + timedelta(days=start), 'date_end': self.today + timedelta(days=end),
            'campaign_ids': [(6, 0, self.campaign.ids)],
            'measure_ids': [(0, 0, {'kind': kind, 'target': target}) for kind, target in measures], **vals})

    def _backdate(self, records, days):
        self.env.cr.execute("UPDATE %s SET create_date = create_date - interval '%s days' WHERE id IN %%s"
                            % (records._table, int(days)), [tuple(records.ids)])
        records.invalidate_recordset()

    def _message(self, contact, direction, status='delivered', days_ago=0, campaign=True):
        return self.env['contact.centre.message'].create({
            'contact_id': contact.id, 'channel': 'whatsapp', 'direction': direction, 'status': status,
            'campaign_id': self.campaign.id if campaign and direction == 'outbound' else False,
            'message_timestamp': fields.Datetime.now() - timedelta(days=days_ago), 'body_text': 'Zzg'})

    # ── The goal's own dates ─────────────────────────────────────────
    def test_period_states_and_pace(self):
        running = self._goal(-2, 7)
        self.assertEqual(running.state, 'running')
        self.assertEqual(running.pace, 30.0, "day 3 of 10")
        self.assertIn('day 3 of 10', running.period_label)
        self.assertEqual(self._goal(3, 9).state, 'upcoming')
        finished = self._goal(-9, -1)
        self.assertEqual(finished.state, 'finished')
        self.assertIn('counting stopped', finished.period_label)

    def test_last_day_cannot_be_before_first(self):
        with self.assertRaises(ValidationError):
            self._goal(0, -1)

    def test_measure_takes_its_name_from_the_list(self):
        goal = self._goal(0, 5)
        self.assertEqual(goal.measure_ids.name, 'New contacts')
        self.assertTrue(goal.measure_ids.hint)

    # ── Counting ─────────────────────────────────────────────────────
    def test_counts_only_inside_the_period(self):
        base = self._goal(-1, 5).measure_ids.value
        self.assertGreaterEqual(base, 3, "the three contacts made today")
        self._backdate(self.people[0], 4)
        self.assertEqual(self._goal(-1, 5).measure_ids.value, base - 1, "one now falls before the first day")
        self.assertEqual(self._goal(1, 5).measure_ids.value, 0, "nothing counts before the goal starts")

    def test_delivered_and_replies_follow_the_goals_campaigns(self):
        a, b, c = self.people
        self._message(a, 'outbound')
        self._message(b, 'outbound', status='read')
        self._message(c, 'outbound', status='failed')
        self._message(a, 'outbound', campaign=False)        # not part of the campaign
        self._message(a, 'inbound')
        self._message(a, 'inbound')                         # the same person twice counts once
        self._message(b, 'inbound', days_ago=5)             # before the period
        outsider = self.env['contact.centre.contact'].create(
            {'partner_id': self.env['res.partner'].create({'name': 'Zzg Other', 'mobile': '27990000644'}).id})
        self._message(outsider, 'inbound')                  # not on the campaign
        goal = self._goal(-1, 5, measures=(('messages_delivered', 100), ('replies', 2)))
        delivered, replies = goal.measure_ids
        self.assertEqual(delivered.value, 2)
        self.assertEqual(replies.value, 1)

    def test_standing_against_the_pace(self):
        goal = self._goal(-4, 5, measures=(('messages_delivered', 4), ('messages_delivered', 100), ('messages_delivered', 0)))
        for contact in self.people:
            self._message(contact, 'outbound')
        self.env.invalidate_all()
        self.assertEqual(goal.pace, 50.0)
        ahead, behind, no_target = goal.measure_ids
        self.assertEqual((ahead.value, ahead.percent, ahead.standing), (3, 75.0, 'ahead'))
        self.assertEqual(behind.standing, 'behind')
        self.assertEqual(no_target.standing, 'none')
        self.assertEqual(self._goal(3, 9).measure_ids.standing, 'upcoming')

    def test_slightly_behind(self):
        goal = self._goal(-4, 5, measures=(('messages_delivered', 20),))
        for _i in range(3):
            for contact in self.people:
                self._message(contact, 'outbound')
        self.env.invalidate_all()
        self.assertEqual(goal.measure_ids.percent, 45.0)
        self.assertEqual(goal.measure_ids.standing, 'slightly', "45% against a pace of 50%")

    # ── Counting stops on the last day ───────────────────────────────
    def test_result_is_kept_after_the_last_day(self):
        self._backdate(self.people, 3)
        goal = self._goal(-5, -1, measures=(('new_contacts', 3), ('new_contacts', 50)))
        met, short = goal.measure_ids
        self.assertTrue(met.frozen, "a goal that has already ended is kept straight away")
        kept = met.value
        self.assertGreaterEqual(kept, 3)
        self.assertEqual((met.standing, short.standing), ('met', 'short'))
        late = self.env['contact.centre.contact'].create(
            {'partner_id': self.env['res.partner'].create({'name': 'Zzg Late', 'mobile': '27990000655'}).id})
        self._backdate(late, 2)
        self.env.invalidate_all()
        self.assertEqual(met.value, kept, "a record that appears later inside the period no longer moves the result")

    def test_cron_keeps_results_and_new_dates_count_again(self):
        self._backdate(self.people, 3)
        goal = self._goal(-5, 2)
        measure = goal.measure_ids
        self.assertFalse(measure.frozen)
        self.env.cr.execute("UPDATE comm_goal SET date_end = %s WHERE id = %s", [self.today - timedelta(days=1), goal.id])
        self.env.invalidate_all()
        self.Goal._cron_freeze_finished()
        self.assertTrue(measure.frozen)
        kept = measure.value
        goal.date_end = self.today + timedelta(days=3)
        self.assertFalse(measure.frozen, "moving the last day forward starts the counting again")
        goal.date_end = self.today - timedelta(days=2)
        self.assertTrue(measure.frozen)
        self.assertEqual(measure.value, kept - 0)

    # ── On the campaign ──────────────────────────────────────────────
    def test_campaign_shows_its_goals_in_the_workspace(self):
        goal = self._goal(-2, 7, measures=(('messages_delivered', 7),))
        other = self.env['contact.centre.campaign'].create(
            {'name': 'Zzg USSD push', 'campaign_type': 'inbound', 'channel': 'sms'})
        goal.campaign_ids |= other
        self._message(self.people[0], 'outbound')
        self._message(self.people[1], 'outbound')
        row = self.env['contact.centre.workspace'].with_user(self.agent).ws_campaign(self.campaign.id)
        [data] = row['goals']
        self.assertEqual(data['name'], 'Zzg goal')
        self.assertEqual(data['pace'], 30.0)
        self.assertEqual(data['shared'], 'Shared with 1 other campaign')
        [measure] = data['measures']
        self.assertEqual((measure['value'], measure['target'], measure['percent']), ('2', '7', 28.6))
        self.assertEqual((measure['standing'], measure['tone']), ('slightly', ''))
        self.assertEqual(self.campaign.goal_count, 1)
        self.assertEqual(self.env['contact.centre.workspace'].with_user(self.agent).ws_campaign(other.id)['goals'][0]['id'], goal.id)

    def test_finished_goal_has_no_pace_line(self):
        goal = self._goal(-9, -1)
        self.assertIs(goal._goal_data()['pace'], False)

    # ── Who may change a goal ────────────────────────────────────────
    def test_agents_read_managers_write(self):
        goal = self._goal(0, 5)
        self.assertEqual(goal.with_user(self.agent).name, 'Zzg goal')
        with self.assertRaises(AccessError):
            goal.with_user(self.agent).write({'name': 'Changed'})
        with self.assertRaises(AccessError):
            goal.measure_ids.with_user(self.agent).write({'target': 1})
        goal.with_user(self.manager).write({'name': 'Zzg goal 2'})
        self.assertEqual(goal.name, 'Zzg goal 2')

    # ── Chat2Work counts, when Chat2Work is installed ────────────────
    def test_candidate_measures(self):
        if 'chat2work.candidate' not in self.env:
            self.skipTest("Chat2Work is not installed")
        Candidate = self.env['chat2work.candidate']
        goal = self._goal(-1, 5, measures=(('new_candidates', 10), ('candidates_screened', 5), ('cvs_built', 5)))
        new, screened, cvs = goal.measure_ids
        before = (new.value, screened.value, cvs.value)
        made = Candidate
        for i, (stage, cv_state, source) in enumerate((
                ('new', 'none', False), ('screened', 'built', 'wa_form'), ('placed', 'built', 'wa_form'),
                ('cv_ready', 'uploaded', 'wa_file'), ('new', 'built', False))):
            made |= Candidate.create({'name': 'Zzg Candidate %d' % i, 'phone': '+2782555018%d' % i, 'stage': stage})
            made[-1].sudo().write({'cv_state': cv_state, 'cv_source': source})
        old = Candidate.create({'name': 'Zzg Old', 'phone': '+27825550189', 'stage': 'screened'})
        self._backdate(old, 9)
        self.env.invalidate_all()
        self.assertEqual((new.value - before[0], screened.value - before[1], cvs.value - before[2]), (5, 2, 4))
        split = {part['label']: part['count'] for part in cvs.breakdown}
        self.assertGreaterEqual(split['Form in WhatsApp'], 2)
        self.assertGreaterEqual(split['Own file sent on WhatsApp'], 1)
        self.assertGreaterEqual(split['Not recorded'], 1)
        self.assertIn('Form in WhatsApp: ', cvs.breakdown_label)

    # ── Prediction from earlier periods ──────────────────────────────
    def test_prediction_is_the_average_of_earlier_periods(self):
        # A goal far ahead, so the periods before it hold only what this test puts there.
        nothing = self._goal(100, 109).measure_ids
        self.assertEqual(nothing.prediction, 0)
        self.assertIn('Nothing to go on', nothing.prediction_note)
        self.assertEqual(nothing.prediction_label, '')
        a, b, c = self.people
        self._backdate(a, -95)          # the 10 days just before the goal
        self._backdate(b | c, -75)      # two periods further back; the one between stays empty
        measure = self._goal(100, 109).measure_ids
        self.assertEqual(measure.prediction, 1.0, "(2 + 0 + 1) / 3")
        self.assertIn('3 periods of 10 days', measure.prediction_note)
        self.assertIn('2, 0, 1', measure.prediction_note)
        self.assertEqual(measure.prediction_label, '1')

    def test_prediction_leaves_out_periods_before_anything_was_counted(self):
        a, b, c = self.people
        self._backdate(a, -95)
        self._backdate(b | c, -85)
        measure = self._goal(100, 109).measure_ids
        self.assertEqual(measure.prediction, 2.0, "(2 + 1) / 2, rounded up; the empty oldest period is left out")
        self.assertIn('2 periods of 10 days', measure.prediction_note)
        self._backdate(b | c, 70)       # now only the period just before has anything
        only = self._goal(100, 109).measure_ids
        self.assertEqual(only.prediction, 1.0)
        self.assertIn('The same count in the 10 days before the goal: 1', only.prediction_note)

    def test_prediction_is_kept_and_moves_only_with_the_dates(self):
        a, b, c = self.people
        self._backdate(a, -95)
        goal = self._goal(100, 109)
        measure = goal.measure_ids
        self.assertEqual(measure.prediction, 1.0)
        self._backdate(b | c, -95)
        self.env.invalidate_all()
        self.assertEqual(measure.prediction, 1.0, "what happens later does not move a prediction")
        goal.date_end = self.today + timedelta(days=104)
        self.assertEqual(measure.prediction, 3.0, "new dates: worked out again, from the 5 days before the goal")
        self.assertIn('5 days', measure.prediction_note)

    def test_counts_that_follow_the_campaigns_have_no_prediction(self):
        self._message(self.people[0], 'outbound', days_ago=3)
        measure = self._goal(-1, 5, measures=(('messages_delivered', 10),)).measure_ids
        self.assertEqual(measure.prediction, 0.0)
        self.assertFalse(measure.prediction_note)

    def test_prediction_on_the_campaign_and_the_report(self):
        self._backdate(self.people, 8)
        goal = self._goal(-5, -1, measures=(('new_contacts', 2), ('messages_delivered', 2)))
        contacts, delivered = goal.measure_ids
        self.assertEqual(contacts.prediction, 3.0, "the three contacts made in the 5 days before the goal")
        data = goal._report_data()
        self.assertTrue(data['predicted'])
        first, second = data['rows']
        self.assertEqual((first['predicted'], second['predicted'], second['ptick']), ('3', '—', False))
        self.assertEqual(first['ptick'], 100.0, "the bar is scaled to the largest of target, prediction and result")
        html = self.env['ir.actions.report']._render_qweb_html('comm_goals.report_goal', goal.ids)[0].decode()
        self.assertIn('How the predictions were made', html)
        self.assertIn('The same count in the 5 days before the goal: 3', html)
        row = self.env['contact.centre.workspace'].with_user(self.agent).ws_campaign(self.campaign.id)
        self.assertEqual(row['goals'][0]['measures'][0]['prediction'], '3')

    # ── Where the counted people came from, and the report ──────────
    def _candidates(self, phones):
        Candidate = self.env['chat2work.candidate']
        made = Candidate
        for i, phone in enumerate(phones):
            made |= Candidate.create({'name': 'Zzg Split %d' % i, 'phone': phone, 'stage': 'new'})
        return made

    def test_split_says_who_the_campaigns_reached_first(self):
        if 'chat2work.candidate' not in self.env:
            self.skipTest("Chat2Work is not installed")
        a, b, c = self.people
        inbound = self.env['contact.centre.campaign'].create({
            'name': 'Zzg USSD push', 'campaign_type': 'inbound', 'channel': 'sms', 'contact_ids': [(6, 0, (a | c).ids)]})
        self._message(a, 'outbound', days_ago=1)            # messaged, then joined: counts
        self._message(b, 'outbound', status='failed', days_ago=1)   # never went out
        goal = self._goal(-2, 5, measures=(('new_candidates', 10), ('new_contacts', 10)))
        goal.campaign_ids |= inbound
        # a: written the local way; b: only a failed message; c: on the inbound list; one stranger.
        self._candidates(['099 000 0611', '+27990000622', '27990000633', '+27990000699'])
        self.env.invalidate_all()
        new, contacts = goal.measure_ids
        split = new._split()
        parts = {part['label']: part['count'] for part in split['parts']}
        self.assertEqual(parts['Messaged by Zzg sign-up drive'], 1)
        self.assertEqual(parts['On the contact list of Zzg USSD push'], 1, "a went to the first campaign, so only c is left")
        self.assertGreaterEqual(parts['Reached by neither campaign'], 2)
        self.assertEqual(sum(parts.values()), new.value, "the split adds up to the count")
        self.assertEqual(split['campaigns'][str(inbound.id)], 2, "a and c are both on the inbound list")
        self.assertFalse(contacts._split(), "only counts of people who join have a split")
        line = self.env['contact.centre.workspace'].with_user(self.agent).ws_campaign(self.campaign.id)['goals'][0]['measures'][0]['reached']
        self.assertEqual(line, '1 of these joined after this campaign messaged them')
        table = goal._report_data()['splits']
        self.assertEqual(table['columns'], ['New candidates'])
        self.assertEqual([(row['label'], row['counts'][0]) for row in table['lines']][:2],
                         [('Messaged by Zzg sign-up drive', 1), ('On the contact list of Zzg USSD push', 1)])
        html = self.env['ir.actions.report']._render_qweb_html('comm_goals.report_goal', goal.ids)[0].decode()
        self.assertIn('Where they came from', html)

    def test_message_after_joining_does_not_count(self):
        if 'chat2work.candidate' not in self.env:
            self.skipTest("Chat2Work is not installed")
        goal = self._goal(-3, 5, measures=(('new_candidates', 10),))
        joined = self._candidates(['+27990000611'])
        self._backdate(joined, 2)
        self._message(self.people[0], 'outbound', days_ago=1)
        self.env.invalidate_all()
        self.assertEqual(goal.measure_ids._split()['campaigns'][str(self.campaign.id)], 0)

    def test_split_is_kept_with_the_result(self):
        if 'chat2work.candidate' not in self.env:
            self.skipTest("Chat2Work is not installed")
        self._message(self.people[0], 'outbound', days_ago=4)
        joined = self._candidates(['+27990000611'])
        self._backdate(joined, 3)
        goal = self._goal(-5, -1, measures=(('new_candidates', 10),))
        measure = goal.measure_ids
        self.assertTrue(measure.frozen)
        kept = measure._split()
        self.assertEqual(kept['campaigns'][str(self.campaign.id)], 1)
        self._message(self.people[1], 'outbound', days_ago=4)
        late = self._candidates(['+27990000622'])
        self._backdate(late, 3)
        self.env.invalidate_all()
        self.assertEqual(measure._split(), kept)

    def test_report_page(self):
        self._backdate(self.people, 3)
        goal = self._goal(-5, -1, measures=(('new_contacts', 3), ('new_contacts', 5000), ('new_contacts', 0)))
        data = goal.with_user(self.agent)._report_data()
        self.assertTrue(data['finished'])
        self.assertEqual(data['result_label'], 'Result')
        met, short, no_target = data['rows']
        self.assertIn('over', met['gap']) if goal.measure_ids[0].value > 3 else self.assertIn('on target', met['gap'])
        self.assertEqual(met['tone'], 'ok')
        self.assertTrue(short['gap'].endswith('short'))
        self.assertEqual((short['tone'], short['tick']), ('warn', 100.0))
        self.assertEqual((no_target['gap'], no_target['tick'], no_target['target']), ('', False, '—'))
        html = self.env['ir.actions.report'].with_user(self.agent)._render_qweb_html('comm_goals.report_goal', goal.ids)[0].decode()
        self.assertIn('Zzg goal', html)
        self.assertIn('Zzg sign-up drive', html)
        self.assertIn('Counting stopped at the end of the last day', html)
        self.assertIn(short['gap'], html)
        self.assertFalse(data['splits'])
        self.assertNotIn('Where they came from', html)
        running = self._goal(-2, 7)
        self.assertEqual(running._report_data()['result_label'], 'So far')
        self.assertIn('so far', running._report_data()['rows'][0]['gap'])
        self.assertTrue(goal.action_report()['type'].startswith('ir.actions.'))

    def test_report_cost_is_for_billing_people_only(self):
        if 'comm.billing.event' not in self.env:
            self.skipTest("Ops Costs is not installed")
        boss = new_test_user(self.env, 'cg_boss', groups='base.group_user,contact_centre.group_contact_centre_agent,'
                                                          'comm_billing_core.group_billing_user')
        second = self.env['contact.centre.campaign'].create(
            {'name': 'Zzg second', 'campaign_type': 'outbound', 'channel': 'whatsapp'})
        for campaign, wamid, cost in ((self.campaign, 'wamid.ZZG1', 1.5), (self.campaign, 'wamid.ZZG2', 1.5),
                                      (second, 'wamid.ZZG3', 3.0)):
            self.env['contact.centre.message'].create({
                'contact_id': self.people[0].id, 'campaign_id': campaign.id, 'channel': 'whatsapp', 'direction': 'outbound',
                'status': 'delivered', 'message_timestamp': fields.Datetime.now(), 'body_text': 'Zzg',
                'provider_message_id': wamid})
            wa = self.env['whatsapp.message'].create(
                {'message_id': wamid, 'wa_id': '27990000611', 'message_timestamp': fields.Datetime.now()})
            event = self.env['comm.billing.event'].create({
                'channel': 'whatsapp', 'category': 'marketing', 'provider': 'Meta',
                'source_model': 'whatsapp.message', 'source_id': wa.id})
            event.write({'price_local': cost, 'price_usd': cost / 16.0, 'fx_rate': 16.0,
                         'currency_id': self.env.company.currency_id.id})
        goal = self._goal(-1, 5, measures=(('messages_delivered', 10),))
        goal.campaign_ids |= second
        self.assertFalse(goal.with_user(self.agent)._report_data()['cost'])
        cost = goal.with_user(boss)._report_data()['cost']
        money = self.env.company.currency_id.format
        self.assertEqual((cost['label'], cost['total']), ('Spent on 2 campaigns', money(6.0)))
        self.assertEqual(cost['per'], money(2.0), "6.00 over the three messages delivered")
        html = self.env['ir.actions.report'].with_user(self.agent)._render_qweb_html('comm_goals.report_goal', goal.ids)[0].decode()
        self.assertNotIn('Spent on 2 campaigns', html)
        html = self.env['ir.actions.report'].with_user(boss)._render_qweb_html('comm_goals.report_goal', goal.ids)[0].decode()
        self.assertIn('Spent on 2 campaigns', html)

    def test_pick_list_only_offers_what_is_installed(self):
        keys = [key for key, _label in self.env['comm.goal.measure']._selection_kind()]
        self.assertIn('new_contacts', keys)
        self.assertEqual('new_candidates' in keys, 'chat2work.candidate' in self.env)
