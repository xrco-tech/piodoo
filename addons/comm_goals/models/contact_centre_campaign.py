# -*- coding: utf-8 -*-
from odoo import _, fields, models


class ContactCentreCampaign(models.Model):
    _inherit = 'contact.centre.campaign'

    goal_ids = fields.Many2many('comm.goal', 'comm_goal_campaign_rel', 'campaign_id', 'goal_id', string='Goals',
                                help="What this campaign is meant to achieve. A goal can be shared with other campaigns.")
    goal_count = fields.Integer('Goals', compute='_compute_goal_count')

    def _compute_goal_count(self):
        for campaign in self:
            campaign.goal_count = len(campaign.goal_ids)

    def action_view_goals(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _("Goals"),
            'res_model': 'comm.goal',
            'view_mode': 'list,form',
            'domain': [('campaign_ids', 'in', self.ids)],
            'context': {'default_campaign_ids': [(6, 0, self.ids)]},
        }
