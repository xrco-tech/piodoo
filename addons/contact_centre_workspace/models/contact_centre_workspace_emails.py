# -*- coding: utf-8 -*-
"""The Emails section of the workspace.

A mailbox (an incoming mail server) set to "Show new emails in: Contact Centre
workspace" has its new mail listed here. Agents read a thread, answer it from
the same mailbox, or mark it as dealt with.
"""
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.osv import expression

from .contact_centre_workspace import COLOURS

_logger = logging.getLogger(__name__)

INBOX = 'contact_centre'
BUS_TYPE = 'contact_centre_email'
THREAD = 'comm.bot.email.thread'


def _notify(env):
    """Tell open workspaces an email changed. The notice carries no details."""
    try:
        agents = env.ref('contact_centre.group_contact_centre_agent').sudo().users
        env['bus.bus']._sendmany([(user.partner_id, BUS_TYPE, {}) for user in agents])
    except Exception:  # the screen also reloads when opened; never block the mail
        _logger.debug("contact_centre_workspace: email notice skipped", exc_info=True)


class FetchmailServer(models.Model):
    _inherit = 'fetchmail.server'

    comm_inbox = fields.Selection(selection_add=[(INBOX, 'Contact Centre workspace')], ondelete={INBOX: 'set null'})


class CommBotEmailThread(models.Model):
    _inherit = 'comm.bot.email.thread'

    def _on_mail(self, msg_dict, first):
        res = super()._on_mail(msg_dict, first)
        if self.sudo().inbox == INBOX:
            _notify(self.env)
        return res


class ContactCentreWorkspace(models.AbstractModel):
    _inherit = 'contact.centre.workspace'

    def _email_domain(self, extra=None):
        return expression.AND([[('inbox', '=', INBOX), ('bot_id', '=', False)], extra or []])

    def _email_thread(self, thread_id):
        thread = self.env[THREAD].sudo().search(self._email_domain([('id', '=', int(thread_id or 0))]), limit=1)
        if not thread:
            raise UserError(_("This email is no longer here."))
        return thread

    def _email_row(self, thread):
        name, address = thread._sender()
        return {
            'id': thread.id,
            'name': name,
            'address': address,
            'subject': thread.name or '',
            'initials': self._initials(name),
            'colour': COLOURS[thread.id % len(COLOURS)],
            'needs_reply': thread.needs_reply,
            'at': fields.Datetime.to_string(
                max(filter(None, [thread.last_in_at, thread.last_out_at]), default=thread.create_date)),
        }

    @api.model
    def ws_emails(self, pill='waiting', search='', offset=0, limit=40):
        self._agent()
        extra = [('needs_reply', '=', True)] if pill == 'waiting' else []
        term = (search or '').strip()
        if term:
            extra += ['|', ('email_from', 'ilike', term), ('name', 'ilike', term)]
        Thread = self.env[THREAD].sudo()
        domain = self._email_domain(extra)
        total = Thread.search_count(domain)
        threads = Thread.search(domain, order='last_in_at desc, id desc', offset=int(offset), limit=int(limit))
        return {
            'rows': [self._email_row(thread) for thread in threads],
            'total': total,
            'more': total > int(offset) + len(threads),
        }

    @api.model
    def ws_email(self, thread_id):
        self._agent()
        thread = self._email_thread(thread_id)
        timeline = thread._inbox_timeline()
        row = self._email_row(thread)
        row.update({
            'reply_from': thread._reply_address() or '',
            'first_at': fields.Datetime.to_string(thread.create_date),
            'received': sum(1 for entry in timeline if entry['dir'] == 'inbound'),
            'messages': [{
                'id': entry['id'], 'out': entry['dir'] == 'outbound',
                'body': entry['body'] or _("[no text]"), 'at': fields.Datetime.to_string(entry['at']),
            } for entry in timeline],
        })
        return row

    @api.model
    def ws_email_send(self, thread_id, text):
        """Answer an email from the mailbox it came in through."""
        self._agent()
        thread = self._email_thread(thread_id)
        if (text or '').strip():
            thread._agent_reply(text)
            _notify(self.env)
        return self.ws_email(thread.id)

    @api.model
    def ws_email_done(self, thread_id):
        """Take an email off the waiting list until they write again."""
        self._agent()
        thread = self._email_thread(thread_id)
        thread._mark_handled()
        _notify(self.env)
        return self.ws_email(thread.id)

    @api.model
    def ws_counts(self):
        counts = super().ws_counts()
        counts['emails'] = self.env[THREAD].sudo().search_count(self._email_domain([('needs_reply', '=', True)]))
        return counts
