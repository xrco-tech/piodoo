# -*- coding: utf-8 -*-
"""A typed reply goes out as a WhatsApp voice note: heard first, never without a key."""
import base64
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.chat2work.models.chat2work_speak import KEY_PARAM, REGION_PARAM

POST = 'odoo.addons.chat2work.models.chat2work_speak.requests.post'
SEND = 'odoo.addons.comm_whatsapp.models.whatsapp_message.WhatsAppMessage.send_whatsapp_payload'
AUDIO = b'OggS-spoken-reply'


def azure(status=200, content=AUDIO):
    response = MagicMock()
    response.status_code = status
    response.content = content
    return response


def media(status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = {'id': 'media-123'}
    return response


@tagged('post_install', '-at_install', 'chat2work')
class TestChat2workVoiceReply(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'c2w_speak_agent', groups='chat2work.group_agent')
        cls.outsider = new_test_user(cls.env, 'c2w_speak_outsider', groups='base.group_user')
        cls.Ws = cls.env['chat2work.workspace'].with_user(cls.agent)
        ICP = cls.env['ir.config_parameter'].sudo()
        ICP.set_param(KEY_PARAM, 'test-speech-key')
        cls.env['comm.whatsapp.account'].sudo().search([]).write({'active': False})
        cls.account = cls.env['comm.whatsapp.account'].sudo().create({
            'name': 'Test number', 'phone_number_id': 'test-number', 'phone_number': '27820000000',
            'access_token': 'test-token'})
        cls.thandi = cls.env['chat2work.candidate'].create(
            {'name': 'Thandiwe Mokoena', 'phone': '+27825550142', 'whatsapp_opt_in': True})
        cls.sent = []

    def setUp(self):
        super().setUp()
        self.sent.clear()
        self._incoming()

    def _incoming(self, hours=1):
        self.env['whatsapp.message'].sudo().search([('wa_id', '=', '27825550142')]).unlink()
        self.env['whatsapp.message'].sudo().create({
            'message_id': 'wamid.speak-in', 'is_incoming': True, 'message_type': 'text', 'wa_id': '27825550142',
            'message_body': 'Sawubona', 'message_timestamp': fields.Datetime.subtract(fields.Datetime.now(), hours=hours)})

    def _fake_send(self, model, phone, content, account=None, log_body='', log_type='interactive'):
        self.sent.append(content)
        message = self.env['whatsapp.message'].sudo().create({
            'message_id': 'wamid.speak-out%s' % len(self.sent), 'is_incoming': False, 'message_type': log_type,
            'wa_id': '27825550142', 'message_body': log_body, 'message_timestamp': fields.Datetime.now()})
        return {'success': True, 'message_id': message.message_id}

    def test_offered_only_with_a_key(self):
        self.assertEqual([lang['code'] for lang in self.Ws.ws_bootstrap()['voice_reply']], ['zul', 'afr', 'eng'])
        self.env['ir.config_parameter'].sudo().set_param(KEY_PARAM, '')
        self.assertFalse(self.Ws.ws_bootstrap()['voice_reply'])
        with patch(POST) as post, self.assertRaises(UserError):
            self.Ws.ws_voice_reply_listen('Sawubona', 'zul')
        post.assert_not_called()

    def test_listen_first(self):
        with patch(POST, return_value=azure()) as post:
            heard = self.Ws.ws_voice_reply_listen('  Sawubona Thandi,\n sicela <uze> & usithumele i-CV. ', 'zul')
        self.assertEqual(heard, 'data:audio/ogg;base64,%s' % base64.b64encode(AUDIO).decode())
        call = post.call_args
        self.assertEqual(call.args[0], 'https://southafricanorth.tts.speech.microsoft.com/cognitiveservices/v1')
        self.assertEqual(call.kwargs['headers']['Ocp-Apim-Subscription-Key'], 'test-speech-key')
        self.assertEqual(call.kwargs['headers']['X-Microsoft-OutputFormat'], 'ogg-24khz-16bit-mono-opus')
        body = call.kwargs['data'].decode()
        self.assertIn('name="zu-ZA-ThandoNeural"', body)
        self.assertIn('>Sawubona Thandi, sicela &lt;uze&gt; &amp; usithumele i-CV.</voice>', body)
        self.assertFalse(self.env['whatsapp.message'].sudo().search([('is_incoming', '=', False)]))

    def test_region_and_what_cannot_be_read(self):
        self.env['ir.config_parameter'].sudo().set_param(REGION_PARAM, 'WestEurope')
        with patch(POST, return_value=azure()) as post:
            self.Ws.ws_voice_reply_listen('Goeie more', 'afr')
        self.assertTrue(post.call_args.args[0].startswith('https://westeurope.tts.'))
        self.env['ir.config_parameter'].sudo().set_param(REGION_PARAM, 'evil.example/x?')
        with patch(POST, return_value=azure()) as post:
            self.Ws.ws_voice_reply_listen('Good morning', 'eng')
        self.assertTrue(post.call_args.args[0].startswith('https://southafricanorth.tts.'))
        with patch(POST) as post:
            for text, language in (('', 'zul'), ('x' * 901, 'zul'), ('Dumela', 'sot')):
                with self.assertRaises(UserError):
                    self.Ws.ws_voice_reply_listen(text, language)
        post.assert_not_called()
        for status, words in ((401, 'did not accept'), (429, 'limit'), (503, 'not answering')):
            with patch(POST, return_value=azure(status=status)), self.assertRaises(UserError) as caught:
                self.Ws.ws_voice_reply_listen('Sawubona', 'zul')
            self.assertIn(words, str(caught.exception))
        with patch(POST, return_value=azure(content=b'<html>')), self.assertRaises(UserError):
            self.Ws.ws_voice_reply_listen('Sawubona', 'zul')

    def test_sent_as_a_voice_note(self):
        with patch(POST, side_effect=[azure(), media()]) as post, patch(SEND, autospec=True, side_effect=self._fake_send):
            detail = self.Ws.ws_voice_reply_send(self.thandi.id, 'Sawubona Thandi', 'zul')
        upload = post.call_args_list[1]
        self.assertEqual(upload.args[0], 'https://graph.facebook.com/v18.0/test-number/media')
        self.assertEqual(upload.kwargs['headers'], {'Authorization': 'Bearer test-token'})
        self.assertEqual(upload.kwargs['files']['file'], ('voice-note.ogg', AUDIO, 'audio/ogg'))
        self.assertEqual(self.sent, [{'type': 'audio', 'audio': {'id': 'media-123', 'voice': True}}])
        entry = detail['timeline'][-1]
        self.assertEqual((entry['dir'], entry['body']), ('outbound', 'Voice note (isiZulu): Sawubona Thandi'))
        self.assertEqual(entry['voice']['state'], 'sent')
        message = self.env['whatsapp.message'].sudo().search([('message_id', '=', 'wamid.speak-out1')])
        self.assertEqual(message.media_attachment_id.raw, AUDIO)
        self.assertEqual(entry['voice']['audio'], '/chat2work/voice/%s' % message.id)
        # What was sent can be played, but is not typed out.
        self.assertFalse(self.Ws.ws_voice_text(message.id))

    def test_an_older_whatsapp_version(self):
        def refuse_voice(model, phone, content, **kwargs):
            if content['audio'].get('voice'):
                return {'success': False, 'error': 'Unexpected key "voice"'}
            return self._fake_send(model, phone, content, **kwargs)
        with patch(POST, side_effect=[azure(), media()]), patch(SEND, autospec=True, side_effect=refuse_voice):
            self.Ws.ws_voice_reply_send(self.thandi.id, 'Sawubona', 'zul')
        self.assertEqual(self.sent, [{'type': 'audio', 'audio': {'id': 'media-123'}}])

    def test_not_sent(self):
        Outsider = self.env['chat2work.workspace'].with_user(self.outsider)
        with patch(POST) as post, patch(SEND, autospec=True, side_effect=self._fake_send):
            with self.assertRaises(AccessError):
                Outsider.ws_voice_reply_send(self.thandi.id, 'Sawubona', 'zul')
            with self.assertRaises(AccessError):
                Outsider.ws_voice_reply_listen('Sawubona', 'zul')
            self._incoming(hours=25)  # WhatsApp's 24 hours are over
            with self.assertRaises(UserError):
                self.Ws.ws_voice_reply_send(self.thandi.id, 'Sawubona', 'zul')
            self._incoming()
            self.thandi.whatsapp_opt_in = False
            with self.assertRaises(UserError):
                self.Ws.ws_voice_reply_send(self.thandi.id, 'Sawubona', 'zul')
        post.assert_not_called()
        self.thandi.whatsapp_opt_in = True
        with patch(POST, side_effect=[azure(), media(status=400)]), \
                patch(SEND, autospec=True, side_effect=self._fake_send), self.assertRaises(UserError) as caught:
            self.Ws.ws_voice_reply_send(self.thandi.id, 'Sawubona', 'zul')
        self.assertIn('did not take the audio', str(caught.exception))
        self.assertFalse(self.sent)
