# -*- coding: utf-8 -*-
"""The Voice channel, once a flow can answer the line.

Replaces the foundation's adapter: what a step says is kept as the words the
caller hears, and connecting a flow to a line now means the flow answers the
calls that come in on it.
"""
import base64

from odoo.exceptions import UserError
from odoo.addons.comm_chatbot.models.runtime import adapter_registry
from odoo.addons.comm_chatbot_voip.models.adapter import VoipAdapter

from .comm_voip_prompt import LANGUAGES, VoiceError, lang_code


class CallMenuAdapter(VoipAdapter):

    # ── What a step sounds like ──────────────────────────────────────────

    def spoken_text(self, env, step, body, options):
        """The words read out for a step. The engine gives a menu as its
        text with a numbered list under it; on a call each choice is read as
        "<choice>: press <key>." A step with its own wording for Voice is
        read as written, so the keys can be said any way the author likes."""
        body = body or ''
        numbered = [o for o in (options or []) if o.get('numeric_key')]
        if not numbered:
            return body.strip()
        listed = '\n'.join('%s. %s' % (o['numeric_key'], o['label']) for o in numbered)
        if body.endswith(listed):
            body = body[:-len(listed)]
        body = body.strip()
        channel = env['comm.channel'].get_by_code('voip')
        own_wording = step and step.channel_override_ids.filtered(
            lambda o: o.channel_id == channel and o.body_override)
        if own_wording:
            return body
        press = LANGUAGES[lang_code(step.bot_id.default_language if step else '')][3]
        return ' '.join(filter(None, [body] + [
            press % {'label': o['label'].rstrip('.'), 'key': o['numeric_key']}
            for o in numbered]))

    def send(self, env, interaction, payload):
        # Nothing goes out here: the exchange asks for the sounds of a turn.
        interaction.rendered_body = self.spoken_text(
            env, interaction.step_id, payload.get('body', ''), payload.get('options'))
        return {'status': 'sent'}

    def spoken(self, env, step, body, options):
        """For the builder: what the caller hears on this step."""
        Prompt = env['comm.voip.prompt']
        language = lang_code(step.bot_id.default_language)
        recording = Prompt._recording(step, language)
        return {
            'text': self.spoken_text(env, step, body, options),
            'language': LANGUAGES[language][0],
            'recording': recording.filename or '',
            'can_listen': bool(recording) or Prompt._enabled(),
        }

    def listen(self, env, step, text):
        """The sound of a step, as something a browser can play."""
        Prompt = env['comm.voip.prompt']
        language = lang_code(step.bot_id.default_language)
        prompt = Prompt._recording(step, language)
        if not prompt:
            if not Prompt._enabled():
                raise UserError(
                    "There is no computer voice yet: the speech key is not entered. "
                    "Add a recording to hear this step.")
            text = Prompt._clean(text)
            if not text:
                raise UserError("This step says nothing yet.")
            prompt = Prompt.sudo().search(
                [('key', '=', Prompt._text_key(text, language))], limit=1)
            if not prompt:
                # Made for the ear only: nothing is kept until a call needs it.
                try:
                    audio = Prompt._synthesize(text, language)
                except VoiceError as e:
                    raise UserError(str(e))
                return 'data:audio/wav;base64,' + base64.b64encode(audio).decode()
        return 'data:audio/wav;base64,' + prompt.audio.decode()

    def set_recording(self, env, step, filename, raw):
        env['comm.voip.prompt']._set_recording(
            step, step.bot_id.default_language, filename, raw)

    def remove_recording(self, env, step):
        env['comm.voip.prompt']._recording(
            step, lang_code(step.bot_id.default_language)).unlink()

    def voice_languages(self, env, bot):
        """The languages a call can be spoken in, and the flow's own."""
        return {'value': lang_code(bot.default_language),
                'choices': [{'code': code, 'name': v[0]} for code, v in LANGUAGES.items()]}

    def set_voice_language(self, env, bot, code):
        if code in LANGUAGES:
            bot.default_language = {'en': 'en_US', 'af': 'af_ZA', 'zu': 'zu_ZA'}[code]

    # ── What a flow is connected to ──────────────────────────────────────

    connect_noun = 'line'

    def connections(self, env, bot):
        account = bot.sudo().voip_account_id
        if not account:
            return [{'ok': False, 'text': 'No phone line is answered by this flow yet.'}]
        lines = [{'ok': True,
                  'text': 'Calls to %s are answered by this flow.' % (account.caller_id or account.name),
                  'name': account.name, 'address': account.caller_id or '',
                  'model': account._name, 'res_id': account.id, 'option_id': account.id},
                 {'ok': True, 'text': 'Answers %s.' % account._ivr_hours_text()}]
        if not env['comm.voip.prompt']._enabled():
            lines.append({'ok': False, 'text': 'No computer voice yet: the speech key is '
                          'not entered. Until then a caller hears only the steps that '
                          'have a recording.'})
        waiting = env['comm.voip.callback'].sudo().search_count(
            [('account_id', '=', account.id), ('state', '=', 'open')])
        if waiting:
            lines.append({'ok': False, 'text': '%s call back%s to make.' % (
                waiting, '' if waiting == 1 else 's'),
                'open_model': 'comm.voip.callback', 'open_label': 'Open the list'})
        return lines

    def connect_options(self, env, bot):
        options = []
        for account in env['comm.voip.account'].sudo().search([]):
            number = account.caller_id or account.name
            other = account.ivr_bot_ids - bot
            options.append({
                'id': account.id,
                'label': '%s  %s' % (account.caller_id or '(no number)', account.name),
                'name': account.name,
                'code': account.caller_id or '',
                'runs': other[:1].name or '',
                'ask_on': ('Calls to %s are answered by the flow "%s" today. '
                           % (number, other[:1].name) if other else
                           'Calls to %s ring the agents\' phones today. ' % number)
                          + 'From now on this flow answers them, even while it is a draft.',
                'ask_off': 'This flow will stop answering calls to %s. They will ring '
                           'the agents\' phones, as before.' % number,
                'connected': account == bot.sudo().voip_account_id,
            })
        return options

    def connect(self, env, bot, option_id, on):
        account = env['comm.voip.account'].sudo().browse(option_id).exists()
        if not account:
            return
        if on:
            # One flow answers a line.
            (account.ivr_bot_ids - bot).sudo().write({'voip_account_id': False})
            bot.sudo().voip_account_id = account
        elif bot.sudo().voip_account_id == account:
            bot.sudo().voip_account_id = False


adapter_registry.register_adapter('voip', CallMenuAdapter)
