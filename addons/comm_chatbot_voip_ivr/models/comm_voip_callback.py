# -*- coding: utf-8 -*-
from odoo import fields, models

from .comm_voip_prompt import LANGUAGES


class CommVoipCallback(models.Model):
    _name = 'comm.voip.callback'
    _description = 'Call back asked for on the call menu'
    _order = 'state desc, id desc'
    _rec_name = 'number'

    number = fields.Char(required=True, readonly=True, index=True)
    partner_id = fields.Many2one('res.partner', 'Contact', ondelete='set null', readonly=True)
    language = fields.Selection([(code, v[0]) for code, v in LANGUAGES.items()], readonly=True)
    account_id = fields.Many2one('comm.voip.account', 'Line', ondelete='set null', readonly=True)
    session_id = fields.Many2one('comm.voip.ivr.session', 'Call', ondelete='set null', readonly=True)
    asked_at = fields.Datetime('Asked at', default=fields.Datetime.now, readonly=True)
    after_hours = fields.Boolean(readonly=True)
    state = fields.Selection([('open', 'To call'), ('done', 'Called')],
                             default='open', required=True, index=True)
    done_by = fields.Many2one('res.users', 'Called by', readonly=True)
    done_at = fields.Datetime('Called at', readonly=True)
    note = fields.Char()

    def action_done(self):
        self.filtered(lambda c: c.state == 'open').write({
            'state': 'done', 'done_by': self.env.uid, 'done_at': fields.Datetime.now()})
        return True

    def action_reopen(self):
        self.write({'state': 'open', 'done_by': False, 'done_at': False})
        return True
