# -*- coding: utf-8 -*-
"""Goals: what a set of campaigns is meant to achieve, as counts with targets.

A goal has its own dates and one or more measures picked from a fixed list.
Each measure is a plain count from the database between the goal's first and
last day, for everyone, not only the people a campaign reached. Once the last
day has passed the counts are kept as they stood and no longer move."""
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
        return res

    def _freeze_finished(self):
        """Keep the result of every measure whose goal has ended, so it stops moving."""
        today = self._today()
        for measure in self.measure_ids.filtered(lambda m: not m.frozen and m.goal_id.date_end < today):
            value, breakdown = measure._count()
            measure.write({'final_value': value, 'final_breakdown': breakdown, 'frozen': True})

    @api.model
    def _cron_freeze_finished(self):
        self.search([('date_end', '<', self._today()), ('measure_ids.frozen', '=', False)])._freeze_finished()

    def _goal_data(self):
        """One goal as the workspace shows it."""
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
                'percent': min(100.0, m.percent),
                'standing': m.standing,
                'standing_label': dict(STANDINGS).get(m.standing, ''),
                'tone': TONES.get(m.standing, ''),
                'breakdown': m.breakdown or [],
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

    # ── The pick-list ────────────────────────────────────────────────
    @api.model
    def _catalogue(self):
        """Every measure a goal can count. `models` must all be installed for
        the measure to be offered; `count` is the method that works it out.
        Other add-ons add their own by extending this."""
        return [
            {'key': 'new_candidates', 'label': _("New candidates"), 'models': ['chat2work.candidate'],
             'hint': _("Candidate profiles created in the period."), 'count': '_count_new_candidates'},
            {'key': 'candidates_screened', 'label': _("New candidates who were screened"), 'models': ['chat2work.candidate'],
             'hint': _("Candidates who joined in the period and have been screened."), 'count': '_count_candidates_screened'},
            {'key': 'cvs_built', 'label': _("New candidates who built a CV"), 'models': ['chat2work.candidate'],
             'hint': _("Candidates who joined in the period and have a CV on file."), 'count': '_count_cvs_built'},
            {'key': 'interviews_booked', 'label': _("Interviews booked"), 'models': ['chat2work.interview.booking'],
             'hint': _("Interview bookings made in the period."), 'count': '_count_interviews_booked'},
            {'key': 'new_contacts', 'label': _("New contacts"), 'models': ['contact.centre.contact'],
             'hint': _("Contact Centre contacts created in the period."), 'count': '_count_new_contacts'},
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

    @api.model_create_multi
    def create(self, vals_list):
        labels = {m['key']: m['label'] for m in self._catalogue()}
        for vals in vals_list:
            if not vals.get('name') and vals.get('kind'):
                vals['name'] = labels.get(vals['kind'], vals['kind'])
        measures = super().create(vals_list)
        measures.goal_id._freeze_finished()
        return measures

    def write(self, vals):
        res = super().write(vals)
        if 'kind' in vals and 'frozen' not in vals:
            self.filtered('frozen').write({'frozen': False})
            self.goal_id._freeze_finished()
        return res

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

    def _count_new_candidates(self, start, end):
        return self.env['chat2work.candidate'].search_count(self._between('create_date', start, end)), []

    def _count_candidates_screened(self, start, end):
        domain = self._between('create_date', start, end) + [('stage', 'in', SCREENED_STAGES)]
        return self.env['chat2work.candidate'].search_count(domain), []

    def _count_cvs_built(self, start, end):
        Candidate = self.env['chat2work.candidate']
        domain = self._between('create_date', start, end) + [('cv_state', 'in', ('uploaded', 'built'))]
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

    # ── What the screens show ────────────────────────────────────────
    def _fmt_value(self, value):
        return formatLang(self.env, value, digits=0)

    @api.depends('kind', 'target', 'frozen', 'final_value', 'goal_id.date_start', 'goal_id.date_end', 'goal_id.campaign_ids')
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
