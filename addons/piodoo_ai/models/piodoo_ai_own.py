# -*- coding: utf-8 -*-
"""Agents made on the screen: "New agent" and "Duplicate".

Every assistant's tools live in code, so an agent made here runs on one of
the built-in assistants people chat with. It has that assistant's skills and
its own wording, switches, model, limits, chats and cost. It is met only in
the chat on the AI Agents screen, so the built-in one is never touched.
"""
import uuid

from odoo import _, api, fields, models
from odoo.exceptions import UserError

NAME_CHARS = 60
DESCRIPTION_CHARS = 300
COLORS = ['#0369a1', '#166534', '#9a3412', '#6d28d9', '#a21caf', '#374151']
# What "Duplicate" takes over from the agent it copies.
COPIED = ['instructions', 'skills_off', 'knowledge', 'library_only', 'model_name', 'monthly_cap', 'answer_cap']

# What pausing each built-in agent means for the people who use it.
PAUSED = {
    'cc_sidekick': "Anyone who messages it is told that it is paused. Nothing else in Contact Centre changes.",
    'c2w_sidekick': "Anyone who messages it is told that it is paused. Nothing else in Chat2Work changes.",
    'reply_helper': "Conversations get no new summary or suggested reply until it is resumed.",
    'call_notes': "Recordings are still typed out. A call typed out while it is paused gets no summary, mood or "
                  "outcome, and does not get them later either.",
    'cv_reader': "Uploaded CVs wait and are read once it is resumed.",
    'job_sorter': "New job posts stay without an occupation until it is resumed.",
    'flow_assistant': "Flow steps that use it take the step's fallback route, or carry on to the next step, "
                      "without an AI answer.",
}


class PiodooAiAgentOwn(models.Model):
    _inherit = 'piodoo.ai.agent'

    paused = fields.Boolean(help='Switched off by an administrator until it is resumed.')
    paused_by_id = fields.Many2one('res.users', readonly=True)
    paused_at = fields.Datetime(readonly=True)

    # ── Pause ────────────────────────────────────────────────────────────────

    @api.model
    def _stopped(self, key):
        """A paused agent does not run, whatever its limits say."""
        try:
            agent = self._by_key(key)
            if agent.paused:
                return _("%s is paused. An administrator can resume it in AI Agents.", agent.name)
        except Exception:  # noqa: BLE001
            return ''
        return super()._stopped(key)

    def _pause_note(self):
        self.ensure_one()
        if self.base_key and self._spec()['chat']:
            return _("Only this copy stops. %s carries on as before.", self._base().name)
        return PAUSED.get(self.base_key or self.key) or _("It does not run until it is resumed.")

    def _card(self):
        card = super()._card()
        card.update({
            'paused': self.paused,
            'paused_by': self.paused_by_id.name or '',
            'paused_at': fields.Datetime.to_string(self.paused_at) if self.paused_at else False,
            'pause_note': self._pause_note(),
        })
        return card

    @api.model
    def ui_pause(self, agent_id, on):
        """Pause the agent, or resume it. It takes effect from its next run."""
        agent = self._own(agent_id)
        on = bool(on)
        if agent.paused != on:
            agent.sudo().write({'paused': on, 'paused_by_id': self.env.uid if on else False,
                                'paused_at': fields.Datetime.now() if on else False})
        return self.ui_agent(agent.id)

    # ── New agent, Duplicate, Delete ─────────────────────────────────────────

    @api.model
    def ui_new(self, source_id, name, description='', copy=False):
        """Make an agent that runs on `source` (or on what `source` runs on).
        With `copy` it starts with everything set on `source`; without, as built."""
        source = self._own(source_id)
        base = source._base()
        chat = bool(base) and bool(base._spec()['chat'])
        if not base or not (chat or base._pickable()):
            raise UserError(_("%s runs by itself on a timer, so a copy of it would never run. Only an agent "
                              "people chat with, or one a flow step can pick, can be copied.", source.name))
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
            # A copy of a chat agent is met here only. One a flow can pick works where the flows are.
            'works_in': _("AI Agents") if chat else base.works_in,
            'runs_note': base.runs_note,
            'fixed_note': base.fixed_note,
            'status': 'test' if chat else 'live',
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
            Event.sudo().search(agent._usage_where()).write({'feature': agent._spec()['usage'][1]})
        agent.sudo().unlink()
        return True
