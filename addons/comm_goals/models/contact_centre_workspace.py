# -*- coding: utf-8 -*-
from odoo import api, models


class ContactCentreWorkspace(models.AbstractModel):
    _inherit = 'contact.centre.workspace'

    @api.model
    def ws_campaign(self, campaign_id):
        """A campaign in the workspace also carries the goals it works towards."""
        row = super().ws_campaign(campaign_id)
        campaign = self.env['contact.centre.campaign'].browse(row['id'])
        row['goals'] = [goal._goal_data(campaign) for goal in campaign.goal_ids.sorted('date_end')]
        return row
