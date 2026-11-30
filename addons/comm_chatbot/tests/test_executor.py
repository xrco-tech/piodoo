# -*- coding: utf-8 -*-
from odoo.tests import tagged
from .common import ChatbotTestCase


@tagged('comm_chatbot', 'executor', 'post_install', '-at_install')
class TestExecutor(ChatbotTestCase):

    def test_start_creates_conversation_and_advances(self):
        self.bot.engine_mode = 'shadow'
        # There's no adapter for these channels in test env (no channel addons
        # loaded), so we rely on shadow-mode short-circuit.
        c = self.env['comm.chatbot.executor'].start(
            self.bot, self.partner, 'whatsapp')
        self.assertTrue(c)
        # After greeting → menu, engine is waiting
        self.assertEqual(c.current_step_id, self.step_menu)
        self.assertEqual(c.lifecycle_state, 'waiting')

    def test_menu_input_advances(self):
        c = self.env['comm.chatbot.executor'].start(
            self.bot, self.partner, 'whatsapp')
        # Simulate an inbound "1"
        source = self.env['comm.interaction']  # placeholder
        c.write({'current_step_id': self.step_menu.id, 'lifecycle_state': 'waiting'})
        self.env['comm.chatbot.executor']._handle_input(c, None, '1')
        self.assertEqual(c.current_step_id, self.step_end)
        self.assertEqual(c.lifecycle_state, 'closed')

    def test_condition_step_branches(self):
        step_cond = self.env['comm.bot.step'].create({
            'bot_id': self.bot.id, 'name': 'is_vip',
            'kind': 'condition',
            'condition_expression': '{{state.vip}}',
        })
        step_yes = self.env['comm.bot.step'].create({
            'bot_id': self.bot.id, 'name': 'yes_branch',
            'kind': 'end', 'end_outcome': 'vip',
        })
        step_no = self.env['comm.bot.step'].create({
            'bot_id': self.bot.id, 'name': 'no_branch',
            'kind': 'end', 'end_outcome': 'normal',
        })
        self.env['comm.bot.step.option'].create({
            'step_id': step_cond.id, 'label': 'yes', 'value': 'yes',
            'next_step_id': step_yes.id,
        })
        self.env['comm.bot.step.option'].create({
            'step_id': step_cond.id, 'label': 'no', 'value': 'no',
            'is_default': True, 'next_step_id': step_no.id,
        })
        c = self.env['comm.conversation'].create({
            'partner_id': self.partner.id, 'bot_id': self.bot.id,
            'primary_channel_id': self.wa.id,
            'current_step_id': step_cond.id,
            'state': {'vip': True},
        })
        self.env['comm.chatbot.executor'].advance(c)
        self.assertEqual(c.outcome, 'vip')

    def test_shadow_mode_does_not_send(self):
        c = self.env['comm.chatbot.executor'].start(
            self.bot, self.partner, 'whatsapp')
        # No source_id should exist on any outbound interaction (shadow skipped)
        outbound = c.interaction_ids.filtered(lambda i: i.direction == 'outbound')
        self.assertTrue(outbound)
        for i in outbound:
            self.assertFalse(i.source_id)

    def test_menu_after_message_is_sent(self):
        """A message followed by a menu sends both, then waits."""
        c = self.env['comm.chatbot.executor'].start(
            self.bot, self.partner, 'whatsapp')
        sent = c.interaction_ids.filtered(lambda i: i.direction == 'outbound')
        self.assertEqual(sent.mapped('step_id'),
                         self.step_greeting | self.step_menu)
        self.assertEqual(c.lifecycle_state, 'waiting')

    def test_set_variable_keeps_a_value(self):
        Step = self.env['comm.bot.step']
        end = Step.create({'bot_id': self.bot.id, 'name': 'stop', 'kind': 'end'})
        keep = Step.create({
            'bot_id': self.bot.id, 'name': 'keep', 'kind': 'set_variable',
            'set_variable_name': 'greeting',
            'set_variable_value': 'Hi {{contact.first_name}}',
            'next_step_id': end.id,
        })
        c = self.env['comm.conversation'].create({
            'partner_id': self.partner.id, 'bot_id': self.bot.id,
            'primary_channel_id': self.wa.id, 'current_step_id': keep.id,
        })
        self.env['comm.chatbot.executor'].advance(c)
        self.assertEqual(c.state['greeting'], 'Hi Test')
        self.assertEqual(c.lifecycle_state, 'closed')

    def _other_bot(self):
        """A second bot: asks one question, then ends."""
        Step = self.env['comm.bot.step']
        other = self.env['comm.bot'].create({
            'name': 'Other bot', 'engine_mode': 'shadow',
            'channel_ids': [(6, 0, [self.wa.id])],
        })
        stop = Step.create({'bot_id': other.id, 'name': 'stop', 'kind': 'end'})
        ask = Step.create({
            'bot_id': other.id, 'name': 'ask', 'kind': 'input',
            'body': 'Which town?', 'input_type': 'text',
            'input_save_to': 'town', 'next_step_id': stop.id,
        })
        other.entry_step_id = ask
        return other

    def test_jump_and_come_back(self):
        Step = self.env['comm.bot.step']
        Exec = self.env['comm.chatbot.executor']
        other = self._other_bot()
        after = Step.create({
            'bot_id': self.bot.id, 'name': 'after', 'kind': 'message',
            'body': 'Thanks, {{state.place}}.',
        })
        jump = Step.create({
            'bot_id': self.bot.id, 'name': 'go', 'kind': 'jump',
            'jump_target_bot_id': other.id, 'jump_return': True,
            'jump_mapping': [{'from': 'place', 'to': 'town', 'direction': 'out'}],
            'next_step_id': after.id,
        })
        c = self.env['comm.conversation'].create({
            'partner_id': self.partner.id, 'bot_id': self.bot.id,
            'primary_channel_id': self.wa.id, 'current_step_id': jump.id,
        })
        Exec.advance(c)
        self.assertEqual(c.bot_id, other, "now inside the other bot")
        self.assertEqual(c.current_step_id, other.entry_step_id)
        self.assertEqual(c.lifecycle_state, 'waiting')
        Exec._handle_input(c, None, 'Soweto')
        self.assertEqual(c.bot_id, self.bot, "back in the first bot")
        self.assertEqual(c.state['place'], 'Soweto')
        self.assertFalse(c.state['__stack'])
        last = c.interaction_ids.filtered(
            lambda i: i.direction == 'outbound').sorted('id')[-1]
        self.assertEqual(last.rendered_body, 'Thanks, Soweto.')

    def test_jump_without_return_does_not_come_back(self):
        other = self._other_bot()
        jump = self.env['comm.bot.step'].create({
            'bot_id': self.bot.id, 'name': 'go', 'kind': 'jump',
            'jump_target_bot_id': other.id,
            'next_step_id': self.step_end.id,
        })
        c = self.env['comm.conversation'].create({
            'partner_id': self.partner.id, 'bot_id': self.bot.id,
            'primary_channel_id': self.wa.id, 'current_step_id': jump.id,
        })
        self.env['comm.chatbot.executor'].advance(c)
        self.assertEqual(c.bot_id, self.bot)
        self.assertFalse((c.state or {}).get('__stack'))

    def _route(self, value):
        """A condition on which value state.route has: sfm, lead, or other."""
        Step = self.env['comm.bot.step']
        Option = self.env['comm.bot.step.option']
        tag = str(value).strip() or 'none'
        check = Step.create({
            'bot_id': self.bot.id, 'name': 'route_' + tag, 'kind': 'condition',
            'condition_mode': 'equals',
            'condition_expression': '{{state.route}}',
        })
        for label, default in (('sfm', False), ('lead', False), ('other', True)):
            end = Step.create({'bot_id': self.bot.id,
                               'name': 'end_%s_%s' % (label, tag),
                               'kind': 'end', 'end_outcome': label})
            Option.create({'step_id': check.id, 'label': label, 'value': label,
                           'is_default': default, 'next_step_id': end.id})
        c = self.env['comm.conversation'].create({
            'partner_id': self.partner.id, 'bot_id': self.bot.id,
            'primary_channel_id': self.wa.id, 'current_step_id': check.id,
            'state': {'route': value} if value is not None else {},
        })
        self.env['comm.chatbot.executor'].advance(c)
        return c.outcome

    def test_condition_by_value(self):
        self.assertEqual(self._route('sfm'), 'sfm')
        self.assertEqual(self._route(' LEAD '), 'lead', "case and spaces ignored")
        self.assertEqual(self._route('unknown'), 'other',
                         "a value no branch names takes the default branch")
        self.assertEqual(self._route(None), 'other')

    def _render(self, step, channel):
        c = self.env['comm.conversation'].new({
            'partner_id': self.partner.id, 'bot_id': self.bot.id,
            'primary_channel_id': channel.id, 'state': {}})
        return self.env['comm.chatbot.renderer'].render(step, c)

    def test_header_and_footer_per_channel(self):
        self.wa.supports_header_footer = True
        self.step_menu.write({'header': 'Hi {{contact.first_name}}', 'footer': 'Reply STOP to leave'})
        on_wa = self._render(self.step_menu, self.wa)
        self.assertEqual((on_wa['header'], on_wa['body'], on_wa['footer']),
                         ('Hi Test', 'Choose:', 'Reply STOP to leave'))
        on_ussd = self._render(self.step_menu, self.ussd)
        self.assertEqual((on_ussd['header'], on_ussd['footer']), ('', ''))
        self.assertEqual(
            on_ussd['body'],
            'Hi Test\nChoose:\n\n1. Balance\n2. Payments\n3. Help\nReply STOP to leave')
        # A step with neither is unchanged.
        plain = self._render(self.step_greeting, self.ussd)
        self.assertEqual(plain['body'], 'Hello Test')

    def test_long_button_label_matches_its_cut_reply(self):
        option = self.step_menu.option_ids.sorted('sequence')[1]
        option.write({'label': 'Payments and statements for this month', 'value': 'pay'})
        c = self.env['comm.conversation'].create({
            'partner_id': self.partner.id, 'bot_id': self.bot.id,
            'primary_channel_id': self.wa.id, 'current_step_id': self.step_menu.id})
        picked = self.env['comm.chatbot.executor']._match_option(
            self.step_menu, 'Payments and stateme', c)
        self.assertEqual(picked['value'], 'pay')

    def test_uploaded_image_has_an_address(self):
        """An image kept as a file is given to the channel by its address."""
        attachment = self.env['ir.attachment'].create({
            'name': 'logo.png', 'raw': b'not really a png', 'public': True})
        media = self.env['comm.bot.step.media'].create({
            'step_id': self.step_greeting.id, 'kind': 'image',
            'attachment_id': attachment.id})
        self.assertTrue(media._address().endswith('/web/image/%s' % attachment.id))
        rendered = self._render(self.step_greeting, self.wa)
        self.assertEqual(rendered['media'][0]['url'], media._address())
        media.write({'url': 'https://example.com/a.png'})
        self.assertEqual(media._address(), 'https://example.com/a.png')


@tagged('comm_chatbot', 'executor', 'post_install', '-at_install')
class TestFormStep(ChatbotTestCase):
    """A Form step: sent where the channel has forms, waited for, and its
    answers kept together. Nothing is sent: the bot is in shadow mode."""

    class _WithForms:
        """A stand-in for a channel adapter that can send forms."""
        ready = True

        def step_form(self, env, step):
            return {'id': 1, 'name': 'details', 'ready': True,
                    'fields': ['town', 'age']} if self.ready else None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Step = cls.env['comm.bot.step']
        cls.step_thanks = Step.create({
            'bot_id': cls.bot.id, 'name': 'thanks', 'kind': 'message',
            'body': 'Thanks, {{state.details.town}}.', 'next_step_id': cls.step_end.id})
        cls.step_ask = Step.create({
            'bot_id': cls.bot.id, 'name': 'ask instead', 'kind': 'input',
            'body': 'Which town?', 'input_save_to': 'town'})
        cls.step_form = Step.create({
            'bot_id': cls.bot.id, 'name': 'details form', 'kind': 'form',
            'body': 'Tell us about you, {{contact.first_name}}.',
            'form_button': 'Fill in', 'input_save_to': 'details',
            'form_prefill': {'name': '{{contact.name}}', 'fixed': 'yes'},
            'next_step_id': cls.step_thanks.id,
            'on_unsupported_step_id': cls.step_ask.id})
        cls.bot.entry_step_id = cls.step_form
        cls.Exec = cls.env['comm.chatbot.executor']

    def setUp(self):
        super().setUp()
        # Whatever channel add-ons are installed, the adapter is ours.
        from unittest.mock import patch
        self.adapter = self._WithForms
        patcher = patch.object(type(self.Exec), '_get_adapter',
                               lambda s, channel: self.adapter)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _start(self, code='whatsapp', adapter=_WithForms):
        self.adapter = adapter
        return self.Exec.start(self.bot, self.partner, code)

    def test_form_is_sent_and_waited_for(self):
        c = self._start()
        self.assertEqual((c.current_step_id, c.lifecycle_state),
                         (self.step_form, 'waiting'))
        sent = c.interaction_ids.filtered(lambda i: i.direction == 'outbound')
        self.assertEqual(sent.mapped('rendered_body'), ['Tell us about you, Test.'])

    def test_what_the_message_carries(self):
        c = self._start()
        form = self.env['comm.chatbot.renderer'].render(self.step_form, c)['form']
        self.assertEqual(form['button'], 'Fill in')
        self.assertEqual(form['data'], {'name': 'Test Contact', 'fixed': 'yes'})
        self.assertEqual(self.Exec.form_token_target(form['token']),
                         (c, self.step_form))

    def test_a_token_that_is_not_ours_names_nothing(self):
        for token in ('', 'c2wcv:12', 'flowstep:x:1', 'flowstep:1', 'flowstep:999999999:1'):
            conversation, step = self.Exec.form_token_target(token)
            self.assertFalse(conversation and step, token)

    def test_answers_are_kept_together_and_the_flow_carries_on(self):
        c = self._start()
        self.Exec._handle_input(c, None, '', form={'town': 'Durban', 'age': '31'})
        self.assertEqual(c.state['details'], {'town': 'Durban', 'age': '31'})
        self.assertEqual(c.lifecycle_state, 'closed')
        self.assertEqual(c.interaction_ids.sorted('id')[-1].rendered_body, 'Thanks, Durban.')

    def test_typing_instead_sends_the_form_again(self):
        c = self._start()
        self.Exec._handle_input(c, None, 'hello?')
        self.assertEqual((c.current_step_id, c.lifecycle_state),
                         (self.step_form, 'waiting'))
        self.assertNotIn('details', c.state or {})
        self.assertEqual(len(c.interaction_ids.filtered(
            lambda i: i.direction == 'outbound' and i.step_id == self.step_form)), 2)

    def test_no_forms_on_the_channel_goes_the_other_way(self):
        c = self._start('ussd', adapter=None)
        self.assertEqual((c.current_step_id, c.lifecycle_state),
                         (self.step_ask, 'waiting'))

    def test_no_other_way_carries_on(self):
        self.step_form.on_unsupported_step_id = False
        c = self._start('ussd', adapter=None)
        self.assertEqual(c.lifecycle_state, 'closed')
        self.assertEqual(c.interaction_ids.sorted('id')[-1].rendered_body, 'Thanks, .')

    def test_a_form_that_cannot_be_sent_is_left_out(self):
        class NotReady(self._WithForms):
            ready = False
        c = self._start(adapter=NotReady)
        self.assertEqual(c.current_step_id, self.step_ask)
