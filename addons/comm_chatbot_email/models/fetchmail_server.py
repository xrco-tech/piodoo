# -*- coding: utf-8 -*-
from odoo import api, fields, models

THREAD = 'comm.bot.email.thread'
# Which mailbox a mail is being fetched from, for the record made from it.
SERVER_KEY = 'comm_fetchmail_server_id'


class FetchmailServer(models.Model):
    _inherit = 'fetchmail.server'

    # Each inbox (a workspace) adds itself to the choices.
    comm_inbox = fields.Selection(
        [], string='Show new emails in',
        help="Where people read and answer this mailbox's new emails. An email that "
             "answers an Odoo record, or is sent to an address of its own, still goes there.")

    def _comm_inbox_values(self, vals):
        """A mailbox shown in an inbox keeps its new mail as email conversations."""
        if vals.get('comm_inbox'):
            vals = dict(vals, object_id=self.env['ir.model'].sudo()._get_id(THREAD))
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._comm_inbox_values(vals) for vals in vals_list])

    def write(self, vals):
        return super().write(self._comm_inbox_values(vals))

    def fetch_mail(self, raise_exception=True):
        """Say which mailbox each mail comes from in a way that reaches the
        record made from it. Odoo's own note of it (a default_ key) is dropped
        when a person, rather than the scheduled job, runs the fetch. Fetching
        is the system's work whoever starts it, so a reply to an email that
        person may not open themself is still filed."""
        for server in self:
            super(FetchmailServer, server.sudo().with_context(**{SERVER_KEY: server.id})).fetch_mail(
                raise_exception=raise_exception)
        return True
