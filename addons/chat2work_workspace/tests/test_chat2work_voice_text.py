# -*- coding: utf-8 -*-
"""A voice note on a thread can be typed out by an agent, and only by an agent."""
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.chat2work.models.chat2work_voice import API_KEY_PARAM

POST = 'odoo.addons.chat2work.models.chat2work_voice.requests.post'
HEARD = {'transcription_text': 'Ke batla mosebetsi.', 'language_code': 'sot',
         'translated_text': 'I am looking for work.', 'transcription_status': 'COMPLETED'}


def answer(status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = HEARD
    return response


@tagged('post_install', '-at_install', 'chat2work')
class TestChat2workVoiceText(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agent = new_test_user(cls.env, 'c2w_voice_agent', groups='chat2work.group_agent')
        cls.outsider = new_test_user(cls.env, 'c2w_voice_outsider', groups='base.group_user')
        cls.Ws = cls.env['chat2work.workspace'].with_user(cls.agent)
        cls.env['ir.config_parameter'].sudo().set_param(API_KEY_PARAM, 'test-key')
        cls.env['ir.config_parameter'].set_param('chat2work.wa_phone_number_id', 'test-number')
        cls.thandi = cls.env['chat2work.candidate'].create(
            {'name': 'Thandiwe Mokoena', 'phone': '+27825550142', 'whatsapp_opt_in': True})
        cls.count = 0

    def _voice_note(self, wa_id, message_type='audio'):
        type(self).count += 1
        message = self.env['whatsapp.message'].sudo().create({
            'message_id': 'wamid.wsvoice%s' % self.count, 'is_incoming': True, 'message_type': message_type,
            'wa_id': wa_id, 'message_body': 'Audio message', 'contact_name': 'Sipho',
            'phone_number_id': 'test-number', 'message_timestamp': fields.Datetime.now()})
        message.media_attachment_id = self.env['ir.attachment'].sudo().create({
            'name': 'voice.ogg', 'raw': b'OggS-voice', 'mimetype': 'audio/ogg',
            'res_model': 'whatsapp.message', 'res_id': message.id})
        return message

    def test_a_candidates_voice_note(self):
        message = self._voice_note('27825550142')
        Session = self.env['chat2work.wa.session']
        Session.wa_note_voice(message)
        Session.wa_note_voice(message)  # the same note is on the timeline once
        self.assertTrue(self.Ws.ws_bootstrap()['voice_text'])
        timeline = self.Ws.ws_candidate(self.thandi.id)['timeline']
        entries = [entry for entry in timeline if entry['voice']]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['body'], 'Voice note')
        audio = '/chat2work/voice/%s' % message.id
        self.assertEqual(entries[0]['voice'], {
            'message': message.id, 'state': 'none', 'text': '', 'english': '', 'language': '',
            'language_code': '', 'error': '', 'audio': audio})
        with patch(POST, return_value=answer()) as post:
            card = self.Ws.ws_voice_text(message.id)
            self.Ws.ws_voice_text(message.id)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs['params']['lang_code'], 'zul')
        self.assertEqual(card, {'message': message.id, 'state': 'done', 'text': 'Ke batla mosebetsi.',
                                'english': 'I am looking for work.', 'language': 'isiZulu',
                                'language_code': 'zul', 'error': '', 'audio': audio})
        # The agent sees it was the wrong language and has it typed out again.
        with patch(POST, return_value=answer()) as post:
            card = self.Ws.ws_voice_text(message.id, 'sot')
        self.assertEqual(post.call_args.kwargs['params']['lang_code'], 'sot')
        self.assertEqual((card['language'], card['language_code']), ('Sesotho', 'sot'))
        entry = [e for e in self.Ws.ws_candidate(self.thandi.id)['timeline'] if e['voice']][0]
        self.assertEqual(entry['voice'], card)

    def test_someone_who_is_not_a_candidate(self):
        message = self._voice_note('27719990001')
        thread = self.Ws.ws_unknown_thread('27719990001')
        self.assertEqual(thread['timeline'][-1]['voice']['message'], message.id)
        with patch(POST, return_value=answer(status=429)):
            card = self.Ws.ws_voice_text(message.id)
        self.assertEqual(card['state'], 'failed')
        self.assertIn('used up', card['error'])
        self.assertEqual(self.Ws.ws_unknown_thread('27719990001')['timeline'][-1]['voice']['state'], 'failed')

    def test_only_voice_notes_and_only_agents(self):
        text = self._voice_note('27719990002', message_type='text')
        self.assertFalse(self.Ws.ws_unknown_thread('27719990002')['timeline'][-1]['voice'])
        with patch(POST) as post:
            self.assertFalse(self.Ws.ws_voice_text(text.id))
            with self.assertRaises(AccessError):
                self.env['chat2work.workspace'].with_user(self.outsider).ws_voice_text(text.id)
        post.assert_not_called()

    def test_switched_off_without_a_key(self):
        self.env['ir.config_parameter'].sudo().set_param(API_KEY_PARAM, '')
        self.assertFalse(self.Ws.ws_bootstrap()['voice_text'])

    def test_the_languages_offered_and_audio_not_stored(self):
        boot = self.Ws.ws_bootstrap()['voice_languages']
        self.assertEqual(boot['first'], 'zul')
        self.assertEqual([c['name'] for c in boot['choices']], ['isiZulu', 'Sesotho', 'Afrikaans', 'English'])
        message = self._voice_note('27719990003')
        message.media_attachment_id = False
        self.assertFalse(self.Ws.ws_unknown_thread('27719990003')['timeline'][-1]['voice']['audio'])


@tagged('post_install', '-at_install', 'chat2work')
class TestChat2workVoicePlay(HttpCase):
    """An agent can play a voice note, received or sent. Nobody else can, and nothing else is served."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        new_test_user(cls.env, 'c2w_play_agent', password='c2w_play_agent', groups='chat2work.group_agent')
        new_test_user(cls.env, 'c2w_play_outsider', password='c2w_play_outsider', groups='base.group_user')

    def _message(self, key, message_type='audio', incoming=True):
        message = self.env['whatsapp.message'].sudo().create({
            'message_id': 'wamid.play%s' % key, 'is_incoming': incoming, 'message_type': message_type,
            'wa_id': '27719990009', 'message_body': 'Audio message',
            'message_timestamp': fields.Datetime.now()})
        message.media_attachment_id = self.env['ir.attachment'].sudo().create({
            'name': 'voice.ogg', 'raw': b'OggS-voice-audio', 'mimetype': 'audio/ogg',
            'res_model': 'whatsapp.message', 'res_id': message.id})
        return message

    def test_play(self):
        voice = self._message('1')
        document = self._message('2', message_type='document')
        sent = self._message('3', incoming=False)
        url = '/chat2work/voice/%s'
        self.assertNotEqual(self.url_open(url % voice.id, allow_redirects=False).status_code, 200)  # not logged in
        self.authenticate('c2w_play_outsider', 'c2w_play_outsider')
        self.assertEqual(self.url_open(url % voice.id).status_code, 403)
        self.authenticate('c2w_play_agent', 'c2w_play_agent')
        response = self.url_open(url % voice.id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b'OggS-voice-audio')
        self.assertTrue(response.headers['Content-Type'].startswith('audio/ogg'))
        self.assertNotIn('attachment', response.headers.get('Content-Disposition', ''))
        # A voice note Chat2Work sent can be played back too.
        self.assertEqual(self.url_open(url % sent.id).content, b'OggS-voice-audio')
        for other in (document.id, 0):
            self.assertEqual(self.url_open(url % other).status_code, 404)
