# -*- coding: utf-8 -*-
from datetime import datetime

import pytz

from odoo import api, fields, models


class CommVoipAccount(models.Model):
    _inherit = 'comm.voip.account'

    ivr_bot_ids = fields.One2many('comm.bot', 'voip_account_id', string='Call menu flow')
    ivr_hours = fields.Boolean('Only during open hours',
        help='Off: the call menu answers at any hour.')
    ivr_days = fields.Selection([
        ('weekdays', 'Monday to Friday'),
        ('every', 'Every day'),
    ], string='Open days', default='weekdays', required=True)
    ivr_open_from = fields.Float('Opens at', default=8.0)
    ivr_open_to = fields.Float('Closes at', default=17.0)
    ivr_tz = fields.Selection(lambda self: [(tz, tz) for tz in pytz.common_timezones],
                              string='Time zone', default='Africa/Johannesburg', required=True)
    ivr_closed_text = fields.Text('Said when closed',
        default='We are closed right now. To ask for a call back, press 1.')
    ivr_closed_callback = fields.Boolean('Offer a call back when closed', default=True,
        help='The caller presses 1 and is put on the list of call backs to make.')
    ivr_no_key = fields.Selection([
        ('goodbye', 'Say goodbye'),
        ('callback', 'Take a call back request'),
    ], string='After no key three times', default='goodbye', required=True)
    ivr_goodbye_text = fields.Text('Said when no key is pressed',
        default='We did not get a key. Goodbye.')
    ivr_callback_text = fields.Text('Said when a call back is taken',
        default='Thank you. We will call you back on this number.')
    ivr_session_count = fields.Integer(compute='_compute_ivr_counts')
    ivr_callback_count = fields.Integer(compute='_compute_ivr_counts')

    def _compute_ivr_counts(self):
        Session = self.env['comm.voip.ivr.session']
        Callback = self.env['comm.voip.callback']
        for account in self:
            account.ivr_session_count = Session.search_count([('account_id', '=', account.id)])
            account.ivr_callback_count = Callback.search_count(
                [('account_id', '=', account.id), ('state', '=', 'open')])

    def _ivr_open_now(self, now=None):
        """Whether the call menu answers at this moment."""
        self.ensure_one()
        if not self.ivr_hours:
            return True
        now = (now or datetime.utcnow()).replace(tzinfo=pytz.utc).astimezone(
            pytz.timezone(self.ivr_tz or 'Africa/Johannesburg'))
        if self.ivr_days == 'weekdays' and now.weekday() > 4:
            return False
        hour = now.hour + now.minute / 60.0
        return self.ivr_open_from <= hour < self.ivr_open_to

    def _ivr_hours_text(self):
        self.ensure_one()
        if not self.ivr_hours:
            return 'at any hour'

        def clock(value):
            return '%02d:%02d' % (int(value), round((value % 1) * 60))
        days = 'Monday to Friday' if self.ivr_days == 'weekdays' else 'every day'
        return '%s, %s to %s' % (days, clock(self.ivr_open_from), clock(self.ivr_open_to))

    @api.model
    def _ivr_for_number(self, number):
        """The line a call to this number came in on, among the lines a flow
        answers. The exchange may give the number in any form, or none."""
        accounts = self.sudo().search([('ivr_bot_ids', '!=', False)])
        if len(accounts) <= 1:
            return accounts
        digits = ''.join(c for c in (number or '') if c.isdigit())[-9:]
        if not digits:
            return self.browse()
        return accounts.filtered(lambda a: ''.join(
            c for c in (a.caller_id or '') if c.isdigit())[-9:] == digits)[:1]

    def action_ivr_sessions(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': 'Calls the menu answered',
                'res_model': 'comm.voip.ivr.session', 'view_mode': 'list,form',
                'domain': [('account_id', '=', self.id)]}

    def action_ivr_callbacks(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': 'Call backs to make',
                'res_model': 'comm.voip.callback', 'view_mode': 'list',
                'domain': [('account_id', '=', self.id)],
                'context': {'search_default_open': 1}}
