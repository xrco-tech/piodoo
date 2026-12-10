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
            'english': 'I am looking for a driving job.', 'language': 'isiZulu', 'language_code': 'zul', 'error': ''})
        call = post.call_args
        self.assertEqual(call.kwargs['headers'], {'X-CLIENT-TOKEN': 'test-key'})
        self.assertEqual(call.kwargs['params'], {'translate': 'true', 'lang_code': 'zul'})
        self.assertEqual(call.kwargs['files']['file'], ('voice.ogg', b'OggS-voice', 'audio/ogg'))

    def test_typed_out_again_as_another_language(self):
        message = self._voice_note()
        sesotho = dict(HEARD, transcription_text='Ke batla mosebetsi.', translated_text='I am looking for work.')
        with patch(POST, return_value=answer()):
            record = self.Voice._type_out(message)
        with patch(POST, return_value=answer(payload=sesotho)) as post:
            again = self.Voice._type_out(message, 'sot')
            self.Voice._type_out(message, 'xho')  # not a language offered: nothing is sent
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs['params']['lang_code'], 'sot')
        self.assertEqual(again, record)
        self.assertEqual((record.language, record.text, record.english),
                         ('sot', 'Ke batla mosebetsi.', 'I am looking for work.'))
        # A second try that fails leaves the text it has, and says why.
        with patch(POST, return_value=answer(status=429)):
            self.Voice._type_out(message, 'afr')
        self.assertEqual((record.state, record.language, record.text), ('done', 'sot', 'Ke batla mosebetsi.'))
        self.assertIn('used up', record.error)
        with patch(POST, return_value=answer()):
            self.Voice._type_out(message, 'zul')
        self.assertEqual((record.language, record.error), ('zul', False))

    def test_a_language_vulavula_has_no_room_for(self):
        message = self._voice_note()
        with patch(POST, return_value=answer(status=503)):
            record = self.Voice._type_out(message, 'sot')
        self.assertEqual(record.state, 'failed')
        self.assertIn('no room for Sesotho', record.error)
        with patch(POST, return_value=answer(status=500)):
            self.Voice._type_out(message)
        self.assertIn('not answering', record.error)

    def test_the_language_used_first(self):
        self.assertEqual(self.Voice._languages()['first'], 'zul')
        self.assertEqual([c['code'] for c in self.Voice._languages()['choices']], ['zul', 'sot', 'afr', 'eng'])
        self.env['ir.config_parameter'].sudo().set_param('chat2work.voice_language', 'sot')
        with patch(POST, return_value=answer()) as post:
            record = self.Voice._type_out(self._voice_note())
        self.assertEqual(post.call_args.kwargs['params']['lang_code'], 'sot')
        self.assertEqual(record.language, 'sot')
        self.env['ir.config_parameter'].sudo().set_param('chat2work.voice_language', 'klingon')
        self.assertEqual(self.Voice._languages()['first'], 'zul')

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


WA = 'odoo.addons.comm_whatsapp.models.whatsapp_message.WhatsAppMessage.send_whatsapp_payload'
READ = 'odoo.addons.chat2work.models.chat2work_cv_rebuild.Chat2workCandidateCvRebuild._c2w_ai_read_cv'
STORY = ('I worked as a delivery driver at Takealot for three years and before that as a packer at '
         'Shoprite. I finished matric at Orlando High School in 2015. I have a Code 10 licence.')
READ_BACK = {'full_name': '', 'town': 'Soweto', 'email': '', 'summary': '', 'skills': 'Driving, Packing',
             'languages': 'isiZulu, English', 'licence': 'Code 10 (C1)',
             'education': [{'school': 'Orlando High School', 'qualification': 'Matric', 'year': '2015'}],
             'experience': [{'role': 'Delivery driver', 'employer': 'Takealot', 'dates': '3 years', 'duties': ''}]}


@tagged('post_install', '-at_install', 'chat2work')
class TestChat2workVoiceAnswers(TransactionCase):
    """With the switch on, a job seeker's voice note is an answer."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Voice = cls.env['chat2work.voice.text']
        cls.Session = cls.env['chat2work.wa.session']
        ICP = cls.env['ir.config_parameter'].sudo()
        ICP.set_param(API_KEY_PARAM, 'test-key')
        ICP.set_param('chat2work.voice_answers', '1')
        ICP.set_param('chat2work.wa_phone_number_id', '')
        ICP.set_param('chat2work.public_base_url', 'https://c2w.example')
        ICP.set_param('comm_chatbot.anthropic_api_key', 'test-ai-key')
        cls.zanele = cls.env['chat2work.candidate'].create(
            {'name': 'Zanele Dube', 'phone': '+27825550188', 'whatsapp_opt_in': True})
        cls.count = 0

    def setUp(self):
        super().setUp()
        self.sent = []
        patch(WA, autospec=True, side_effect=self._fake_send).start()
        self.addCleanup(patch.stopall)

    def _fake_send(self, _self, recipient, content, account=None, log_body='', log_type='interactive'):
        self.sent.append(content)
        return {'success': True, 'message_id': 'wamid.vout%d' % len(self.sent)}

    def _texts(self):
        return [c['text']['body'] for c in self.sent if c.get('type') == 'text']

    def _voice_note(self, wa_id='27825550188'):
        type(self).count += 1
        message = self.env['whatsapp.message'].sudo().create({
            'message_id': 'wamid.answer%s' % self.count, 'is_incoming': True, 'message_type': 'audio',
            'wa_id': wa_id, 'message_body': 'Audio message', 'message_timestamp': fields.Datetime.now()})
        message.media_attachment_id = self.env['ir.attachment'].sudo().create({
            'name': 'voice.ogg', 'raw': b'OggS-voice', 'mimetype': 'audio/ogg',
            'res_model': 'whatsapp.message', 'res_id': message.id})
        return message

    def _heard(self, english, text='Ngisebenze...', language='zul'):
        return answer(payload=dict(HEARD, transcription_text=text, translated_text=english, language_code=language))

    def test_off_unless_switched_on(self):
        self.env['ir.config_parameter'].sudo().set_param('chat2work.voice_answers', '')
        with patch(POST) as post:
            self.assertFalse(self.Session.wa_take_voice(self._voice_note(), {}))
        post.assert_not_called()
        self.assertFalse(self.Voice.search_count([]))
        self.assertFalse(self.sent)

    def test_a_voice_note_fills_in_the_cv_form(self):
        message = self._voice_note()
        with patch(POST) as post:
            self.assertTrue(self.Session.wa_take_voice(message, {}))
            self.assertTrue(self.Session.wa_take_voice(message, {}))  # delivered twice
        post.assert_not_called()  # WhatsApp is not kept waiting
        record = self.Voice.search([('message_id', '=', message.id)])
        self.assertEqual((len(record), record.state, record.purpose), (1, 'waiting', 'cv'))
        self.assertEqual(len(self._texts()), 1)
        self.assertIn('Give us a minute', self._texts()[0])
        with patch(POST, return_value=self._heard(STORY)), patch(READ, autospec=True, return_value=READ_BACK) as read:
            self.Voice._cron_voice_answers()
            self.Voice._cron_voice_answers()
        read.assert_called_once()
        self.assertEqual(read.call_args.args[1], STORY)
        self.assertTrue(record.handled)
        details = self.zanele.cv_data
        self.assertEqual(details['experience'][0]['employer'], 'Takealot')
        self.assertEqual(details['licence'], 'Code 10 (C1)')
        # Nothing is a CV until they confirm it.
        self.assertEqual(self.zanele.cv_state, 'none')
        self.assertEqual(len(self.sent), 2)
        self.assertIn('https://c2w.example', self._texts()[-1])
        self.assertIn('from your voice note', self._texts()[-1])

    def test_the_form_is_sent_when_it_is_published(self):
        flow = self.env['chat2work.candidate']._c2w_ensure_cv_form()
        flow.with_context(skip_flow_json_regen=True).write({'status': 'PUBLISHED', 'flow_id_meta': '998877'})
        self.Session.wa_take_voice(self._voice_note(), {})
        with patch(POST, return_value=self._heard(STORY)), patch(READ, autospec=True, return_value=READ_BACK):
            self.Voice._cron_voice_answers()
        form = self.sent[-1]['interactive']
        self.assertEqual(form['type'], 'flow')
        self.assertIn('from your voice note', form['body']['text'])
        data = form['action']['parameters']['flow_action_payload']['data']
        self.assertEqual(data['job1_employer'], 'Takealot')
        # And the first form now says a voice note works too.
        first = self.zanele._c2w_cv_form_message(flow)['interactive']['body']['text']
        self.assertIn('Send a voice note', first)

    def test_too_short_not_heard_and_no_ai(self):
        self.Session.wa_take_voice(self._voice_note(), {})
        with patch(POST, return_value=self._heard('I need a job please.')), patch(READ, autospec=True) as read:
            self.Voice._cron_voice_answers()
        read.assert_not_called()
        self.assertIn('we need a bit more', self._texts()[-1])

        self.Session.wa_take_voice(self._voice_note(), {})
        with patch(POST, return_value=answer(status=500)):
            self.Voice._cron_voice_answers()
        self.assertIn("couldn't make out", self._texts()[-1])

        self.env['ir.config_parameter'].sudo().set_param('comm_chatbot.anthropic_api_key', '')
        self.Session.wa_take_voice(self._voice_note(), {})
        with patch(POST, return_value=self._heard(STORY)), patch(READ, autospec=True) as read:
            self.Voice._cron_voice_answers()
        read.assert_not_called()
        self.assertIn('Our team will use it', self._texts()[-1])
        self.assertFalse(self.zanele.cv_data)
        self.assertFalse(self.Voice.search_count([('handled', '=', False)]))

    def test_not_taken_from_someone_with_a_cv_or_no_profile(self):
        self.assertFalse(self.Session.wa_take_voice(self._voice_note(wa_id='27719990077'), {}))
        self.zanele.sudo().write({'cv_state': 'built'})
        self.assertFalse(self.Session.wa_take_voice(self._voice_note(), {}))
        self.assertFalse(self.sent)

    def test_the_work_they_want_said_aloud(self):
        self.zanele.sudo().write({'field': 'other', 'cv_state': 'built'})
        session = self.Session.sudo().create({
            'wa_id': '27825550188', 'msisdn': '+27825550188', 'screen': 'S12', 'candidate_id': self.zanele.id})
        self.assertIn('voice note', session._screen('S12')[0])
        self.assertTrue(self.Session.wa_take_voice(self._voice_note(), {}))
        record = self.Voice.search([], limit=1)
        self.assertEqual(record.purpose, 'work')
        with patch(POST, return_value=self._heard('Truck driver')):
            self.Voice._cron_voice_answers()
        self.assertEqual(self.zanele.wanted_work, 'Truck driver')
        self.assertFalse(session.exists())  # the questions are finished
        self.assertEqual(len(self.sent), 2)

    def test_an_id_number_said_aloud_is_not_kept(self):
        with patch(POST, return_value=self._heard('My ID is 9001015800085 thanks', text='I-ID yami 9001015800085')):
            record = self.Voice._type_out(self._voice_note())
        self.assertNotIn('9001015800085', record.text + record.english)
