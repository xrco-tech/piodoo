# -*- coding: utf-8 -*-
"""A voice note is typed out once, kept, and never sent anywhere without a key."""
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.tests import TransactionCase, tagged

from odoo.addons.chat2work.models.chat2work_voice import API_KEY_PARAM

POST = 'odoo.addons.chat2work.models.chat2work_voice.requests.post'
HEARD = {'transcription_text': 'Ngifuna umsebenzi wokushayela.', 'language_code': 'zul',
         'translated_text': 'I am looking for a driving job.', 'audio_length_seconds': 6.5,
         'transcription_status': 'COMPLETED', 'error_message': None}


def answer(status=200, payload=None):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload if payload is not None else HEARD
    return response


@tagged('post_install', '-at_install', 'chat2work')
class TestChat2workVoice(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Voice = cls.env['chat2work.voice.text']
        cls.env['ir.config_parameter'].sudo().set_param(API_KEY_PARAM, 'test-key')
        cls.count = 0

    def _voice_note(self, audio=b'OggS-voice', wa_id='27820000301', **vals):
        type(self).count += 1
        message = self.env['whatsapp.message'].sudo().create(dict({
            'message_id': 'wamid.voice%s' % self.count, 'is_incoming': True, 'message_type': 'audio',
            'wa_id': wa_id, 'message_body': 'Audio message', 'audio_voice': True,
            'message_timestamp': fields.Datetime.now()}, **vals))
        if audio:
            message.media_attachment_id = self.env['ir.attachment'].sudo().create({
                'name': 'voice.ogg', 'raw': audio, 'mimetype': 'audio/ogg; codecs=opus',
                'res_model': 'whatsapp.message', 'res_id': message.id})
        return message

    def test_typed_out_once_and_kept(self):
        message = self._voice_note()
        with patch(POST, return_value=answer()) as post:
            record = self.Voice._type_out(message)
            again = self.Voice._type_out(message)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(record, again)
        self.assertEqual(record.state, 'done')
        self.assertEqual(record._card(), {
            'state': 'done', 'text': 'Ngifuna umsebenzi wokushayela.',
            'english': 'I am looking for a driving job.', 'language': 'isiZulu', 'error': ''})
        call = post.call_args
        self.assertEqual(call.kwargs['headers'], {'X-CLIENT-TOKEN': 'test-key'})
        self.assertEqual(call.kwargs['params'], {'translate': 'true'})
        self.assertEqual(call.kwargs['files']['file'], ('voice.ogg', b'OggS-voice', 'audio/ogg'))

    def test_english_is_not_repeated(self):
        heard = dict(HEARD, language_code='eng', transcription_text='I need a job.', translated_text='I need a job.')
        with patch(POST, return_value=answer(payload=heard)):
            record = self.Voice._type_out(self._voice_note())
        self.assertEqual(record.text, 'I need a job.')
        self.assertFalse(record.english)

    def test_nothing_is_sent_without_a_key(self):
        self.env['ir.config_parameter'].sudo().set_param(API_KEY_PARAM, '')
        self.assertFalse(self.Voice._enabled())
        with patch(POST) as post:
            record = self.Voice._type_out(self._voice_note())
        post.assert_not_called()
        self.assertEqual(record.state, 'failed')
        self.assertIn('No Vulavula API key', record.error)

    def test_a_failure_says_why_and_can_be_tried_again(self):
        message = self._voice_note()
        with patch(POST, return_value=answer(status=401)):
            record = self.Voice._type_out(message)
        self.assertEqual(record.state, 'failed')
        self.assertIn('did not accept the API key', record.error)
        with patch(POST, return_value=answer(status=429)):
            self.assertIn('used up', self.Voice._type_out(message).error)
        with patch(POST, return_value=answer()):
            record = self.Voice._type_out(message)
        self.assertEqual((record.state, record.error), ('done', False))
        self.assertEqual(self.Voice.search_count([('message_id', '=', message.id)]), 1)

    def test_no_words_and_no_audio(self):
        with patch(POST, return_value=answer(payload=dict(HEARD, transcription_text='  '))):
            self.assertIn('heard no words', self.Voice._type_out(self._voice_note()).error)
        with patch(POST) as post:
            record = self.Voice._type_out(self._voice_note(audio=None))
        post.assert_not_called()
        self.assertIn('WhatsApp no longer has it', record.error)

    def test_audio_missed_earlier_is_fetched_now(self):
        message = self._voice_note(audio=None, media_id='M77')
        stored = self.env['ir.attachment'].sudo().create({
            'name': 'late.ogg', 'raw': b'OggS-late', 'mimetype': 'audio/ogg'})
        fetch = 'odoo.addons.comm_whatsapp.models.whatsapp_message.WhatsAppMessage._download_and_store_media'
        with patch(fetch, return_value=stored) as download, patch(POST, return_value=answer()):
            record = self.Voice._type_out(message)
        download.assert_called_once()
        self.assertEqual(record.state, 'done')
        self.assertEqual(message.media_attachment_id, stored)

    def test_only_incoming_voice_notes(self):
        text = self._voice_note(message_type='text')
        with patch(POST) as post:
            self.assertEqual(self.Voice._type_out(text).state, 'failed')
        post.assert_not_called()

    def test_a_candidates_voice_note_is_noted(self):
        candidate = self.env['chat2work.candidate'].create({'name': 'Zzq Voice', 'phone': '+27820000301'})
        message = self._voice_note()
        log = 'odoo.addons.chat2work.models.chat2work_cv.Chat2workCandidateCv._c2w_log_event'
        Session = self.env['chat2work.wa.session']
        with patch(log, autospec=True) as noted:
            self.assertTrue(Session.wa_note_voice(message))
            self.assertFalse(Session.wa_note_voice(self._voice_note(wa_id='27820000999')))
        noted.assert_called_once()
        self.assertEqual(noted.call_args.args[0], candidate)
        self.assertEqual(noted.call_args.args[1:], ('whatsapp', 'inbound', 'Voice note', None, message.message_id))
