# -*- coding: utf-8 -*-
"""The Emails section: a mailbox shown in the Contact Centre workspace lists its
mail there. No mail leaves the tests."""
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

MAIL = """From: {sender}
To: info@ccwtest.example
Subject: {subject}
Message-Id: {message_id}
{extra}MIME-Version: 1.0
Content-Type: text/plain; charset="utf-8"

{body}
"""


@tagged('post_install', '-at_install')
class TestContactCentreWorkspaceEmails(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'ccw_mail_agent',
                                  groups='base.group_user,contact_centre.group_contact_centre_agent')
        cls.outsider = new_test_user(cls.env, 'ccw_mail_outsider', groups='base.group_user')
        cls.Ws = cls.env['contact.centre.workspace'].with_user(cls.agent)
        cls.server = cls.env['fetchmail.server'].create({
            'name': 'Zze info', 'server_type': 'imap', 'server': 'mail.ccwtest.example',
            'user': 'info@ccwtest.example', 'comm_inbox': 'contact_centre'})
        cls.other = cls.env['fetchmail.server'].create({
            'name': 'Zze elsewhere', 'server_type': 'imap', 'server': 'mail.ccwtest.example',
            'user': 'other@ccwtest.example'})

    def _receive(self, body, subject='A question', sender='Zodwa Zze <zodwa@zze.example>',
                 message_id='<zze-cc-1@zze.example>', extra='', server=None):
        server = server or self.server
        raw = MAIL.format(sender=sender, subject=subject, message_id=message_id, extra=extra, body=body)
        model = server.object_id.model or 'comm.bot.email.thread'
        # Fetched by a person (Fetch Now), not the scheduled job: the harder case.
        return self.env['mail.thread'].with_user(self.agent).sudo().with_context(comm_fetchmail_server_id=server.id).message_process(model, raw)

    def _ids(self, **kwargs):
        return [row['id'] for row in self.Ws.ws_emails(**kwargs)['rows']]

    def test_agents_only(self):
        thread_id = self._receive('Hello')
        Outsider = self.env['contact.centre.workspace'].with_user(self.outsider)
        for call in (Outsider.ws_emails, lambda: Outsider.ws_email(thread_id),
                     lambda: Outsider.ws_email_send(thread_id, 'Hi'), lambda: Outsider.ws_email_done(thread_id)):
            with self.assertRaises(AccessError):
                call()

    def test_listed_read_and_dealt_with(self):
        self.assertEqual(self.server.object_id.model, 'comm.bot.email.thread')
        before = self.Ws.ws_counts()['emails']
        thread_id = self._receive('What are your prices?')
        self.assertEqual(self.Ws.ws_counts()['emails'], before + 1)
        row = next(r for r in self.Ws.ws_emails()['rows'] if r['id'] == thread_id)
        self.assertEqual((row['name'], row['address'], row['subject'], row['needs_reply']),
                         ('Zodwa Zze', 'zodwa@zze.example', 'A question', True))
        self.assertEqual(self._ids(search='zodwa'), [thread_id])
        self.assertFalse(self._ids(search='nobody-zze'))

        mail = self.Ws.ws_email(thread_id)
        self.assertEqual((mail['reply_from'], mail['received']), ('info@ccwtest.example', 1))
        self.assertEqual([(m['out'], m['body']) for m in mail['messages']], [(False, 'What are your prices?')])

        self.assertFalse(self.Ws.ws_email_done(thread_id)['needs_reply'])
        self.assertEqual(self.Ws.ws_counts()['emails'], before)
        # Dealt with: off "Waiting", still under "All".
        self.assertNotIn(thread_id, self._ids())
        self.assertIn(thread_id, self._ids(pill='all'))

    def test_answer_and_reply(self):
        thread_id = self._receive('What are your prices?')
        mail = self.Ws.ws_email_send(thread_id, 'Hello Zodwa,\nhere they are.')
        self.assertFalse(mail['needs_reply'])
        self.assertEqual([(m['out'], m['body']) for m in mail['messages']][-1], (True, 'Hello Zodwa,\nhere they are.'))
        sent = self.env['mail.message'].search(
            [('model', '=', 'comm.bot.email.thread'), ('res_id', '=', thread_id), ('message_type', '=', 'comment')])
        self.assertIn('info@ccwtest.example', sent.email_from)
        self.assertIn('info@ccwtest.example', sent.reply_to)

        again = self._receive('Thanks', subject='Re: A question', message_id='<zze-cc-2@zze.example>',
                              extra='In-Reply-To: %s\n' % sent.message_id)
        self.assertEqual(again, thread_id)
        self.assertTrue(self.Ws.ws_email(thread_id)['needs_reply'])

    def test_other_mailboxes_stay_out(self):
        thread_id = self._receive('Elsewhere', message_id='<zze-cc-3@zze.example>', server=self.other)
        self.assertNotIn(thread_id, self._ids(pill='all'))
        with self.assertRaises(UserError):
            self.Ws.ws_email(thread_id)
