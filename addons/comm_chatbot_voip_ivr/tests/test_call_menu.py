# -*- coding: utf-8 -*-
import base64
import io
import wave
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.comm_chatbot.models.runtime.adapter_registry import get_adapter
from odoo.addons.comm_chatbot_voip_ivr.models.comm_voip_prompt import CommVoipPrompt, VoiceError


def wav(rate=8000, channels=1, seconds=0.1):
    out = io.BytesIO()
    with wave.open(out, 'wb') as f:
        f.setnchannels(channels)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(b'\x01\x02' * int(rate * seconds) * channels)
    return out.getvalue()


@tagged('post_install', '-at_install')
class TestCallMenu(TransactionCase):
    """A flow connected to a VoIP line answers its calls. The speech service
    is never called: what it would return is made here."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Session = cls.env['comm.voip.ivr.session']
        cls.Prompt = cls.env['comm.voip.prompt']
        cls.voip = cls.env['comm.channel'].get_by_code('voip')
        cls.env['ir.config_parameter'].sudo().set_param('comm_voip.azure_speech_key', 'not-a-real-key')
        cls.env['ir.config_parameter'].sudo().set_param('chat2work.azure_speech_key', False)
        cls.env['comm.bot'].search([]).write({'voip_account_id': False})
        cls.account = cls.env['comm.voip.account'].create({
            'name': 'Test line', 'provider': 'asterisk', 'caller_id': '0108221225'})
        cls.bot = cls.env['comm.bot'].create({
            'name': 'Phone line', 'channel_ids': [(6, 0, cls.voip.ids)]})
        Step = cls.env['comm.bot.step']
        cls.jobs = Step.create({'bot_id': cls.bot.id, 'name': 'Jobs', 'kind': 'message',
                                'body': 'Send JOBS to our WhatsApp number.'})
        cls.bye = Step.create({'bot_id': cls.bot.id, 'name': 'Goodbye', 'kind': 'end',
                               'end_outcome': 'heard job information'})
        cls.jobs.next_step_id = cls.bye
        cls.back = Step.create({'bot_id': cls.bot.id, 'name': 'Call back', 'kind': 'handoff',
                                'handoff_message': 'We will call you back.'})
        cls.menu = Step.create({
            'bot_id': cls.bot.id, 'name': 'Menu', 'kind': 'menu', 'body': 'What do you need?',
            'option_ids': [
                (0, 0, {'sequence': 1, 'label': 'Hear how to find jobs', 'next_step_id': cls.jobs.id}),
                (0, 0, {'sequence': 2, 'label': 'Ask for a call back', 'next_step_id': cls.back.id}),
            ]})
        cls.welcome = Step.create({'bot_id': cls.bot.id, 'name': 'Welcome', 'kind': 'message',
                                   'body': 'Welcome to Chat2Work.', 'next_step_id': cls.menu.id})
        cls.bot.entry_step_id = cls.welcome
        cls.bot.voip_account_id = cls.account

    def setUp(self):
        super().setUp()
        self.made = []

        def fake(prompt_model, text, language):
            self.made.append((text, language))
            return wav()
        patcher = patch.object(CommVoipPrompt, '_synthesize', autospec=True, side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _texts(self, turn):
        return [self.Prompt.search([('key', '=', key)]).text for key in turn['play']]

    def _session(self, ref):
        return self.Session.search([('channel_ref', '=', ref)])

    # ── Who answers ──────────────────────────────────────────────────────

    def test_no_flow_on_the_line_rings_the_phones(self):
        self.bot.voip_account_id = False
        self.assertIs(self.Session.ivr_start('c0', '0821234567', '0108221225'), False)
        self.assertFalse(self._session('c0'))

    def test_one_flow_answers_a_line(self):
        other = self.bot.copy({'name': 'Other'})
        adapter = get_adapter('voip')()
        adapter.connect(self.env, other, self.account.id, True)
        self.assertEqual(other.voip_account_id, self.account)
        self.assertFalse(self.bot.voip_account_id, "the first flow was taken off the line")
        adapter.connect(self.env, other, self.account.id, False)
        self.assertFalse(other.voip_account_id)

    # ── A call ───────────────────────────────────────────────────────────

    def test_welcome_then_menu_then_a_key(self):
        turn = self.Session.ivr_start('c1', '0821234567', '0108221225')
        self.assertTrue(turn['wait'])
        self.assertEqual(turn['digits'], 'one')
        self.assertEqual(self._texts(turn), [
            'Welcome to Chat2Work.',
            'What do you need? Hear how to find jobs: press 1. Ask for a call back: press 2.',
        ])
        turn = self.Session.ivr_key('c1', '1')
        self.assertFalse(turn['wait'], "the call ends after the last words")
        self.assertEqual(self._texts(turn), ['Send JOBS to our WhatsApp number.'])
        session = self._session('c1')
        self.assertEqual(session.outcome, 'completed')
        self.assertEqual(session.how_ended, 'heard job information')
        self.assertEqual(session.keys, '1')
        self.assertEqual(session.conversation_id.lifecycle_state, 'closed')
        self.Session.ivr_end('c1', 42)
        self.assertEqual(session.duration, 42)
        self.assertEqual(session.outcome, 'completed', "hanging up after the end changes nothing")

    def test_a_hand_over_takes_a_call_back(self):
        self.Session.ivr_start('c2', '0821234567', '0108221225')
        turn = self.Session.ivr_key('c2', '2')
        self.assertFalse(turn['wait'])
        self.assertEqual(self._texts(turn), ['We will call you back.'])
        session = self._session('c2')
        self.assertEqual(session.outcome, 'callback')
        callback = session.callback_ids
        self.assertEqual(len(callback), 1)
        self.assertEqual(callback.number, '0821234567')
        self.assertEqual(callback.state, 'open')
        self.assertFalse(callback.after_hours)
        callback.action_done()
        self.assertEqual(callback.state, 'done')
        self.assertEqual(callback.done_by, self.env.user)

    def test_a_wrong_key_three_times_says_goodbye(self):
        first = self.Session.ivr_start('c3', '0821234567', '0108221225')
        for __ in range(2):
            turn = self.Session.ivr_key('c3', '9')
            self.assertTrue(turn['wait'])
            self.assertEqual(self._texts(turn), self._texts(first)[-1:], "the menu is said again")
        turn = self.Session.ivr_key('c3', '9')
        self.assertFalse(turn['wait'])
        self.assertEqual(self._texts(turn), ['We did not get a key. Goodbye.'])
        self.assertEqual(self._session('c3').outcome, 'no_key')

    def test_silence_three_times_can_take_a_call_back(self):
        self.account.ivr_no_key = 'callback'
        first = self.Session.ivr_start('c4', '0821234567', '0108221225')
        for __ in range(2):
            turn = self.Session.ivr_silence('c4')
            self.assertTrue(turn['wait'])
            self.assertEqual(turn['play'], first['play'], "everything is said again")
        turn = self.Session.ivr_silence('c4')
        self.assertFalse(turn['wait'])
        self.assertEqual(self._texts(turn), ['Thank you. We will call you back on this number.'])
        session = self._session('c4')
        self.assertEqual(session.outcome, 'callback')
        self.assertEqual(len(session.callback_ids), 1)

    def test_a_right_key_after_a_wrong_one(self):
        self.Session.ivr_start('c5', '0821234567', '0108221225')
        self.Session.ivr_key('c5', '9')
        turn = self.Session.ivr_key('c5', '1')
        self.assertEqual(self._texts(turn), ['Send JOBS to our WhatsApp number.'])
        self.assertEqual(self._session('c5').keys, '9 1')

    def test_the_caller_hangs_up_at_the_menu(self):
        self.Session.ivr_start('c6', '0821234567', '0108221225')
        self.assertTrue(self.Session.ivr_end('c6', 9))
        session = self._session('c6')
        self.assertEqual(session.outcome, 'hangup')
        self.assertEqual(session.how_ended, 'Hung up at: Menu')
        self.assertEqual(session.duration, 9)
        self.assertEqual(session.duration_display, '0:09')
        self.assertEqual(session.conversation_id.lifecycle_state, 'closed')
        self.assertEqual(self.Session.ivr_key('c6', '1'), {
            'play': [], 'wait': False, 'digits': 'one', 'timeout': 6}, "a key after the end")
        self.assertFalse(self.Session.ivr_end('nobody'))

    # ── Open hours ───────────────────────────────────────────────────────

    def test_open_hours(self):
        from datetime import datetime
        account = self.account
        self.assertTrue(account._ivr_open_now(datetime(2026, 12, 12, 23, 0)), "no hours set")
        account.ivr_hours = True
        # Johannesburg is two hours ahead of the clock the server keeps.
        self.assertTrue(account._ivr_open_now(datetime(2026, 12, 10, 6, 0)), "Thursday 08:00")
        self.assertFalse(account._ivr_open_now(datetime(2026, 12, 10, 5, 59)), "Thursday 07:59")
        self.assertFalse(account._ivr_open_now(datetime(2026, 12, 10, 15, 0)), "Thursday 17:00")
        self.assertFalse(account._ivr_open_now(datetime(2026, 12, 12, 8, 0)), "Saturday")
        account.ivr_days = 'every'
        self.assertTrue(account._ivr_open_now(datetime(2026, 12, 12, 8, 0)))
        self.assertEqual(account._ivr_hours_text(), 'every day, 08:00 to 17:00')

    def test_after_hours_offers_a_call_back(self):
        Account = type(self.account)
        with patch.object(Account, '_ivr_open_now', return_value=False):
            turn = self.Session.ivr_start('c7', '0821234567', '0108221225')
        self.assertTrue(turn['wait'])
        self.assertEqual(self._texts(turn),
                         ['We are closed right now. To ask for a call back, press 1.'])
        session = self._session('c7')
        self.assertTrue(session.after_hours)
        self.assertFalse(session.conversation_id, "the flow is not run")
        again = self.Session.ivr_key('c7', '5')
        self.assertEqual(again['play'], turn['play'])
        done = self.Session.ivr_key('c7', '1')
        self.assertFalse(done['wait'])
        self.assertEqual(session.outcome, 'callback')
        self.assertTrue(session.callback_ids.after_hours)

    def test_after_hours_without_a_call_back(self):
        self.account.ivr_closed_callback = False
        with patch.object(type(self.account), '_ivr_open_now', return_value=False):
            turn = self.Session.ivr_start('c8', '0821234567', '0108221225')
        self.assertFalse(turn['wait'])
        self.assertEqual(self._session('c8').outcome, 'closed')

    # ── Sounds ───────────────────────────────────────────────────────────

    def test_the_same_words_are_made_once(self):
        self.Session.ivr_start('c9', '0821234567', '0108221225')
        self.Session.ivr_start('c10', '0827654321', '0108221225')
        self.assertEqual(len(self.made), 2, "welcome and menu, once each")
        self.assertEqual({language for __, language in self.made}, {'en'})
        key = self.Prompt.search([('text', '=', 'Welcome to Chat2Work.')]).key
        audio = self.Prompt.ivr_audio(key)
        self.assertEqual(base64.b64decode(audio)[:4], b'RIFF')
        self.assertIs(self.Prompt.ivr_audio('0' * 40), False)

    def test_the_flows_language_picks_the_voice(self):
        get_adapter('voip')().set_voice_language(self.env, self.bot, 'zu')
        self.assertEqual(self.bot.default_language, 'zu_ZA')
        turn = self.Session.ivr_start('c11', '0821234567', '0108221225')
        self.assertEqual({language for __, language in self.made}, {'zu'})
        self.assertIn('Hear how to find jobs: cindezela 1.', self._texts(turn)[1])
        self.assertEqual(self._session('c11').language, 'zu')

    def test_a_recording_is_played_in_place_of_the_voice(self):
        adapter = get_adapter('voip')()
        adapter.set_recording(self.env, self.menu, 'menu.wav', wav(rate=44100, channels=2))
        recording = self.Prompt._recording(self.menu, 'en')
        with wave.open(io.BytesIO(base64.b64decode(recording.audio))) as kept:
            self.assertEqual((kept.getframerate(), kept.getnchannels(), kept.getsampwidth()),
                             (8000, 1, 2))
        turn = self.Session.ivr_start('c12', '0821234567', '0108221225')
        self.assertEqual(turn['play'][1], recording.key)
        self.assertEqual([text for text, __ in self.made], ['Welcome to Chat2Work.'])
        spoken = adapter.spoken(self.env, self.menu, 'What do you need?', [])
        self.assertEqual(spoken['recording'], 'menu.wav')
        self.assertTrue(adapter.listen(self.env, self.menu, '').startswith('data:audio/wav;base64,'))
        adapter.remove_recording(self.env, self.menu)
        self.assertFalse(self.Prompt._recording(self.menu, 'en'))
        with self.assertRaises(UserError):
            adapter.set_recording(self.env, self.menu, 'menu.mp3', b'ID3 not a wav file')

    def test_no_voice_and_no_recording_still_waits_for_a_key(self):
        self.env['ir.config_parameter'].sudo().set_param('comm_voip.azure_speech_key', False)
        turn = self.Session.ivr_start('c13', '0821234567', '0108221225')
        self.assertEqual(turn['play'], [])
        self.assertTrue(turn['wait'])
        self.assertFalse(self.made)
        self.assertFalse(get_adapter('voip')().spoken(self.env, self.menu, 'x', [])['can_listen'])
        with self.assertRaises(UserError):
            get_adapter('voip')().listen(self.env, self.menu, 'What do you need?')

    def test_a_voice_that_fails_is_skipped(self):
        with patch.object(CommVoipPrompt, '_synthesize', autospec=True,
                          side_effect=VoiceError('down')):
            turn = self.Session.ivr_start('c14', '0821234567', '0108221225')
        self.assertEqual(turn['play'], [])
        self.assertTrue(turn['wait'])
        self.assertFalse(self.Prompt.search([('text', '=', 'Welcome to Chat2Work.')]))

    def test_own_wording_for_voice_is_read_as_written(self):
        self.env['comm.bot.step.channel.override'].create({
            'step_id': self.menu.id, 'channel_id': self.voip.id,
            'body_override': 'For jobs press 1, for a call back press 2.'})
        turn = self.Session.ivr_start('c15', '0821234567', '0108221225')
        self.assertEqual(self._texts(turn)[1], 'For jobs press 1, for a call back press 2.')

    # ── Who called ───────────────────────────────────────────────────────

    def test_a_caller_is_matched_on_the_last_nine_digits(self):
        known = self.env['res.partner'].create({'name': 'Thandi', 'mobile': '+27821234567'})
        self.Session.ivr_start('c16', '0821234567', '0108221225')
        self.assertEqual(self._session('c16').partner_id, known)
        self.Session.ivr_start('c17', '0835550000', '0108221225')
        fresh = self._session('c17').partner_id
        self.assertEqual(fresh.mobile, '+27835550000')
        self.Session.ivr_start('c18', 'anonymous', '0108221225')
        self.Session.ivr_start('c19', '', '0108221225')
        self.assertEqual(self._session('c18').partner_id, self._session('c19').partner_id)
        self.assertEqual(self._session('c18').partner_id.name, 'Caller with no number')

    def test_two_lines_are_told_apart_by_the_number_called(self):
        second = self.env['comm.voip.account'].create({
            'name': 'Second line', 'provider': 'asterisk', 'caller_id': '+27 10 555 0000'})
        other = self.bot.copy({'name': 'Other'})
        other.voip_account_id = second
        Account = self.env['comm.voip.account']
        self.assertEqual(Account._ivr_for_number('27108221225'), self.account)
        self.assertEqual(Account._ivr_for_number('0105550000'), second)
        self.assertFalse(Account._ivr_for_number('s'))

    # ── The builder ──────────────────────────────────────────────────────

    def test_the_builder_shows_what_the_caller_hears(self):
        if 'sediba.flows' not in self.env:
            self.skipTest('Interaction Flows is not installed')
        Flows = self.env['sediba.flows']
        data = Flows.load(self.bot.id)
        menu = next(s for s in data['steps'] if s['id'] == self.menu.id)
        out = menu['out']['voip']
        self.assertEqual(out['how'], 'Read out, then waits for a key')
        self.assertEqual(out['spoken']['text'],
                         'What do you need? Hear how to find jobs: press 1. Ask for a call back: press 2.')
        self.assertEqual(out['spoken']['language'], 'English')
        self.assertTrue(out['spoken']['can_listen'])
        back = next(s for s in data['steps'] if s['id'] == self.back.id)
        self.assertEqual(back['out']['voip']['how'], 'Read out, then takes a call back request')
        connection = next(c for c in data['flow']['connections'] if c['channel_id'] == self.voip.id)
        self.assertEqual(connection['voice']['value'], 'en')
        self.assertIn('Calls to 0108221225 are answered by this flow.',
                      [line['text'] for line in connection['lines']])
        heard = Flows.voice_listen(self.menu.id, self.voip.id)
        self.assertTrue(heard.startswith('data:audio/wav;base64,'))
        self.assertFalse(self.Prompt.search([]), "listening keeps nothing")
        data = Flows.set_recording(self.menu.id, self.voip.id, 'menu.wav',
                                   base64.b64encode(wav()).decode())
        menu = next(s for s in data['steps'] if s['id'] == self.menu.id)
        self.assertEqual(menu['out']['voip']['spoken']['recording'], 'menu.wav')
        data = Flows.remove_recording(self.menu.id, self.voip.id)
        menu = next(s for s in data['steps'] if s['id'] == self.menu.id)
        self.assertFalse(menu['out']['voip']['spoken']['recording'])
        data = Flows.save_flow(self.bot.id, {'voice_language': 'af'})
        connection = next(c for c in data['flow']['connections'] if c['channel_id'] == self.voip.id)
        self.assertEqual(connection['voice']['value'], 'af')
