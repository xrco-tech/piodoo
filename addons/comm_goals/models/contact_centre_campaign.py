# -*- coding: utf-8 -*-
from odoo import _, fields, models


class ContactCentreCampaign(models.Model):
    _inherit = 'contact.centre.campaign'

    goal_ids = fields.Many2many('comm.goal', 'comm_goal_campaign_rel', 'campaign_id', 'goal_id', string='Goals',
                                help="What this campaign is meant to achieve. A goal can be shared with other campaigns.")
    goal_count = fields.Integer('Goals', compute='_compute_goal_count')
    audience_ask = fields.Text('Audience described as', readonly=True, copy=False,
                               help="The words people were last added from, with \"Describe the audience\".")
    audience_definition = fields.Json(readonly=True, copy=False)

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

    def action_describe_audience(self):
        """Open the box where the audience is described in the manager's own words."""
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'res_model': 'comm.goal.audience', 'view_mode': 'form',
                'target': 'new', 'name': _("Describe the audience"), 'context': {'default_campaign_id': self.id}}
