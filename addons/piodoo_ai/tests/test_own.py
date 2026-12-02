# -*- coding: utf-8 -*-
import types
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..models import piodoo_ai_agent as mod
from ..models import piodoo_ai_tabs as tabs

BUILT_IN = "You are a test assistant."


class Answer:
    """What the AI service sends back, for a test that must never call it."""
    status_code = 200
    text = 'x'

    def __init__(self, text="Done."):
        self.body = {'content': [{'type': 'text', 'text': text}],
                     'usage': {'input_tokens': 1000, 'output_tokens': 100}}

    def json(self):
        return self.body


@tagged('post_install', '-at_install')
class TestOwnAgents(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Agent = cls.env['piodoo.ai.agent']
        cls.agent = cls.Agent.create({'key': 'test_bot', 'name': 'Tester', 'description': 'Tests things.'})
        cls.timer = cls.Agent.create({'key': 'test_timer', 'name': 'Timer'})
        chat = {'addon': 'web', 'path': 'x', 'prompt': 'PROMPT', 'llm': 'LLM', 'llm_param': False,
                'usage': ('other', 'test_bot'), 'chat': 'cc'}
        extra = {'skills': [('make', "Making", 'makes', "Makes things.", ['create_thing']),
                            ('look', "Looking", 'reads', "Looks.", ['list_things'])],
                 'asks_first': True, 'library': False, 'crons': [('base.autovacuum_job', "Tidy up", '')],
                 'places': ["Here"], 'who': "Everyone"}
        fake = types.SimpleNamespace(PROMPT=BUILT_IN, LLM='claude-haiku-4-5-20251001')
        for target in (
                patch.dict(mod.FEATURES, {'test_bot': chat, 'test_timer': dict(chat, chat=False)}),
                patch.dict(tabs.TABS, {'test_bot': extra}),
                patch.object(type(cls.Agent), '_installed_addons', lambda self: {'web'}),
                patch.object(type(cls.Agent), '_feature_module', lambda self: fake),
                patch.object(type(cls.Agent), '_chat_blocked', lambda self: False)):
            target.start()
            cls.addClassCleanup(target.stop)
        cls.TOOLS = [{'name': 'create_thing'}, {'name': 'list_things'}]

    def _as(self, copy):
        return self.Agent.with_context(piodoo_ai_copy=copy['id'])

    def test_new_agent_starts_as_built(self):
        self.Agent.ui_save(self.agent.id, "Changed.")
        self.Agent.ui_set_skill(self.agent.id, 'make', False)
        out = self.Agent.ui_new(self.agent.id, "  Trial  ", '')
        self.assertEqual(out['name'], 'Trial')
        self.assertTrue(out['own'])
        self.assertEqual(out['base_name'], 'Tester')
        self.assertEqual(out['status'], 'test')
        self.assertEqual(out['description'], 'Tests things.')
        self.assertEqual(out['instructions'], BUILT_IN)
        self.assertFalse(out['changed'])
        self.assertTrue(all(skill['on'] for skill in out['tabs']['skills']))
        # Met on this screen only: no timer, and administrators only.
        self.assertEqual(out['tabs']['crons'], [])
        self.assertEqual(out['tabs']['places'], ["The chat on this screen"])
        self.assertIn('Everyone', out['tabs']['limits']['who'])
        home = self.Agent.ui_home()
        self.assertIn('Trial', [card['name'] for card in home['agents']])
        self.assertEqual([base['name'] for base in home['bases']], ['Tester'])

    def test_duplicate_takes_everything_over(self):
        self.Agent.ui_save(self.agent.id, "Changed.")
        self.Agent.ui_set_skill(self.agent.id, 'make', False)
        with patch.object(type(self.Agent), '_month_spend', lambda self: 0.0), \
                patch.object(type(self.Agent), '_model_options', lambda self: ['claude-opus-5-5']):
            self.Agent.ui_set_limits(self.agent.id, 'claude-opus-5-5', 50, 2)
            out = self.Agent.ui_new(self.agent.id, "Tester (copy)", "Mine.", True)
        self.assertEqual(out['description'], 'Mine.')
        self.assertEqual(out['instructions'], "Changed.")
        self.assertTrue(out['changed'])
        self.assertEqual(out['versions'], 1)
        self.assertEqual({skill['key']: skill['on'] for skill in out['tabs']['skills']}, {'make': False, 'look': True})
        self.assertEqual(out['tabs']['limits']['model'], 'claude-opus-5-5')
        self.assertEqual(out['tabs']['limits']['monthly_cap'], 50)
        # A copy of a copy runs on the same built-in agent.
        again = self.Agent.ui_new(out['id'], "Third", '', True)
        self.assertEqual(again['base_name'], 'Tester')
        self.assertEqual(again['instructions'], "Changed.")
        # Changing the copy leaves the original alone, and the other way round.
        self.Agent.ui_save(out['id'], "Copy only.")
        self.assertEqual(self.Agent.ui_agent(self.agent.id)['instructions'], "Changed.")
        self.assertEqual(self.Agent.ui_reset(out['id'])['instructions'], BUILT_IN)

    def test_a_copy_answers_only_in_its_own_chat(self):
        copy = self.Agent.ui_new(self.agent.id, "Trial", '')
        self.Agent.ui_save(copy['id'], "Copy wording.")
        self.Agent.ui_set_skill(copy['id'], 'make', False)
        # The assistant, asked by anyone, is the built-in one.
        self.assertEqual(self.Agent._instructions_for('test_bot', 'default'), 'default')
        self.assertEqual(self.Agent._tools_for('test_bot', self.TOOLS), self.TOOLS)
        # In the copy's chat it is the copy.
        As = self._as(copy)
        self.assertTrue(As._instructions_for('test_bot', 'default').startswith("Copy wording."))
        self.assertEqual(As._tools_for('test_bot', self.TOOLS), [{'name': 'list_things'}])
        self.assertFalse(As._tool_allowed('test_bot', 'create_thing'))
        # Another assistant is not touched by it.
        self.assertEqual(As._instructions_for('test_timer', 'default'), 'default')
        # Somebody who is not an administrator cannot name a copy.
        user = new_test_user(self.env, login='pai_own_user', groups='base.group_user')
        self.assertEqual(As.with_user(user)._instructions_for('test_bot', 'default'), 'default')

    def test_a_copy_has_its_own_cost(self):
        copy = self.Agent.browse(self.Agent.ui_new(self.agent.id, "Trial", '')['id'])
        self.assertEqual(self.agent._usage_tag(), ('other', 'test_bot'))
        self.assertEqual(copy._usage_tag(), ('other', copy.key))
        self.assertNotEqual(copy.key, 'test_bot')

    def test_chats_are_kept_apart(self):
        copy = self.Agent.browse(self.Agent.ui_new(self.agent.id, "Trial", '')['id'])
        copy._keep_chat(41)
        self.assertIn(('id', 'in', [41]), copy._chat_domain())
        self.assertIn(('id', 'not in', [41]), self.agent._chat_domain())
        # A built-in agent's chats are not written down: they are all the rest.
        self.agent._keep_chat(42)
        self.assertIn(('id', 'not in', [41]), self.agent._chat_domain())

    def test_only_a_chat_agent_can_be_copied(self):
        with self.assertRaises(UserError):
            self.Agent.ui_new(self.timer.id, "Timer two", '')
        with self.assertRaises(UserError):
            self.Agent.ui_new(self.agent.id, "   ", '')

    def test_delete_only_what_was_made_here(self):
        copy = self.Agent.ui_new(self.agent.id, "Trial", '', True)
        self.Agent.browse(copy['id'])._keep_chat(41)
        with self.assertRaises(UserError):
            self.Agent.ui_delete(self.agent.id)
        self.assertTrue(self.Agent.ui_delete(copy['id']))
        self.assertFalse(self.Agent.browse(copy['id']).exists())
        self.assertFalse(self.env['piodoo.ai.agent.chat'].search([('chat_id', '=', 41)]))
        self.assertTrue(self.agent.exists())

    def test_pause_and_resume(self):
        out = self.Agent.ui_pause(self.agent.id, True)
        self.assertTrue(out['paused'])
        self.assertEqual(out['paused_by'], self.env.user.name)
        self.assertIn('Tester is paused', self.Agent._stopped('test_bot'))
        self.assertTrue(self.Agent.ui_home()['agents'][0]['paused'])
        # Another agent carries on.
        self.assertEqual(self.Agent._stopped('test_timer'), '')
        out = self.Agent.ui_pause(self.agent.id, False)
        self.assertFalse(out['paused'])
        self.assertFalse(out['paused_at'])
        self.assertEqual(self.Agent._stopped('test_bot'), '')

    def test_pausing_a_copy_leaves_the_original(self):
        copy = self.Agent.ui_new(self.agent.id, "Trial", '')
        out = self.Agent.ui_pause(copy['id'], True)
        self.assertIn('Tester', out['pause_note'])
        self.assertIn('Trial is paused', self._as(copy)._stopped('test_bot'))
        self.assertEqual(self.Agent._stopped('test_bot'), '')
        # And the other way round: the copy still answers while the original is paused.
        self.Agent.ui_pause(copy['id'], False)
        self.Agent.ui_pause(self.agent.id, True)
        self.assertEqual(self._as(copy)._stopped('test_bot'), '')
        # A copy made from a paused agent starts running.
        self.assertFalse(self.Agent.ui_new(self.agent.id, "Second", '', True)['paused'])

    def test_for_admins_only(self):
        copy = self.Agent.ui_new(self.agent.id, "Trial", '')
        Agent = self.Agent.with_user(new_test_user(self.env, login='pai_own_user2', groups='base.group_user'))
        with self.assertRaises(AccessError):
            Agent.ui_new(self.agent.id, "Sneaky", '')
        with self.assertRaises(AccessError):
            Agent.ui_delete(copy['id'])
        with self.assertRaises(AccessError):
            Agent.ui_pause(self.agent.id, True)


@tagged('post_install', '-at_install')
class TestOwnAgentChats(TransactionCase):
    """A copy of each Sidekick, chatted with for real, where that Sidekick is
    installed. The AI service is never called: its answer is made up here."""

    def setUp(self):
        super().setUp()
        self.Agent = self.env['piodoo.ai.agent']
        self.sent = []

    def _post(self, *args, **kwargs):
        self.sent.append(kwargs.get('json') or {})
        return Answer()

    def _copy_of(self, key, skill):
        base = self.Agent.search([('key', '=', key)])
        copy = self.Agent.ui_new(base.id, "Trial", '')
        self.Agent.ui_save(copy['id'], "You are the trial copy.")
        self.Agent.ui_set_skill(copy['id'], skill, False)
        return base, self.Agent.browse(copy['id'])

    def _system(self, payload):
        system = payload['system']
        return system if isinstance(system, str) else system[0]['text']

    def _check(self, base, copy, gone_tool, post_path):
        with patch(post_path, self._post):
            mine = self.Agent.ui_ask(copy.id, False, "Hello copy")
            self.assertFalse(mine.get('error'), mine)
            theirs = self.Agent.ui_ask(base.id, False, "Hello original")
            self.assertFalse(theirs.get('error'), theirs)
            # Carrying on in the copy's chat is still the copy.
            self.Agent.ui_ask(copy.id, mine['id'], "And again")
            # Paused, the agent says so and the AI service is not called.
            calls = len(self.sent)
            self.Agent.ui_pause(base.id, True)
            said = self.Agent.ui_ask(base.id, theirs['id'], "Still there?")
            text = said.get('error') or said['messages'][-1]['text']
            self.assertIn('is paused', text)
            self.assertEqual(len(self.sent), calls)
            self.Agent.ui_pause(base.id, False)
        first, second, third = self.sent[0], self.sent[1], self.sent[-1]
        self.assertTrue(self._system(first).startswith("You are the trial copy."))
        self.assertNotIn(gone_tool, [tool['name'] for tool in first['tools']])
        self.assertFalse(self._system(second).startswith("You are the trial copy."))
        self.assertIn(gone_tool, [tool['name'] for tool in second['tools']])
        self.assertTrue(self._system(third).startswith("You are the trial copy."))
        # Each list shows only its own chat.
        self.assertEqual([row['id'] for row in self.Agent.ui_chats(copy.id)], [mine['id']])
        self.assertNotIn(mine['id'], [row['id'] for row in self.Agent.ui_chats(base.id)])
        self.assertIn(theirs['id'], [row['id'] for row in self.Agent.ui_chats(base.id)])
        self.assertFalse(self.Agent.ui_chat(base.id, mine['id']))
        self.assertFalse(self.Agent.ui_chat(copy.id, theirs['id']))
        self.assertTrue(self.Agent.ui_chat(copy.id, mine['id']))
        # What the copy cost is its own, where billing is installed.
        if self.env.get('comm.billing.event') is not None:
            self.assertEqual(copy._usage()['runs'], 2)
            self.assertEqual(base._usage()['runs'], 1)
            self.Agent.ui_delete(copy.id)
            self.assertEqual(base._usage()['runs'], 3)

    def test_contact_centre_sidekick(self):
        if self.env.get('contact.centre.ai.chat') is None:
            self.skipTest("The Contact Centre Sidekick is not installed.")
        self.env['ir.config_parameter'].set_param('whatsapp.anthropic_api_key', 'test-key')
        self.env.user.groups_id |= self.env.ref('contact_centre.group_contact_centre_manager')
        base, copy = self._copy_of('cc_sidekick', 'campaigns')
        self._check(base, copy, 'create_campaign',
                    'odoo.addons.contact_centre_ai_ops.models.contact_centre_ai_chat.requests.post')

    def test_chat2work_sidekick(self):
        if self.env.get('chat2work.sidekick.chat') is None:
            self.skipTest("The Chat2Work Sidekick is not installed.")
        self.env.user.groups_id |= self.env.ref('chat2work.group_agent')
        base, copy = self._copy_of('c2w_sidekick', 'bookings')
        path = 'odoo.addons.chat2work_workspace.models.chat2work_sidekick'
        with patch(path + '._api_key', lambda env: 'test-key'):
            self._check(base, copy, 'list_bookings', path + '.requests.post')


@tagged('post_install', '-at_install')
class TestFlowAgents(TransactionCase):
    """An agent a flow step can pick, with a made-up one in place of the real engine."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Agent = cls.env['piodoo.ai.agent']
        cls.agent = cls.Agent.create({'key': 'test_flow', 'name': 'Front desk', 'works_in': 'Flows'})
        cls.chat = cls.Agent.create({'key': 'test_bot', 'name': 'Tester'})
        spec = {'addon': 'web', 'path': 'x', 'prompt': 'PROMPT', 'llm': 'LLM', 'llm_param': False,
                'usage': (False, 'test_flow'), 'chat': False, 'pick': True}
        extra = {'skills': [('library', "Library", 'reads', "Looks things up.", [tabs.LIBRARY_TOOL])],
                 'asks_first': False, 'library': False, 'crons': [], 'places': ["Flows"], 'who': "Customers"}
        fake = types.SimpleNamespace(PROMPT=BUILT_IN, LLM='claude-haiku-4-5')
        for target in (
                patch.dict(mod.FEATURES, {'test_flow': spec, 'test_bot': dict(spec, chat='cc', pick=False)}),
                patch.dict(tabs.TABS, {'test_flow': extra}),
                patch.object(type(cls.Agent), '_installed_addons', lambda self: {'web'}),
                patch.object(type(cls.Agent), '_feature_module', lambda self: fake)):
            target.start()
            cls.addClassCleanup(target.stop)

    def test_no_agent_picked_is_as_before(self):
        self.assertIsNone(self.Agent._for_step(7))
        self.assertEqual(self.Agent._step_picks([7]), {})

    def test_a_picked_agent_runs_the_step(self):
        self.Agent._pick_for_step(7, self.agent.id)
        self.assertEqual(self.Agent._step_picks([7, 8]), {7: self.agent.id})
        told = self.Agent._for_step(7)
        self.assertEqual(told['wording'], BUILT_IN)
        self.assertEqual(told['model'], 'claude-haiku-4-5')
        self.assertTrue(told['library'])
        self.assertIsNone(told['only'])
        self.assertEqual(told['feature'], 'test_flow')
        self.assertEqual(told['stopped'], '')
        # What is set on the agent reaches the step.
        self.Agent.ui_save(self.agent.id, "Greet first.")
        self.Agent.ui_set_skill(self.agent.id, 'library', False)
        told = self.Agent._for_step(7)
        self.assertEqual(told['wording'], "Greet first.")
        self.assertFalse(told['library'])
        self.Agent.ui_pause(self.agent.id, True)
        self.assertIn('paused', self.Agent._for_step(7)['stopped'])
        # Taking the pick away puts the step back on its own instructions.
        self.Agent._pick_for_step(7, False)
        self.assertIsNone(self.Agent._for_step(7))

    def test_a_copy_can_be_picked_and_has_its_own_cost(self):
        copy = self.Agent.ui_new(self.agent.id, "Night desk", '', True)
        self.assertEqual(copy['status'], 'live')
        self.assertEqual(copy['works'], ['Flows'])
        self.assertTrue(copy['pick'])
        self.assertIn('Night desk', [row['name'] for row in self.Agent._flow_agents()])
        self.Agent._pick_for_step(7, self.agent.id)
        self.Agent._pick_for_step(7, copy['id'])       # a step is answered by one agent
        told = self.Agent._for_step(7)
        self.assertEqual(told['name'], 'Night desk')
        self.assertEqual(told['feature'], self.Agent.browse(copy['id']).key)
        # A copied flow keeps its picks; a deleted step is forgotten.
        self.Agent._copy_step_picks({7: 70, 9: 90})
        self.assertEqual(self.Agent._step_picks([70, 90]), {70: copy['id']})
        self.Agent._forget_steps([7])
        self.assertIsNone(self.Agent._for_step(7))
        # Deleting the agent puts its steps back on their own instructions.
        self.Agent.ui_delete(copy['id'])
        self.assertIsNone(self.Agent._for_step(70))

    def test_only_a_flow_agent_can_be_picked(self):
        with self.assertRaises(UserError):
            self.Agent._pick_for_step(7, self.chat.id)
        self.assertEqual([row['name'] for row in self.Agent._flow_agents()], ['Front desk'])
        home = self.Agent.ui_home()
        self.assertEqual({base['name']: base['pick'] for base in home['bases']}, {'Front desk': True, 'Tester': False})


@tagged('post_install', '-at_install')
class TestFlowStepWithAgent(TransactionCase):
    """A real "AI reply" step answered by the Customer assistant, where the
    flow engine is installed. The AI service is never called."""

    def setUp(self):
        super().setUp()
        if self.env.get('comm.chatbot.llm') is None:
            self.skipTest("The flow engine is not installed.")
        self.Agent = self.env['piodoo.ai.agent']
        self.agent = self.Agent.search([('key', '=', 'flow_assistant')])
        channel = self.env.ref('comm_chatbot.channel_whatsapp')
        self.bot = self.env['comm.bot'].create({
            'name': 'Agent test', 'engine_mode': 'shadow', 'channel_ids': [(6, 0, channel.ids)],
            'default_language': 'en_US'})
        Step = self.env['comm.bot.step']
        self.after = Step.create({'bot_id': self.bot.id, 'name': 'after', 'kind': 'end', 'end_outcome': 'done'})
        self.step = Step.create({'bot_id': self.bot.id, 'name': 'answer', 'kind': 'llm',
                                 'llm_system_prompt': 'Own instructions.', 'llm_content_filter': 'none',
                                 'next_step_id': self.after.id})
        partner = self.env['res.partner'].create({'name': 'Test Contact', 'mobile': '27830000000'})
        self.conversation = self.env['comm.conversation'].create({
            'partner_id': partner.id, 'bot_id': self.bot.id, 'primary_channel_id': channel.id})
        self.seen = []

    def _run(self):
        from odoo.addons.comm_chatbot.models.runtime import llm_client
        Llm = self.env['comm.chatbot.llm']

        def loop(inner, step, model, api_key, system_prompt, messages, tools, conversation, interaction):
            self.seen.append({'model': model, 'system': system_prompt,
                              'tools': [tool['name'] for tool in tools],
                              'agent': inner.env.context.get('comm_chatbot_agent')})
            raise llm_client.LlmLimitExceeded('stopped by the test')

        with patch.object(llm_client, '_ANTHROPIC_AVAILABLE', True), \
                patch.object(type(Llm), '_get_api_key', lambda inner: 'test-key'), \
                patch.object(type(Llm), '_call_model_loop', loop):
            return Llm._run_llm_step(self.step, self.conversation, None)

    def test_step_runs_as_the_picked_agent(self):
        self._run()
        self.assertTrue(self.seen[0]['system'].startswith('Own instructions.'))
        self.assertIsNone(self.seen[0]['agent'])
        # The builder picks the agent, and the step then runs on what the agent is told.
        Flows = self.env.get('sediba.flows')
        if Flows is not None:
            self.assertIn('Customer assistant', [row['name'] for row in Flows.load(self.bot.id)['ai_agents']])
            out = Flows.save_step(self.step.id, {'llm_agent_id': self.agent.id})
            self.assertEqual([s['llm_agent_id'] for s in out['steps'] if s['id'] == self.step.id], [self.agent.id])
        else:
            self.Agent._pick_for_step(self.step.id, self.agent.id)
        self.Agent.ui_save(self.agent.id, "You are the front desk.")
        self._run()
        seen = self.seen[1]
        self.assertTrue(seen['system'].startswith("You are the front desk."))
        self.assertNotIn('Own instructions.', seen['system'])
        self.assertIn('Safety rules', seen['system'])
        self.assertEqual(seen['model'], 'claude-haiku-4-5')
        self.assertEqual(seen['agent']['feature'], 'flow_assistant')
        if self.env.get('sediba.assistant') is not None:
            self.assertIn('look_up_reference', seen['tools'])
        self.assertEqual(self.Agent.ui_agent(self.agent.id)['steps'], [{'flow': 'Agent test', 'step': 'answer'}])
        # Paused, the step is not run at all and the flow carries on.
        self.Agent.ui_pause(self.agent.id, True)
        self.assertEqual(self._run(), self.after)
        self.assertEqual(len(self.seen), 2)
        # A copied flow keeps the pick; deleting the step forgets it.
        if Flows is not None:
            new = self.env['comm.bot'].browse(Flows.duplicate_flow(self.bot.id))
            copied = new.step_ids.filtered(lambda s: s.kind == 'llm')
            self.assertEqual(self.Agent._step_picks(copied.ids), {copied.id: self.agent.id})
            Flows.delete_step(self.step.id)
            self.assertEqual(self.Agent._step_picks([self.step.id]), {})
