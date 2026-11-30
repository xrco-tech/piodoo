# -*- coding: utf-8 -*-
import json

from odoo import fields, models

# Parts of a WhatsApp form that hold no answer of their own.
# ('screen' is where a button leads, not a part.)
_NOT_FIELDS = ('Form', 'Footer', 'If', 'Switch', 'NavigationList', 'screen')


class CommBotStep(models.Model):
    _inherit = 'comm.bot.step'

    whatsapp_flow_id = fields.Many2one(
        'whatsapp.flow', string='WhatsApp form', ondelete='set null',
        help='For a Form step: the WhatsApp form the step opens. Only a form '
             'that is published on WhatsApp can be sent.')


class WhatsappFlow(models.Model):
    _inherit = 'whatsapp.flow'

    def _bot_definition(self):
        self.ensure_one()
        try:
            definition = json.loads(self.flow_json or '{}')
        except ValueError:
            return {}
        return definition if isinstance(definition, dict) else {}

    def _bot_first_screen(self):
        """The screen the form opens on."""
        screens = self._bot_definition().get('screens') or []
        first = screens[0].get('id') if screens and isinstance(screens[0], dict) else ''
        return first or self.first_page_id or ''

    def _bot_fields(self):
        """The names the answers come back under: what the form's last
        button sends, else the names of its fields."""
        sent, named = [], []

        def walk(node):
            if isinstance(node, list):
                for child in node:
                    walk(child)
                return
            if not isinstance(node, dict):
                return
            action = node.get('on-click-action')
            if isinstance(action, dict) and action.get('name') == 'complete':
                sent.extend(k for k in (action.get('payload') or {}) if k not in sent)
            if node.get('name') and node.get('type') and node['type'] not in _NOT_FIELDS \
                    and node['name'] not in named:
                named.append(node['name'])
            for value in node.values():
                walk(value)

        walk(self._bot_definition().get('screens') or [])
        return sent or named

    def _bot_form(self):
        """This form as the flow engine knows a form."""
        self.ensure_one()
        return {
            'id': self.id,
            'name': self.name,
            'ready': bool(self.status == 'PUBLISHED' and self.flow_id_meta),
            'fields': self._bot_fields(),
        }
