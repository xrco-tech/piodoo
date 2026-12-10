# -*- coding: utf-8 -*-
"""Emails in the workspace.

A mailbox (an incoming mail server) set to "Show new emails in: Chat2Work
workspace" has its new mail listed under Conversations > Emails. Agents read a
thread there, answer it from the same mailbox, or mark it as dealt with.
"""

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.osv import expression

from .chat2work_live import _notify
from .chat2work_workspace import _dt

INBOX = 'chat2work'
FROM_NAME = 'Chat2Work'


class FetchmailServerChat2work(models.Model):
    _inherit = 'fetchmail.server'

    comm_inbox = fields.Selection(selection_add=[(INBOX, 'Chat2Work workspace')], ondelete={INBOX: 'set null'})


class CommBotEmailThreadChat2work(models.Model):
    _inherit = 'comm.bot.email.thread'

    def _on_mail(self, msg_dict, first):
        res = super()._on_mail(msg_dict, first)
        if self.sudo().inbox == INBOX:
            _notify(self.env, 'email')
        return res


class Chat2workWorkspaceEmails(models.AbstractModel):
    _inherit = 'chat2work.workspace'

    def _email_threads(self, extra=None):
        return self.env['comm.bot.email.thread'].sudo().search(
            expression.AND([[('inbox', '=', INBOX), ('bot_id', '=', False)], extra or []]),
            order='last_in_at desc, id desc')

    def _email_thread(self, thread_id):
        return self._email_threads([('id', '=', int(thread_id or 0))])

    def _email_row(self, thread):
        name, address = thread._sender()
        return {
            'id': thread.id,
            'name': name,
            'phone': address,
            'channel': 'email',
            'mail': True,
            'needs_reply': thread.needs_reply,
            'preview': (thread.name or '')[:140],
            # The line under the name is the subject, whoever wrote last.
            'preview_out': False,
            'at': _dt(max(filter(None, [thread.last_in_at, thread.last_out_at]), default=thread.create_date)),
        }

    @api.model
    def ws_emails(self, search='', offset=0, limit=None):
        self._check_agent()
        offset, limit = self._page(offset, limit)
        term = (search or '').strip()
        extra = ['|', ('email_from', 'ilike', term), ('name', 'ilike', term)] if term else []
        return [self._email_row(thread) for thread in self._email_threads(extra)[offset:offset + limit]]

    @api.model
    def ws_email_thread(self, thread_id):
        self._check_agent()
        thread = self._email_thread(thread_id)
        if not thread:
            return False
        timeline = thread._inbox_timeline()
        candidate = self.env['chat2work.candidate'].search(
            [('partner_id', '=', thread.partner_id.id)], limit=1) if thread.partner_id else False
        row = self._email_row(thread)
        row.update({
            'subject': thread.name or '',
            'reply_from': thread._reply_address() or '',
            # Email has no 24-hour rule: an answer can always go.
            'window_open': True,
            'first_at': _dt(thread.create_date),
            'received': sum(1 for entry in timeline if entry['dir'] == 'inbound'),
            'candidate': {'id': candidate.id, 'name': candidate.display_name} if candidate else False,
            'timeline': [{
                'id': entry['id'], 'dir': entry['dir'], 'channel': 'email', 'channel_name': _("Email"),
                'body': entry['body'] or _("[no text]"), 'at': _dt(entry['at']),
                'status': '', 'fail_reason': '', 'voice': False,
            } for entry in timeline],
        })
        return row

    @api.model
    def ws_email_send(self, thread_id, text):
        """Answer an email from the mailbox it came in through."""
        self._check_agent()
        thread = self._email_thread(thread_id)
        if not thread:
            raise UserError(_("This email is no longer here."))
        if (text or '').strip():
            thread._agent_reply(text, FROM_NAME)
            _notify(self.env, 'email')
        return self.ws_email_thread(thread.id)

    @api.model
    def ws_email_done(self, thread_id):
        """Take an email off the waiting list until they write again."""
        self._check_agent()
        self._email_thread(thread_id)._mark_handled()
        _notify(self.env, 'email')
        return True

    # ── Counted and alerted with everyone else who is waiting ────────────────

    @api.model
    def ws_counts(self):
        counts = super().ws_counts()
        counts['emails'] = len(self._email_threads([('needs_reply', '=', True)]))
        return counts

    def _waiting_items(self):
        items = super()._waiting_items()
        for thread in self._email_threads([('needs_reply', '=', True)]):
            items.append({
                'key': 'email:%s:%s' % (thread.id, fields.Datetime.to_string(thread.last_in_at)), 'kind': 'email',
                'name': thread._sender()[0],
                'text': _("Sent an email"),
                'candidate_id': False, 'wa_id': False, 'email_id': thread.id, 'since': thread.last_in_at,
            })
        items.sort(key=lambda item: item['since'], reverse=True)
        return items

    @api.model
    def ws_alerts(self):
        alerts = super().ws_alerts()
        alerts['counts']['email'] = len(self._email_threads([('needs_reply', '=', True)]))
        alerts['count'] = sum(alerts['counts'].values())
        return alerts

    @api.model
    def _waiting_email_name(self, item):
        if item['kind'] == 'email':
            # An address is a personal detail too: the notice only says an email is waiting.
            return _("Someone who emailed")
        return super()._waiting_email_name(item)
