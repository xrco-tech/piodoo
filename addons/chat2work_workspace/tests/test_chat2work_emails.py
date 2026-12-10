# -*- coding: utf-8 -*-
"""Emails in the workspace: a mailbox shown in Chat2Work lists its mail under
Conversations > Emails. No mail leaves the tests."""
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged

MAIL = """From: {sender}
To: hello@c2wtest.example
Subject: {subject}
Message-Id: {message_id}
{extra}MIME-Version: 1.0
Content-Type: text/plain; charset="utf-8"

{body}
"""


@tagged('post_install', '-at_install', 'chat2work')
class TestChat2workWorkspaceEmails(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'c2w_mail_agent', groups='chat2work.group_agent')
        cls.outsider = new_test_user(cls.env, 'c2w_mail_outsider', groups='base.group_user')
        cls.Ws = cls.env['chat2work.workspace'].with_user(cls.agent)
        cls.server = cls.env['fetchmail.server'].create({
            'name': 'Zze hello', 'server_type': 'imap', 'server': 'mail.c2wtest.example',
            'user': 'hello@c2wtest.example', 'comm_inbox': 'chat2work'})
        cls.other = cls.env['fetchmail.server'].create({
            'name': 'Zze elsewhere', 'server_type': 'imap', 'server': 'mail.c2wtest.example',
            'user': 'other@c2wtest.example'})

    def _receive(self, body, subject='Looking for work', sender='Zanele Zze <zanele@zze.example>',
                 message_id='<zze-1@zze.example>', extra='', server=None):
        server = server or self.server
        raw = MAIL.format(sender=sender, subject=subject, message_id=message_id, extra=extra, body=body)
        model = server.object_id.model or 'comm.bot.email.thread'
        # Fetched by a person (Fetch Now), not the scheduled job: the harder case.
        return self.env['mail.thread'].with_user(self.agent).sudo().with_context(comm_fetchmail_server_id=server.id).message_process(model, raw)

    def test_mailbox_setting_keeps_mail_as_conversations(self):
        self.assertEqual(self.server.object_id.model, 'comm.bot.email.thread')
        self.assertFalse(self.other.object_id)

    def test_agents_only(self):
        thread_id = self._receive('Hello')
        Outsider = self.env['chat2work.workspace'].with_user(self.outsider)
        for call in (Outsider.ws_emails, lambda: Outsider.ws_email_thread(thread_id),
                     lambda: Outsider.ws_email_send(thread_id, 'Hi'), lambda: Outsider.ws_email_done(thread_id)):
            with self.assertRaises(AccessError):
                call()

    def test_an_email_is_listed_read_and_dealt_with(self):
        before = self.Ws.ws_counts()['emails']
        contacts = self.env['res.partner'].search_count([])
        thread_id = self._receive('Hello, do you have jobs in Soweto?')
        # Mail from a stranger makes no contact.
        self.assertEqual(self.env['res.partner'].search_count([]), contacts)

        row = next(r for r in self.Ws.ws_emails() if r['id'] == thread_id)
        self.assertEqual((row['name'], row['phone'], row['preview'], row['needs_reply'], row['channel']),
                         ('Zanele Zze', 'zanele@zze.example', 'Looking for work', True, 'email'))
        self.assertEqual([r['id'] for r in self.Ws.ws_emails('zanele')], [thread_id])
        self.assertEqual([r['id'] for r in self.Ws.ws_emails('looking for')], [thread_id])
        self.assertFalse(self.Ws.ws_emails('nobody-zze'))
        self.assertEqual(self.Ws.ws_counts()['emails'], before + 1)

        thread = self.Ws.ws_email_thread(thread_id)
        self.assertEqual((thread['subject'], thread['reply_from'], thread['received']),
                         ('Looking for work', 'hello@c2wtest.example', 1))
        self.assertEqual([(m['dir'], m['body']) for m in thread['timeline']],
                         [('inbound', 'Hello, do you have jobs in Soweto?')])

        alerts = self.Ws.ws_alerts()
        item = next(i for i in alerts['items'] if i.get('email_id') == thread_id)
        self.assertEqual((item['kind'], item['name']), ('email', 'Zanele Zze'))
        self.assertGreaterEqual(alerts['counts']['email'], 1)

        self.Ws.ws_email_done(thread_id)
        self.assertFalse(self.Ws.ws_email_thread(thread_id)['needs_reply'])
        self.assertEqual(self.Ws.ws_counts()['emails'], before)
        self.assertFalse([i for i in self.Ws.ws_alerts()['items'] if i.get('email_id') == thread_id])

    def test_an_answer_goes_from_the_mailbox_and_the_reply_comes_back(self):
        thread_id = self._receive('Hello, do you have jobs in Soweto?')
        thread = self.Ws.ws_email_send(thread_id, '  Hello Zanele,\nyes we do.  ')
        self.assertFalse(thread['needs_reply'])
        self.assertEqual([m['dir'] for m in thread['timeline']], ['inbound', 'outbound'])
        self.assertEqual(thread['timeline'][-1]['body'], 'Hello Zanele,\nyes we do.')

        record = self.env['comm.bot.email.thread'].browse(thread_id)
        sent = self.env['mail.message'].search(
            [('model', '=', record._name), ('res_id', '=', thread_id), ('message_type', '=', 'comment')])
        self.assertIn('hello@c2wtest.example', sent.email_from)
        self.assertIn('Chat2Work', sent.email_from)
        self.assertIn('hello@c2wtest.example', sent.reply_to)
        # Answering is what makes the sender a contact.
        self.assertEqual(record.partner_id.email_normalized, 'zanele@zze.example')
        self.assertEqual(sent.partner_ids, record.partner_id)

        # Their reply lands in the same thread and puts it back on the waiting list.
        again = self._receive('Thank you!\n\nOn Mon, Chat2Work wrote:\n> yes we do.', subject='Re: Looking for work',
                              message_id='<zze-2@zze.example>', extra='In-Reply-To: %s\n' % sent.message_id)
        self.assertEqual(again, thread_id)
        thread = self.Ws.ws_email_thread(thread_id)
        self.assertTrue(thread['needs_reply'])
        self.assertEqual((thread['timeline'][-1]['dir'], thread['timeline'][-1]['body']), ('inbound', 'Thank you!'))

    def test_other_mailboxes_and_flows_stay_out(self):
        thread_id = self._receive('Not for Chat2Work', message_id='<zze-3@zze.example>', server=self.other)
        self.assertNotIn(thread_id, [r['id'] for r in self.Ws.ws_emails()])
        self.assertFalse(self.Ws.ws_email_thread(thread_id))

    def test_a_candidate_who_emails_is_named(self):
        candidate = self.env['chat2work.candidate'].create({'name': 'Zanele Zze', 'phone': '+27820000142'})
        partner = candidate._c2w_ucx_partner()
        partner.email = 'zanele@zze.example'
        thread_id = self._receive('It is me', message_id='<zze-4@zze.example>')
        self.assertEqual(self.Ws.ws_email_thread(thread_id)['candidate'],
                         {'id': candidate.id, 'name': candidate.display_name})
