# -*- coding: utf-8 -*-
"""Agents an "AI reply" step of an Interaction Flow can pick.

The flow engine asks `_for_step(step id)`. With no agent picked it gets
None and the step runs on its own instructions, as before. With one picked
it gets the agent's wording, model, Library switches and whether it is
stopped, so those are set once here and shared by every step that picks it.

Which step picked which agent is kept here, not on the step, so the engine
needs no change to its tables and runs the same without this app.
"""
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .piodoo_ai_tabs import LIBRARY_TOOL

_logger = logging.getLogger(__name__)


class PiodooAiAgentStep(models.Model):
    _name = 'piodoo.ai.agent.step'
    _description = 'Flow Step Answered by an Agent'

    agent_id = fields.Many2one('piodoo.ai.agent', required=True, ondelete='cascade', index=True)
    step_id = fields.Integer(required=True, index=True)

    _sql_constraints = [('step_unique', 'unique(step_id)', 'A step is answered by one agent.')]


class PiodooAiAgentFlow(models.Model):
    _inherit = 'piodoo.ai.agent'

    def _pickable(self):
        """A flow step may pick this agent."""
        self.ensure_one()
        spec = self._spec()
        return bool(spec and spec.get('pick'))

    # ── What the flow engine asks ────────────────────────────────────────────

    def _why_stopped(self):
        self.ensure_one()
        if self.paused:
            return _("%s is paused.", self.name)
        if self._cap_reached():
            return _("%s has reached its spending limit for this month.", self.name)
        return ''

    def _flow_wording(self):
        self.ensure_one()
        text = (self.instructions or '').strip() or self._built_in()
        if self.library_only and LIBRARY_TOOL not in self._off_tools():
            text += ("\n\nFor facts about the company, its rules, prices or how things are done, answer only "
                     "from the %s look-up. If it is not there, say you do not know." % LIBRARY_TOOL)
        return text

    @api.model
    def _for_step(self, step_id):
        """What the agent picked for this step says about how to run it, or
        None when no agent is picked. Never raises: a problem here must not
        stop the flow, so the step then runs on its own instructions."""
        try:
            agent = self.env['piodoo.ai.agent.step'].sudo().search(
                [('step_id', '=', int(step_id))], limit=1).agent_id
            if not agent or not agent._pickable():
                return None
            chosen = agent._knowledge()
            return {
                'id': agent.id,
                'name': agent.name,
                'stopped': agent._why_stopped(),
                'wording': agent._flow_wording(),
                'model': agent._model_name(),
                'library': LIBRARY_TOOL not in agent._off_tools(),
                'only': chosen if chosen['docs'] or chosen['topics'] else None,
                'feature': agent._usage_tag()[1],
            }
        except Exception:  # noqa: BLE001
            _logger.exception("piodoo_ai: could not read the agent of flow step %s", step_id)
            return None

    # ── What the flow builder asks ───────────────────────────────────────────
    # People who build flows are not administrators, so these read and keep
    # only the pick itself, with the builder's own right to change the step.

    @api.model
    def _flow_agents(self):
        """The agents a step can pick, for the builder's list."""
        agents = self.sudo().search([])._visible().filtered(lambda a: a._pickable())
        return [{'id': agent.id, 'name': agent.name, 'paused': agent.paused} for agent in agents]

    @api.model
    def _step_picks(self, step_ids):
        """{step id: agent id} for the steps that picked one."""
        links = self.env['piodoo.ai.agent.step'].sudo().search([('step_id', 'in', list(step_ids))])
        return {link.step_id: link.agent_id.id for link in links}

    @api.model
    def _pick_for_step(self, step_id, agent_id):
        """Have this agent answer the step, or nobody (the step's own instructions)."""
        Step = self.env.get('comm.bot.step')
        if Step is not None:
            Step.browse(int(step_id)).check_access('write')
        Link = self.env['piodoo.ai.agent.step'].sudo()
        link = Link.search([('step_id', '=', int(step_id))])
        if not agent_id:
            link.unlink()
            return
        agent = self.sudo().browse(int(agent_id)).exists()
        if not agent or not agent._pickable():
            raise UserError(_("That agent cannot answer a flow step."))
        if link:
            link.agent_id = agent
        else:
            Link.create({'agent_id': agent.id, 'step_id': int(step_id)})

    @api.model
    def _copy_step_picks(self, moved):
        """A flow was copied: `moved` is {old step id: new step id}."""
        Link = self.env['piodoo.ai.agent.step'].sudo()
        for link in Link.search([('step_id', 'in', list(moved))]):
            Link.create({'agent_id': link.agent_id.id, 'step_id': moved[link.step_id]})

    @api.model
    def _forget_steps(self, step_ids):
        self.env['piodoo.ai.agent.step'].sudo().search([('step_id', 'in', list(step_ids))]).unlink()

    # ── What the screen is given ─────────────────────────────────────────────

    def _steps(self):
        """The flow steps that picked this agent and still exist."""
        Step = self.env.get('comm.bot.step')
        if Step is None:
            return []
        ids = self.env['piodoo.ai.agent.step'].sudo().search([('agent_id', 'in', self.ids)]).mapped('step_id')
        return [{'flow': step.bot_id.name or '', 'step': step.name or ''}
                for step in Step.sudo().browse(ids).exists()]

    def _card(self):
        card = super()._card()
        pick = self._pickable()
        card.update({'pick': pick, 'can_copy': bool(card['chat'] or pick),
                     'uses': len(self._steps()) if pick else 0})
        return card

    @api.model
    def ui_home(self):
        home = super().ui_home()
        home['bases'] = [{'id': card['id'], 'name': card['name'], 'pick': card['pick']}
                         for card in home['agents'] if card['can_copy'] and not card['own']]
        return home

    @api.model
    def ui_agent(self, agent_id):
        result = super().ui_agent(agent_id)
        result['steps'] = self.browse(result['id'])._steps() if result['pick'] else []
        return result
