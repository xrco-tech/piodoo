# -*- coding: utf-8 -*-
"""Who a campaign may message, and when.

Three checks sit in front of every campaign send:

- Opt-out: a contact who asked us to stop gets nothing from any campaign.
  STOP (and a few like it) on WhatsApp or SMS records the request; START
  lifts it again.
- Consent: a marketing campaign only goes to contacts with consent on record,
  either because they agreed or because they are an existing customer.
- Sending hours: a marketing campaign only sends Monday to Friday 08:00 to
  20:00 and Saturday 09:00 to 13:00, South African time, and never on a Sunday
  or a public holiday. Outside those hours it waits and carries on later.

A campaign marked as a service message (an appointment, a delivery, an account
notice) skips the consent and hours checks, never the opt-out.
"""

import logging
import re
from datetime import date, datetime, timedelta

import pytz

from odoo import _, api, fields, models

_logger = logging.getLogger(__name__)

TZ = pytz.timezone('Africa/Johannesburg')
STOP_WORDS = {'STOP', 'STOP ALL', 'STOPALL', 'UNSUBSCRIBE', 'OPT OUT', 'OPTOUT', 'OPT-OUT', 'END', 'CANCEL', 'QUIT'}
START_WORDS = {'START', 'UNSTOP', 'OPT IN', 'OPTIN', 'OPT-IN'}
STOPPED_REPLY = "Done. We won't send you any more messages like this. Reply START if you change your mind."
STARTED_REPLY = "Welcome back. You will get our messages again. Reply STOP at any time to opt out."
OPT_OUT_LINE = "Reply STOP to opt out."
EXTRA_DAYS_PARAM = 'contact_centre.no_marketing_dates'
HOURS_WORDS = "Monday to Friday 08:00 to 20:00 and Saturday 09:00 to 13:00, never on a Sunday or a public holiday"
REASONS = ('opted_out', 'no_consent')


def _easter(year):
    """Easter Sunday (Gregorian), by the anonymous algorithm."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def sa_public_holidays(year):
    """South Africa's public holidays for a year (Public Holidays Act, 1994).

    A holiday that falls on a Sunday moves the day off to the Monday after it,
    and both days count here. Days declared for one year only (an election
    day, say) are not known to this list: add them in Settings.
    """
    easter = _easter(year)
    days = {
        date(year, 1, 1), date(year, 3, 21), easter - timedelta(days=2), easter + timedelta(days=1),
        date(year, 4, 27), date(year, 5, 1), date(year, 6, 16), date(year, 8, 9),
        date(year, 9, 24), date(year, 12, 16), date(year, 12, 25), date(year, 12, 26),
    }
    return days | {day + timedelta(days=1) for day in days if day.weekday() == 6}


def marketing_allowed(moment, extra_days=()):
    """Whether direct marketing may go out at this moment (a time in South Africa).

    Consumer Protection Act regulation 4: not on Sundays or public holidays,
    not on Saturdays before 09:00 or after 13:00, and not on other days
    between 20:00 and 08:00.
    """
    day, weekday, hour = moment.date(), moment.weekday(), moment.hour
    if weekday == 6 or day in sa_public_holidays(day.year) or day in set(extra_days):
        return False
    if weekday == 5:
        return 9 <= hour < 13
    return 8 <= hour < 20


def next_marketing_opening(moment, extra_days=()):
    """The next moment marketing may go out, from this one (South African time)."""
    if marketing_allowed(moment, extra_days):
        return moment
    step = moment.replace(minute=0, second=0, microsecond=0)
    for _hour in range(24 * 21):
        step += timedelta(hours=1)
        if marketing_allowed(step, extra_days):
            return step
    return False


def _word(body):
    return re.sub(r'[\s.!]+', ' ', (body or '')).strip().upper()


class ContactCentreContact(models.Model):
    _inherit = 'contact.centre.contact'

    marketing_consent = fields.Selection([
        ('none', 'No record'),
        ('given', 'They agreed'),
        ('customer', 'Existing customer'),
    ], 'Marketing consent', default='none', required=True, copy=False,
        help="Marketing campaigns only go to people who agreed to get them, or who are already "
             "customers and were given the chance to say no. With no record, they are left out.")
    marketing_consent_date = fields.Date('Consent recorded on', copy=False)
    marketing_consent_note = fields.Char(
        'How we know', copy=False,
        help="Where the consent came from: a form, a call, a signed document.")
    opted_out = fields.Boolean(
        'Asked us to stop', copy=False, index=True,
        help="This person asked not to get campaign messages. No campaign sends to them until this is lifted.")
    opted_out_at = fields.Datetime('Asked to stop on', copy=False)
    opted_out_how = fields.Char('How they asked', copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._cc_stamp(vals)
        return super().create(vals_list)

    def write(self, vals):
        vals = dict(vals)
        self._cc_stamp(vals)
        return super().write(vals)

    @api.model
    def _cc_stamp(self, vals):
        """Date a consent or an opt-out that arrives without one."""
        if vals.get('marketing_consent') in ('given', 'customer') and 'marketing_consent_date' not in vals:
            vals['marketing_consent_date'] = fields.Date.context_today(self)
        if 'opted_out' in vals and 'opted_out_at' not in vals:
            vals['opted_out_at'] = fields.Datetime.now() if vals['opted_out'] else False
            if not vals['opted_out']:
                vals.setdefault('opted_out_how', False)

    def _cc_stop_word(self, channel, body):
        """Record STOP or START sent by this contact. Returns 'stop', 'start' or False."""
        self.ensure_one()
        word = _word(body)
        if word in STOP_WORDS:
            if not self.opted_out:
                self.sudo().write({'opted_out': True, 'opted_out_how': _("Sent %(word)s on %(channel)s", word=word, channel=channel)})
            return 'stop'
        if word in START_WORDS and self.opted_out:
            self.sudo().write({'opted_out': False})
            return 'start'
        return False


class ContactCentreCampaign(models.Model):
    _inherit = 'contact.centre.campaign'

    purpose = fields.Selection([
        ('marketing', 'Marketing'),
        ('service', 'Service message'),
    ], 'Purpose', default='marketing', required=True, tracking=True,
        help="Marketing: selling or promoting something. It only goes to people with consent on record, "
             "and only during the hours the law allows.\n"
             "Service message: something the person needs to know about what they already have with us, "
             "such as an appointment or an account notice. It is not held back for consent or hours.\n"
             "Either way, nobody who asked us to stop gets it.")
    left_out = fields.Json('Left out, by reason', copy=False)
    left_out_count = fields.Integer('Left out', compute='_compute_left_out')
    left_out_words = fields.Char('Who was left out', compute='_compute_left_out')
    send_note = fields.Char('Sending now?', compute='_compute_send_note')

    @api.depends('left_out')
    def _compute_left_out(self):
        for campaign in self:
            counts = campaign.left_out or {}
            campaign.left_out_count = sum(counts.get(reason, 0) for reason in REASONS)
            campaign.left_out_words = campaign._left_out_words(counts)

    @api.model
    def _left_out_words(self, counts):
        parts = []
        if counts.get('opted_out'):
            parts.append(_("%s asked us to stop", counts['opted_out']))
        if counts.get('no_consent'):
            parts.append(_("%s with no consent on record", counts['no_consent']))
        return ', '.join(parts)

    @api.depends('state', 'purpose', 'campaign_type')
    def _compute_send_note(self):
        allowed = self._marketing_allowed_now()
        for campaign in self:
            waiting = (campaign.state == 'running' and campaign.campaign_type == 'outbound'
                       and campaign.purpose == 'marketing' and not allowed)
            campaign.send_note = _("Waiting. Marketing messages only go out %s.", HOURS_WORDS) if waiting else False

    @api.model
    def _extra_no_marketing_days(self):
        raw = self.env['ir.config_parameter'].sudo().get_param(EXTRA_DAYS_PARAM) or ''
        days = set()
        for piece in re.split(r'[,;\s]+', raw):
            try:
                days.add(datetime.strptime(piece, '%Y-%m-%d').date())
            except ValueError:
                continue
        return days

    @api.model
    def _marketing_allowed_now(self):
        moment = pytz.utc.localize(fields.Datetime.now()).astimezone(TZ)
        return marketing_allowed(moment, self._extra_no_marketing_days())

    def _may_send_now(self):
        """Service messages go at any time; marketing only in the allowed hours."""
        self.ensure_one()
        return self.purpose != 'marketing' or self._marketing_allowed_now()

    def _left_out_reason(self, contact):
        """Why this contact gets nothing from this campaign, or False."""
        self.ensure_one()
        if contact.opted_out:
            return 'opted_out'
        if self.purpose == 'marketing' and contact.marketing_consent not in ('given', 'customer'):
            return 'no_consent'
        return False

    def _count_left_out(self, counts, people=None):
        """Add to the totals, and keep who was left out and why."""
        self.ensure_one()
        if not counts:
            return
        total = dict(self.left_out or {})
        for reason, number in counts.items():
            total[reason] = total.get(reason, 0) + number
        self.left_out = total
        if people:
            self.env['contact.centre.campaign.left.out'].sudo().create([
                {'campaign_id': self.id, 'contact_id': contact.id, 'reason': reason} for contact, reason in people])

    def _clear_left_out(self):
        self.env['contact.centre.campaign.left.out'].sudo().search([('campaign_id', 'in', self.ids)]).unlink()
        self.write({'left_out': False})

    @api.model
    def _next_marketing_opening(self):
        """When marketing may next go out, as a South African time; now, if it may already."""
        moment = pytz.utc.localize(fields.Datetime.now()).astimezone(TZ)
        return next_marketing_opening(moment, self._extra_no_marketing_days())

    def _campaign_body(self, channel):
        """The template's words; marketing on WhatsApp or SMS always says how to opt out."""
        self.ensure_one()
        body = self.template_id.body_text or ''
        if self.purpose == 'marketing' and channel in ('whatsapp', 'sms') and 'STOP' not in body.upper():
            body = ('%s %s' % (body.rstrip(), OPT_OUT_LINE)).strip()
        return body


class ContactCentreAutomation(models.Model):
    _inherit = 'contact.centre.automation'

    @api.model
    def _cc_confirm_stop_word(self, contact, channel, stop_word):
        """Tell the person their STOP or START was heard, on the channel they used."""
        body = STOPPED_REPLY if stop_word == 'stop' else STARTED_REPLY
        if channel == 'whatsapp':
            self.browse()._fire_whatsapp(contact, body)
        elif channel == 'sms':
            self.browse()._fire_sms(contact, body)


class ContactCentreCampaignLeftOut(models.Model):
    _name = 'contact.centre.campaign.left.out'
    _description = 'Contact left out of a campaign'
    _order = 'id'

    campaign_id = fields.Many2one('contact.centre.campaign', 'Campaign', required=True, ondelete='cascade', index=True)
    contact_id = fields.Many2one('contact.centre.contact', 'Contact', required=True, ondelete='cascade', index=True)
    reason = fields.Selection([
        ('opted_out', 'Asked us to stop'),
        ('no_consent', 'No consent on record'),
    ], 'Why', required=True)
