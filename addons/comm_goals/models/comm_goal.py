# -*- coding: utf-8 -*-
"""Goals: what a set of campaigns is meant to achieve, as counts with targets.

A goal has its own dates and one or more measures picked from a fixed list.
Each measure is a plain count from the database between the goal's first and
last day, for everyone, not only the people a campaign reached. Once the last
day has passed the counts are kept as they stood and no longer move."""
import re
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.misc import formatLang

DEFAULT_TZ = 'Africa/Johannesburg'
# A candidate at one of these stages has been screened.
SCREENED_STAGES = ('screened', 'put_forward', 'placed')
# A running measure this far under the pace is still only "slightly behind".
SLIGHTLY = 0.85
# A prediction is the average of this many periods before the goal.
PREDICT_PERIODS = 3

STANDINGS = [
    ('none', 'No target'),
    ('upcoming', 'Not started'),
    ('ahead', 'Ahead'),
    ('slightly', 'Slightly behind'),
    ('behind', 'Behind'),
    ('met', 'Target met'),
    ('short', 'Short of target'),
]
TONES = {'ahead': 'ok', 'met': 'ok', 'behind': 'warn', 'short': 'warn'}
# A campaign message with one of these statuses went out.
SENT = ('sent', 'delivered', 'read')


def _digits(raw):
    """A phone number as bare digits, so '082 123 4567' and '+27821234567' match."""
    digits = re.sub(r'\D', '', raw or '')
    if digits.startswith('0') and len(digits) == 10:
        digits = '27' + digits[1:]
    return digits


class CommGoal(models.Model):
    _name = 'comm.goal'
    _description = 'Goal'
    _inherit = ['mail.thread']
    _order = 'date_end desc, id desc'

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True)
    description = fields.Text('Notes')
    user_id = fields.Many2one('res.users', 'Set by', default=lambda self: self.env.user, tracking=True)
    date_start = fields.Date('First day', required=True, tracking=True, default=fields.Date.context_today)
    date_end = fields.Date('Last day', required=True, tracking=True,
                           help="Counting stops at the end of this day, whatever the campaigns' own dates are.")
    campaign_ids = fields.Many2many('contact.centre.campaign', 'comm_goal_campaign_rel', 'goal_id', 'campaign_id',
                                    string='Campaigns', help="The campaigns working towards this goal.")
    measure_ids = fields.One2many('comm.goal.measure', 'goal_id', 'What is counted', copy=True)
    state = fields.Selection([('upcoming', 'Not started'), ('running', 'Running'), ('finished', 'Finished')],
                             compute='_compute_period')
    period_label = fields.Char('Period', compute='_compute_period')
    pace = fields.Float('Time used (%)', compute='_compute_period',
                        help="How much of the goal's period has passed. A measure at this share of its target is on pace.")

    @api.constrains('date_start', 'date_end')
    def _check_dates(self):
        for goal in self:
            if goal.date_end < goal.date_start:
                raise ValidationError(_("The last day of a goal cannot be before its first day."))

    @api.model
    def _tz(self):
        return pytz.timezone(self.env.context.get('tz') or self.env.user.tz or DEFAULT_TZ)

    @api.model
    def _today(self):
        return datetime.now(self._tz()).date()

    @api.depends('date_start', 'date_end')
    def _compute_period(self):
        today = self._today()
        for goal in self:
            if not goal.date_start or not goal.date_end:
                goal.state, goal.period_label, goal.pace = 'upcoming', '', 0.0
                continue
            total = (goal.date_end - goal.date_start).days + 1
            if today < goal.date_start:
                goal.state, goal.pace, day = 'upcoming', 0.0, _("starts in %s days", (goal.date_start - today).days)
            elif today > goal.date_end:
                goal.state, goal.pace, day = 'finished', 100.0, _("counting stopped on %s", goal._fmt(goal.date_end))
            else:
                used = (today - goal.date_start).days + 1
                goal.state, goal.pace = 'running', round(100.0 * used / total, 1)
                day = _("day %(used)s of %(total)s", used=used, total=total)
            goal.period_label = _("%(start)s to %(end)s, %(day)s",
                                  start=goal._fmt(goal.date_start), end=goal._fmt(goal.date_end), day=day)

    @api.model
    def _fmt(self, day):
        return '%d %s' % (day.day, day.strftime('%b %Y'))

    def _range_utc(self):
        """The goal's period as naive UTC datetimes: start of the first day up
        to (not including) the start of the day after the last."""
        self.ensure_one()
        tz = self._tz()

        def utc(day):
            return tz.localize(datetime.combine(day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        return utc(self.date_start), utc(self.date_end + timedelta(days=1))

    def write(self, vals):
        res = super().write(vals)
        if 'date_start' in vals or 'date_end' in vals or 'campaign_ids' in vals:
            # The period or the campaigns changed, so kept results no longer stand.
            self.measure_ids.filtered('frozen').write({'frozen': False})
            self._freeze_finished()
        if 'date_start' in vals or 'date_end' in vals:
            # The prediction looks at the periods before the first day, so it moves with the dates.
            self.measure_ids._set_prediction()
        return res

    def _freeze_finished(self):
        """Keep the result of every measure whose goal has ended, so it stops moving."""
        today = self._today()
        for measure in self.measure_ids.filtered(lambda m: not m.frozen and m.goal_id.date_end < today):
            value, breakdown = measure._count()
            measure.write({'final_value': value, 'final_breakdown': breakdown,
                           'final_split': measure._split_now(), 'frozen': True})

    @api.model
    def _cron_freeze_finished(self):
        self.search([('date_end', '<', self._today()), ('measure_ids.frozen', '=', False)])._freeze_finished()

    # ── Who the campaigns reached ────────────────────────────────────
    def _reach(self):
        """{campaign id: {phone digits: when the campaign first messaged them}}.
        People on an inbound campaign's list have no time: they always count."""
        self.ensure_one()
        end = self._range_utc()[1]
        Message = self.env['contact.centre.message'].sudo()
        reach = {}
        for campaign in self._reach_order():
            people = {}
            if campaign.campaign_type == 'outbound':
                groups = Message._read_group(
                    [('campaign_id', '=', campaign.id), ('direction', '=', 'outbound'), ('status', 'in', SENT),
                     ('message_timestamp', '<', end)], ['contact_id'], ['message_timestamp:min'])
                for contact, first in groups:
                    if _digits(contact.phone_number):
                        people[_digits(contact.phone_number)] = first
            else:
                for contact in campaign.contact_ids:
                    if _digits(contact.phone_number):
                        people[_digits(contact.phone_number)] = False
            reach[campaign.id] = people
        return reach

    def _reach_order(self):
        """The goal's campaigns, those that send messages first: a person two
        campaigns reached is put down to the one that messaged them."""
        return self.campaign_ids.sudo().sorted(lambda c: (c.campaign_type != 'outbound', c.id))

    def _reach_label(self, campaign):
        if campaign.campaign_type == 'outbound':
            return _("Messaged by %s", campaign.name)
        return _("On the contact list of %s", campaign.name)

    # ── The report ───────────────────────────────────────────────────
    def action_describe(self):
        """Open the box where a count is described in the manager's own words."""
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'comm.goal.describe', 'view_mode': 'form',
                'target': 'new', 'name': _("Describe a count"), 'context': {'default_goal_id': self.id}}

    def action_report(self):
        self.ensure_one()
        return self.env.ref('comm_goals.action_report_goal').report_action(self)

    def _cost(self):
        """What the goal's campaigns cost, for people who may see billing."""
        self.ensure_one()
        Workspace = self.env['contact.centre.workspace']
        if not self.campaign_ids or Workspace._billing() is None:
            return False
        cost, charges, unpriced, free = Workspace._campaign_charges(self.campaign_ids.ids)
        notes = []
        if not charges:
            notes.append(_("Nothing has been charged for these campaigns yet."))
        if unpriced:
            notes.append(_("%s charges have no rate yet and count as zero.", unpriced))
        if free:
            notes.append(_("%s messages went out free of charge.", free))
        count = len(self.campaign_ids)
        res = {
            'label': _("Spent on %s campaigns", count) if count > 1 else _("Spent on the campaign"),
            'total': Workspace._money(cost),
            'note': ' '.join(notes),
            'per_label': '', 'per': '',
        }
        first = self.measure_ids.filtered(lambda m: m._per_unit())[:1]
        if first and first.value and cost:
            res.update(per_label=_("For each one under \"%s\"", first.name), per=Workspace._money(cost / first.value))
        return res

    def _report_data(self):
        """Everything the report page shows."""
        self.ensure_one()
        finished = self.state == 'finished'
        rows = []
        for m in self.measure_ids:
            scale = max(m.value, m.target, m.prediction) or 1.0
            gap = ''
            if m.target and finished:
                diff = m.value - m.target
                gap = (_("%(percent)s%%, %(n)s over", percent=round(m.percent), n=m._fmt_value(diff)) if diff > 0
                       else _("%(percent)s%%, on target", percent=round(m.percent)) if not diff
                       else _("%(percent)s%%, %(n)s short", percent=round(m.percent), n=m._fmt_value(-diff)))
            elif m.target and self.state == 'running':
                gap = _("%(percent)s%% so far", percent=round(m.percent))
            split = m._split()
            rows.append({
                'name': m.name, 'hint': m.hint, 'value': m.value_label, 'target': m.target_label or '—',
                'fill': round(100.0 * m.value / scale, 1),
                'tick': round(100.0 * m.target / scale, 1) if m.target else False,
                'predicted': m.prediction_label or '—',
                'ptick': round(100.0 * m.prediction / scale, 1) if m.prediction else False,
                'basis': m.prediction_note or '',
                'gap': gap, 'tone': TONES.get(m.standing, ''),
                'standing': dict(STANDINGS).get(m.standing, ''),
                'breakdown': m.breakdown or [],
                'split': split['parts'] if split and m.value else [],
            })
        # One table for every count of people: a line for each campaign, a column for each count.
        split_rows = [row for row in rows if row['split']]
        splits = False
        if split_rows:
            splits = {
                'columns': [row['name'] for row in split_rows],
                'lines': [{'label': part['label'], 'counts': [row['split'][i]['count'] for row in split_rows]}
                          for i, part in enumerate(split_rows[0]['split'])],
                'totals': [row['value'] for row in split_rows],
            }
        return {
            'finished': finished,
            'state': dict(self._fields['state']._description_selection(self.env)).get(self.state, ''),
            'result_label': _("Result") if finished else _("So far"),
            'campaigns': self._reach_order().mapped('name'),
            'rows': rows,
            'predicted': any(m.prediction for m in self.measure_ids),
            'splits': splits,
            'cost': self._cost(),
            'printed': self._fmt(self._today()),
        }

    def _goal_data(self, campaign=None):
        """One goal as the workspace shows it, on `campaign` when given."""
        self.ensure_one()
        others = len(self.campaign_ids) - 1
        return {
            'id': self.id,
            'name': self.name,
            'period': self.period_label,
            'state': self.state,
            'pace': self.pace if self.state == 'running' else False,
            'shared': _("Shared with %s other campaigns", others) if others > 1
                      else _("Shared with 1 other campaign") if others == 1 else '',
            'measures': [{
                'id': m.id,
                'name': m.name,
                'hint': m.hint,
                'value': m.value_label,
                'target': m.target_label,
                'prediction': m.prediction_label,
                'percent': min(100.0, m.percent),
                'standing': m.standing,
                'standing_label': dict(STANDINGS).get(m.standing, ''),
                'tone': TONES.get(m.standing, ''),
                'breakdown': m.breakdown or [],
                'reached': m._reached_line(campaign) if campaign else '',
            } for m in self.measure_ids],
        }


class CommGoalMeasure(models.Model):
    _name = 'comm.goal.measure'
    _description = 'Goal measure'
    _order = 'sequence, id'

    goal_id = fields.Many2one('comm.goal', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    kind = fields.Selection(selection='_selection_kind', string='Count', required=True)
    name = fields.Char('Shown as', required=True)
    hint = fields.Char('What it counts', compute='_compute_hint')
    target = fields.Float(digits=(16, 0), help="The number you commit to reaching by the goal's last day.")
    prediction = fields.Float(digits=(16, 0), readonly=True, copy=False,
                              help="What the periods before the goal suggest this count will reach. "
                                   "Worked out when the line is added, and kept to compare with the result.")
    prediction_note = fields.Char('How it was predicted', readonly=True, copy=False)
    prediction_label = fields.Char('Predicted', compute='_compute_value')
    value = fields.Float('So far', compute='_compute_value')
    breakdown = fields.Json(compute='_compute_value')
    value_label = fields.Char('So far', compute='_compute_value')
    target_label = fields.Char('Target', compute='_compute_value')
    breakdown_label = fields.Char('Split', compute='_compute_value')
    percent = fields.Float('Of target (%)', compute='_compute_value')
    standing = fields.Selection(STANDINGS, compute='_compute_value')
    frozen = fields.Boolean(readonly=True, copy=False)
    final_value = fields.Float(readonly=True, copy=False)
    final_breakdown = fields.Json(readonly=True, copy=False)
    final_split = fields.Json(readonly=True, copy=False)

    # ── The pick-list ────────────────────────────────────────────────
    @api.model
    def _catalogue(self):
        """Every measure a goal can count. `models` must all be installed for
        the measure to be offered; `count` is the method that works it out.
        `predict` marks a count that can be predicted from earlier periods
        (one that follows the goal's own campaigns cannot). `people`, when there, is the method that lists who was counted, so the
        report can say how many of them the goal's campaigns reached.
        Other add-ons add their own by extending this."""
        return [
            {'key': 'new_candidates', 'label': _("New candidates"), 'models': ['chat2work.candidate'],
             'hint': _("Candidate profiles created in the period."), 'count': '_count_new_candidates',
             'people': '_people_candidates', 'predict': True},
            {'key': 'candidates_screened', 'label': _("New candidates who were screened"), 'models': ['chat2work.candidate'],
             'hint': _("Candidates who joined in the period and have been screened."), 'count': '_count_candidates_screened',
             'people': '_people_candidates', 'predict': True},
            {'key': 'cvs_built', 'label': _("New candidates who built a CV"), 'models': ['chat2work.candidate'],
             'hint': _("Candidates who joined in the period and have a CV on file."), 'count': '_count_cvs_built',
             'people': '_people_candidates', 'predict': True},
            {'key': 'interviews_booked', 'label': _("Interviews booked"), 'models': ['chat2work.interview.booking'],
             'hint': _("Interview bookings made in the period."), 'count': '_count_interviews_booked', 'predict': True},
            {'key': 'new_contacts', 'label': _("New contacts"), 'models': ['contact.centre.contact'],
             'hint': _("Contact Centre contacts created in the period."), 'count': '_count_new_contacts', 'predict': True},
            {'key': 'messages_delivered', 'label': _("Campaign messages delivered"), 'models': ['contact.centre.message'],
             'hint': _("Messages from the goal's campaigns that reached the phone in the period."),
             'count': '_count_messages_delivered'},
            {'key': 'replies', 'label': _("People who replied"), 'models': ['contact.centre.message'],
             'hint': _("Contacts on the goal's campaigns who wrote in during the period."), 'count': '_count_replies'},
        ]

    @api.model
    def _available(self):
        return [m for m in self._catalogue() if all(name in self.env for name in m['models'])]

    @api.model
    def _selection_kind(self):
        return [(m['key'], m['label']) for m in self._available()]

    def _entry(self):
        self.ensure_one()
        return next((m for m in self._catalogue() if m['key'] == self.kind), None)

    @api.depends('kind')
    def _compute_hint(self):
        for measure in self:
            entry = measure._entry() if measure.kind else None
            measure.hint = entry['hint'] if entry else ''

    @api.onchange('kind')
    def _onchange_kind(self):
        entry = self._entry() if self.kind else None
        if entry:
            self.name = entry['label']
        self.prediction, self.prediction_note = self._predict()

    @api.model_create_multi
    def create(self, vals_list):
        labels = {m['key']: m['label'] for m in self._catalogue()}
        for vals in vals_list:
            if not vals.get('name') and vals.get('kind'):
                vals['name'] = labels.get(vals['kind'], vals['kind'])
        measures = super().create(vals_list)
        measures._set_prediction()
        measures.goal_id._freeze_finished()
        return measures

    @api.model
    def _recount_fields(self):
        """Fields that change what a line counts."""
        return ['kind']

    def write(self, vals):
        res = super().write(vals)
        if 'frozen' not in vals and any(name in vals for name in self._recount_fields()):
            self.filtered('frozen').write({'frozen': False})
            self._set_prediction()
            self.goal_id._freeze_finished()
        return res

    # ── Prediction ───────────────────────────────────────────────────
    def _predict(self):
        """(prediction, how it was made): the average of the same count over
        the periods of the same length just before the goal. Periods from
        before there was anything to count are left out. (0, why) when there
        is nothing to go on. Plain arithmetic, no AI."""
        self.ensure_one()
        entry = self._entry() if self.kind else None
        goal = self.goal_id
        if not entry or not entry.get('predict') or not goal.date_start or not goal.date_end \
                or goal.date_end < goal.date_start or not all(name in self.env for name in entry['models']):
            return 0.0, ''
        start = goal._range_utc()[0]
        days = (goal.date_end - goal.date_start).days + 1
        count = getattr(self.sudo(), entry['count'])
        counts = [count(start - timedelta(days=days * i), start - timedelta(days=days * (i - 1)))[0]
                  for i in range(PREDICT_PERIODS, 0, -1)]            # oldest first
        while counts and not counts[0]:
            counts.pop(0)
        if not counts:
            return 0.0, _("Nothing to go on: this count was zero in the %(n)s periods of %(days)s days before the goal.",
                          n=PREDICT_PERIODS, days=days)
        value = float(int(sum(counts) / len(counts) + 0.5))
        listed = ', '.join(self._fmt_value(c) for c in counts)
        if len(counts) == 1:
            return value, _("The same count in the %(days)s days before the goal: %(list)s.", days=days, list=listed)
        return value, _("Average of the same count in the %(n)s periods of %(days)s days before the goal: %(list)s.",
                        n=len(counts), days=days, list=listed)

    def _set_prediction(self):
        for measure in self:
            value, note = measure._predict()
            measure.write({'prediction': value, 'prediction_note': note})

    # ── Counting ─────────────────────────────────────────────────────
    def _count(self):
        """(value, breakdown) for the goal's whole period, counted now."""
        self.ensure_one()
        entry = self._entry()
        if not entry or not all(name in self.env for name in entry['models']):
            return 0.0, []
        start, end = self.goal_id._range_utc()
        value, breakdown = getattr(self.sudo(), entry['count'])(start, end)
        return float(value), breakdown

    def _between(self, field, start, end):
        return [(field, '>=', start), (field, '<', end)]

    def _candidate_domain(self, start, end):
        domain = self._between('create_date', start, end)
        if self.kind == 'candidates_screened':
            domain += [('stage', 'in', SCREENED_STAGES)]
        elif self.kind == 'cvs_built':
            domain += [('cv_state', 'in', ('uploaded', 'built'))]
        return domain

    def _count_new_candidates(self, start, end):
        return self.env['chat2work.candidate'].search_count(self._candidate_domain(start, end)), []

    def _count_candidates_screened(self, start, end):
        return self.env['chat2work.candidate'].search_count(self._candidate_domain(start, end)), []

    def _people_candidates(self, start, end):
        """(phone, when they joined) for every candidate the measure counts."""
        rows = self.env['chat2work.candidate'].search_read(self._candidate_domain(start, end), ['phone', 'create_date'])
        return [(row['phone'], row['create_date']) for row in rows]

    def _count_cvs_built(self, start, end):
        Candidate = self.env['chat2work.candidate']
        domain = self._candidate_domain(start, end)
        total = Candidate.search_count(domain)
        if 'cv_source' not in Candidate._fields:
            return total, []
        labels = dict(Candidate._fields['cv_source']._description_selection(self.env))
        groups = Candidate._read_group(domain, ['cv_source'], ['__count'])
        breakdown = [{'label': labels.get(source) or _("Not recorded"), 'count': count}
                     for source, count in sorted(groups, key=lambda g: -g[1])]
        return total, breakdown

    def _count_interviews_booked(self, start, end):
        return self.env['chat2work.interview.booking'].search_count(self._between('create_date', start, end)), []

    def _count_new_contacts(self, start, end):
        return self.env['contact.centre.contact'].search_count(self._between('create_date', start, end)), []

    def _count_messages_delivered(self, start, end):
        domain = self._between('message_timestamp', start, end) + [
            ('campaign_id', 'in', self.goal_id.campaign_ids.ids), ('direction', '=', 'outbound'),
            ('status', 'in', ('delivered', 'read'))]
        return self.env['contact.centre.message'].search_count(domain), []

    def _count_replies(self, start, end):
        domain = self._between('message_timestamp', start, end) + [
            ('contact_id', 'in', self.goal_id.campaign_ids.contact_ids.ids), ('direction', '=', 'inbound')]
        groups = self.env['contact.centre.message']._read_group(domain, ['contact_id'])
        return len(groups), []

    # ── Where the counted people came from ───────────────────────────
    def _split_now(self):
        """How many of the people counted each of the goal's campaigns had
        reached before they were counted. Information only: the count itself
        is for everyone. False when the measure does not count people.

        `parts` adds up to the count (a person reached by two campaigns goes
        to the one
        that messaged them); `campaigns` is each campaign's own number."""
        self.ensure_one()
        entry = self._entry()
        goal = self.goal_id
        if not entry or not entry.get('people') or not goal.campaign_ids \
                or not all(name in self.env for name in entry['models']):
            return False
        start, end = goal._range_utc()
        people = getattr(self.sudo(), entry['people'])(start, end)
        if people is None:        # this line does not count people after all
            return False
        reach = goal._reach()
        own = dict.fromkeys(reach, 0)
        first = dict.fromkeys(reach, 0)
        neither = 0
        for phone, at in people:
            digits = _digits(phone)
            hits = [cid for cid, people in reach.items()
                    if digits in people and (not people[digits] or people[digits] <= at)]
            for cid in hits:
                own[cid] += 1
            if hits:
                first[hits[0]] += 1
            else:
                neither += 1
        parts = [{'label': goal._reach_label(campaign), 'count': first[campaign.id]} for campaign in goal._reach_order()]
        parts.append({'label': _("Reached by neither campaign") if len(reach) == 2
                      else _("Not reached by the campaign") if len(reach) == 1
                      else _("Reached by none of the campaigns"), 'count': neither})
        return {'parts': parts, 'campaigns': {str(cid): n for cid, n in own.items()}}

    def _split(self):
        self.ensure_one()
        if self.frozen and self.final_split:
            return self.final_split
        return self._split_now()

    def _reached_line(self, campaign):
        """'12 of these are people this campaign messaged', for the workspace."""
        split = self._split()
        if not split or not self.value:
            return ''
        count = split['campaigns'].get(str(campaign.id), 0)
        if campaign.campaign_type == 'outbound':
            return _("%s of these joined after this campaign messaged them", count)
        return _("%s of these are on this campaign's contact list", count)

    def _per_unit(self):
        """True when a cost for each one counted makes sense."""
        return True

    # ── What the screens show ────────────────────────────────────────
    def _fmt_value(self, value):
        return formatLang(self.env, value, digits=0)

    @api.depends('kind', 'target', 'prediction', 'frozen', 'final_value', 'goal_id.date_start', 'goal_id.date_end', 'goal_id.campaign_ids')
    def _compute_value(self):
        for measure in self:
            goal = measure.goal_id
            if not measure.kind or not goal.date_start or not goal.date_end:
                measure.value, measure.breakdown = 0.0, []
            elif measure.frozen:
                measure.value, measure.breakdown = measure.final_value, measure.final_breakdown or []
            else:
                measure.value, measure.breakdown = measure._count()
            measure.value_label = measure._fmt_value(measure.value)
            measure.target_label = measure._fmt_value(measure.target) if measure.target else ''
            measure.prediction_label = measure._fmt_value(measure.prediction) if measure.prediction else ''
            measure.breakdown_label = ', '.join('%s: %s' % (part['label'], part['count']) for part in measure.breakdown or [])
            measure.percent = round(100.0 * measure.value / measure.target, 1) if measure.target else 0.0
            measure.standing = measure._standing(goal)

    def _standing(self, goal):
        if not self.target:
            return 'none'
        if goal.state == 'upcoming':
            return 'upcoming'
        if goal.state == 'finished':
            return 'met' if self.value >= self.target else 'short'
        if self.percent >= goal.pace:
            return 'ahead'
        return 'slightly' if self.percent >= goal.pace * SLIGHTLY else 'behind'
