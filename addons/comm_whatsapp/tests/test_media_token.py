# -*- coding: utf-8 -*-
"""Media sent to a number is fetched with that number's own token."""
from unittest.mock import MagicMock, patch

from odoo import fields
from odoo.tests import common, tagged


def answer(status=200, payload=None, content=b''):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload or {}
    response.content = content
    response.text = ''
    return response


@tagged('post_install', '-at_install')
class TestMediaToken(common.TransactionCase):

    def setUp(self):
        super().setUp()
        self.env['ir.config_parameter'].sudo().set_param('comm_whatsapp.access_token', 'old-settings-token')
        self.env['comm.whatsapp.account'].sudo().create({
            'name': 'Media', 'phone_number_id': '555000111', 'phone_number': '27820000111',
            'access_token': 'account-token'})
        self.message = self.env['whatsapp.message'].sudo().create({
            'message_id': 'wamid.media1', 'is_incoming': True, 'message_type': 'audio',
            'phone_number_id': '555000111', 'wa_id': '27820000222', 'media_id': 'M1',
            'message_timestamp': fields.Datetime.now()})

    def test_account_token_is_used(self):
        replies = [answer(payload={'url': 'https://example.invalid/file', 'mime_type': 'audio/ogg'}),
                   answer(content=b'OggS-audio')]
        with patch('requests.get', side_effect=replies) as get:
            attachment = self.message._download_and_store_media('M1', 'audio')
        self.assertTrue(attachment)
        self.assertEqual(attachment.raw, b'OggS-audio')
        for call in get.call_args_list:
            self.assertEqual(call.kwargs['headers']['Authorization'], 'Bearer account-token')

    def test_settings_token_when_the_account_has_none(self):
        self.message.account_id.sudo().access_token = False
        with patch('requests.get', return_value=answer(status=401)) as get:
            self.assertFalse(self.message._download_and_store_media('M1', 'audio'))
        self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'Bearer old-settings-token')
