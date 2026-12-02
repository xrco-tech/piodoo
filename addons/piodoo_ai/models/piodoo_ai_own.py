# -*- coding: utf-8 -*-
"""Agents made on the screen: "New agent" and "Duplicate".

Every assistant's tools live in code, so an agent made here runs on one of
the built-in assistants people chat with. It has that assistant's skills and
its own wording, switches, model, limits, chats and cost. It is met only in
the chat on the AI Agents screen, so the built-in one is never touched.
"""
import uuid

from odoo import _, api, models
from odoo.exceptions import UserError

NAME_CHARS = 60
DESCRIPTION_CHARS = 300
COLORS = ['#0369a1', '#166534', '#9a3412', '#6d28d9', '#a21caf', '#374151']
# What "Duplicate" takes over from the agent it copies.
COPIED = ['instructions', 'skills_off', 'knowledge', 'library_only', 'model_name', 'monthly_cap', 'answer_cap']


class PiodooAiAgentOwn(models.Model):
    _inherit = 'piodoo.ai.agent'

    @api.model
    def ui_new(self, source_id, name, description='', copy=False):
        """Make an agent that runs on `source` (or on what `source` runs on).
        With `copy` it starts with everything set on `source`; without, as built."""
        source = self._own(source_id)
        base = source._base()
        if not base or not base._spec()['chat']:
            raise UserError(_("%s runs by itself on a timer, so a copy of it would never run. "
                              "Only an agent people chat with can be copied.", source.name))
        name = (name or '').strip()[:NAME_CHARS]
        if not name:
            raise UserError(_("Give the agent a name."))
        made = self.sudo().search_count([('base_key', '!=', False)])
        vals = {
            'key': 'own_%s' % uuid.uuid4().hex[:12],
            'base_key': base.key,
            'name': name,
            'description': (description or '').strip()[:DESCRIPTION_CHARS] or source.description,
            'color': COLORS[made % len(COLORS)],
            'works_in': _("AI Agents"),
            'fixed_note': base.fixed_note,
            'status': 'test',
        }
        if copy:
            vals.update({field: source[field] for field in COPIED})
        agent = self.sudo().create(vals)
        if (agent.instructions or '').strip():
            self.env['piodoo.ai.agent.version'].create({
                'agent_id': agent.id, 'instructions': agent.instructions.strip()})
        return self.ui_agent(agent.id)

    @api.model
    def ui_delete(self, agent_id):
        """Remove an agent made on the screen. Its chats stay, with the agent
        it ran on, and so does what it cost."""
        agent = self._own(agent_id)
        if not agent.base_key:
            raise UserError(_("%s is built in and cannot be deleted.", agent.name))
        Event = self.env.get('comm.billing.event')
        if Event is not None:
            source, feature = agent._usage_tag()
            Event.sudo().search([('source', '=', source), ('feature', '=', feature)]).write(
                {'feature': agent._spec()['usage'][1]})
        agent.sudo().unlink()
        return True
