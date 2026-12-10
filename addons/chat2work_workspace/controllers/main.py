# -*- coding: utf-8 -*-
from odoo import http
from odoo.http import request


class Chat2workWorkspaceVoice(http.Controller):

    @http.route('/chat2work/voice/<int:message_id>', type='http', auth='user', methods=['GET'], readonly=True)
    def voice_note(self, message_id, **kwargs):
        """The audio of a voice note, received or sent, for an agent to play in the
        workspace. Anyone else is refused; nothing but a voice note is served."""
        message = request.env['chat2work.workspace']._voice_note(message_id, sent=True)
        attachment = message.media_attachment_id.sudo()
        if not attachment:
            raise request.not_found()
        stream = request.env['ir.binary']._get_stream_from(attachment, 'raw')
        response = stream.get_response(as_attachment=False)
        response.headers['Cache-Control'] = 'private, max-age=3600'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response
