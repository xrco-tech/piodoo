# -*- coding: utf-8 -*-

import logging
import re
from odoo import models, fields, api
from datetime import datetime
from markupsafe import Markup

_logger = logging.getLogger(__name__)


class WhatsAppMessage(models.Model):
    _name = 'whatsapp.message'
    _description = 'WhatsApp Message'
    _order = 'message_timestamp desc, id desc'
    _rec_name = 'message_id'

    # Message identifiers
    message_id = fields.Char(string='Message ID', required=True, index=True, readonly=True)
    # Not required: a sender who's adopted a WhatsApp username and gone
    # 30+ days quiet with this business number has phone fields
    # (including this one) omitted from the webhook entirely — bsuid
    # (below) is what's left in that case.
    wa_id = fields.Char(string='WhatsApp ID', index=True, readonly=True, help='WhatsApp ID of the sender')
    phone_number = fields.Char(string='Phone Number', readonly=True, help='Phone number of the sender')
    # Meta's business-scoped user ID (e.g. "US.13491208655302741918") —
    # rolling out alongside optional WhatsApp usernames. Phone number
    # stays authoritative for now (wa_id/phone_number above); this is
    # captured in parallel so a sender's identity isn't lost once
    # phone-number fields start getting omitted from webhooks for
    # users who've adopted a username and gone quiet for 30+ days.
    # See: https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids/
    bsuid = fields.Char(string='Business-Scoped User ID', index=True, readonly=True,
                        help="Meta's business-scoped user ID for the sender, when present in the webhook.")
    
    # Contact information
    contact_name = fields.Char(string='Contact Name', readonly=True, help='Name from contact profile')
    
    # Message content
    message_type = fields.Selection([
        ('text', 'Text'),
        ('image', 'Image'),
        ('video', 'Video'),
        ('audio', 'Audio'),
        ('document', 'Document'),
        ('location', 'Location'),
        ('contacts', 'Contacts'),
        ('interactive', 'Interactive'),
        ('button', 'Button'),
        ('template', 'Template'),
        ('sticker', 'Sticker'),
        ('reaction', 'Reaction'),
        ('unknown', 'Unknown'),
    ], string='Message Type', readonly=True, default='text', index=True)
    message_body = fields.Text(string='Message Body', readonly=True, help='Content of the message')
    raw_message_data = fields.Text(string='Raw Message Data', readonly=True, help='Complete raw message data as JSON')
    
    # Text message fields
    text_preview_url = fields.Boolean(string='Preview URL', readonly=True, help='Whether URL preview is enabled')
    
    # Media message fields (image, video, audio, document)
    media_id = fields.Char(string='Media ID', readonly=True, help='Media ID from WhatsApp')
    media_url = fields.Char(string='Media URL', readonly=True, help='URL to download media')
    media_mime_type = fields.Char(string='MIME Type', readonly=True, help='MIME type of media')
    media_sha256 = fields.Char(string='SHA256 Hash', readonly=True, help='SHA256 hash of media')
    media_size = fields.Integer(string='Media Size (bytes)', readonly=True, help='Size of media in bytes')
    media_attachment_id = fields.Many2one('ir.attachment', string='Media Attachment', readonly=True,
                                          help='Downloaded media stored as attachment')
    
    # Image/Video specific fields
    caption = fields.Text(string='Caption', readonly=True, help='Caption for image/video')
    image_width = fields.Integer(string='Image Width', readonly=True)
    image_height = fields.Integer(string='Image Height', readonly=True)
    
    # Document specific fields
    document_filename = fields.Char(string='Filename', readonly=True, help='Document filename')
    
    # Audio specific fields
    audio_voice = fields.Boolean(string='Voice Message', readonly=True, help='Whether audio is a voice message')
    
    # Location message fields
    location_latitude = fields.Float(string='Latitude', readonly=True, digits=(10, 7))
    location_longitude = fields.Float(string='Longitude', readonly=True, digits=(10, 7))
    location_name = fields.Char(string='Location Name', readonly=True)
    location_address = fields.Text(string='Location Address', readonly=True)
    
    # Contact message fields
    contact_data = fields.Text(string='Contact Data', readonly=True, help='JSON data for contacts')
    
    # Interactive message fields
    interactive_type = fields.Char(string='Interactive Type', readonly=True, help='Type of interactive message (button, list, etc.)')
    interactive_data = fields.Text(string='Interactive Data', readonly=True, help='JSON data for interactive message')
    
    # Template message fields
    template_name = fields.Char(string='Template Name', readonly=True)
    template_language = fields.Char(string='Template Language', readonly=True)
    template_params = fields.Text(string='Template Parameters', readonly=True, help='JSON parameters for template')
    
    # Context/Quoted message fields
    context_message_id = fields.Char(string='Context Message ID', readonly=True, 
                                    help='ID of the message being replied to/quoted')
    context_from = fields.Char(string='Context From', readonly=True, 
                              help='Sender of the quoted message')
    context_referred_product_id = fields.Char(string='Referred Product ID', readonly=True,
                                             help='Product ID if message is product-related')
    has_context = fields.Boolean(string='Is Reply/Quote', compute='_compute_has_context', store=True,
                                help='Whether this message is a reply to another message')
    
    # Reaction message fields
    reaction_message_id = fields.Char(string='Reaction Message ID', readonly=True,
                                     help='ID of the message being reacted to')
    reaction_emoji = fields.Char(string='Reaction Emoji', readonly=True, help='Emoji used in reaction')
    
    # Message status fields (from status webhooks)
    message_status = fields.Selection([
        ('sent', 'Sent'),
        ('delivered', 'Delivered'),
        ('read', 'Read'),
        ('failed', 'Failed'),
        ('deleted', 'Deleted'),
    ], string='Message Status', readonly=True, index=True, help='Current delivery status of the message')
    status_timestamp = fields.Datetime(string='Status Timestamp', readonly=True,
                                      help='Timestamp when status was last updated')
    status_recipient_id = fields.Char(string='Status Recipient ID', readonly=True,
                                     help='Recipient ID for status updates')
    status_error_code = fields.Integer(string='Error Code', readonly=True,
                                      help='Error code if message failed')
    status_error_title = fields.Char(string='Error Title', readonly=True, help='Error title if message failed')
    status_error_message = fields.Text(string='Error Message', readonly=True, help='Error message if message failed')
    
    status_error_details = fields.Text(string='Error Details', readonly=True,
                                       help="Meta's longer explanation of why the message failed")
    failure_reason = fields.Char(string='Why It Failed', compute='_compute_failure_reason',
                                 help='The reason this message was not delivered, in plain words')

    # Pricing information
    pricing_category = fields.Char(string='Pricing Category', readonly=True,
                                  help='Pricing category (e.g., business_initiated, user_initiated)')
    pricing_model = fields.Char(string='Pricing Model', readonly=True, help='Pricing model')
    
    # Preview field
    message_preview_html = fields.Html(string='Message Preview', compute='_compute_message_preview_html', sanitize=False)
    
    def _format_whatsapp_text(self, text):
        """
        Format WhatsApp text with styling markers to HTML.
        WhatsApp formatting:
        - *text* for bold
        - _text_ for italic
        - ~text~ for strikethrough
        - ```text``` for monospace
        - > text for blockquotes (at start of line)
        """
        if not text:
            return ''
        
        text = str(text)
        
        # Handle blockquotes first (lines starting with >)
        # Split by newlines, process each line
        lines = text.split('\n')
        formatted_lines = []
        for line in lines:
            stripped = line.lstrip()
            if stripped.startswith('>'):
                # Blockquote line - remove > and format
                quote_text = stripped[1:].strip()
                # Escape the quote text using Markup.escape() class method
                quote_text = Markup.escape(quote_text)
                formatted_lines.append(f'<div style="border-left: 3px solid #075E54; padding-left: 8px; margin: 4px 0; color: #666;">{quote_text}</div>')
            else:
                formatted_lines.append(line)
        text = '\n'.join(formatted_lines)
        
        # Escape HTML to prevent XSS using Markup.escape() class method
        text = Markup.escape(text)
        text = str(text)
        
        # Convert newlines to <br>
        text = text.replace('\n', '<br/>')
        
        # Handle monospace (```text```) - must be done before other formatting
        # Match triple backticks with content (non-greedy)
        text = re.sub(r'```([^`]+)```', r'<code style="background-color: rgba(0,0,0,0.1); padding: 2px 4px; border-radius: 3px; font-family: monospace; font-size: 0.9em;">\1</code>', text)
        
        # Handle strikethrough (~text~) - match tilde with content
        text = re.sub(r'~([^~\n]+)~', r'<span style="text-decoration: line-through;">\1</span>', text)
        
        # Handle bold (*text*) - must be done before italic to avoid conflicts
        # Match asterisk with content (not newlines to avoid breaking blockquotes)
        text = re.sub(r'\*([^*\n]+)\*', r'<strong>\1</strong>', text)
        
        # Handle italic (_text_) - match underscore with content
        text = re.sub(r'_([^_\n]+)_', r'<em>\1</em>', text)
        
        return Markup(text)
    
    @api.depends('message_body', 'message_type', 'is_incoming', 'message_timestamp', 
                 'location_name', 'location_address', 'document_filename', 'audio_voice',
                 'caption', 'template_name', 'reaction_emoji')
    def _compute_message_preview_html(self):
        """Compute HTML preview of the message using QWeb template"""
        for record in self:
            try:
                # Choose template based on message direction
                template_name = 'comm_whatsapp.whatsapp_message_preview_received' if record.is_incoming else 'comm_whatsapp.whatsapp_message_preview'
                
                # Format message body and caption with WhatsApp styling
                formatted_body = self._format_whatsapp_text(record.message_body or '')
                formatted_caption = self._format_whatsapp_text(record.caption or '')
                
                # Use ir.ui.view to render the template
                preview = self.env['ir.ui.view']._render_template(template_name, {
                    'message_body': formatted_body,
                    'message_body_raw': record.message_body or '',  # Keep raw for fallback
                    'message_type': record.message_type or 'text',
                    'is_incoming': record.is_incoming,
                    'message_timestamp': record.message_timestamp.strftime('%H:%M') if record.message_timestamp else '',
                    'location_name': record.location_name or '',
                    'location_address': record.location_address or '',
                    'document_filename': record.document_filename or '',
                    'audio_voice': record.audio_voice,
                    'caption': formatted_caption,
                    'caption_raw': record.caption or '',  # Keep raw for fallback
                    'template_name': record.template_name or '',
                    'reaction_emoji': record.reaction_emoji or '',
                })
                record.message_preview_html = preview.decode('utf-8') if isinstance(preview, bytes) else preview
            except Exception as e:
                _logger.warning(f"Error rendering message preview: {e}", exc_info=True)
                record.message_preview_html = f'<div>Error rendering preview: {str(e)}</div>'
    
    @api.depends('context_message_id')
    def _compute_has_context(self):
        """Compute whether message has context (is a reply/quote)"""
        for record in self:
            record.has_context = bool(record.context_message_id)

    def _download_and_store_media(self, media_id, media_type='image', filename=None):
        """
        Download media from WhatsApp API and store as attachment.
        
        Based on: https://developers.facebook.com/docs/whatsapp/cloud-api/reference/media
        
        :param media_id: Media ID from WhatsApp
        :param media_type: Type of media (image, video, audio, document, sticker)
        :param filename: Optional filename for the attachment
        :return: ir.attachment record or False
        """
        try:
            import requests
            import base64
            
            if not media_id:
                return False
            
            # The token of the number the message came in on. The settings
            # token is only a fallback: it is not renewed when the account's is.
            IrConfigParameter = self.env['ir.config_parameter'].sudo()
            account = self.account_id.sudo() or self.env['comm.whatsapp.account'].sudo().get_default()
            access_token = account.access_token or \
                          IrConfigParameter.get_param('comm_whatsapp.access_token') or \
                          IrConfigParameter.get_param('comm_whatsapp.long_lived_token')
            
            if not access_token:
                _logger.error("Access token not configured for media download")
                return False
            
            # Step 1: Get media URL from WhatsApp API
            media_url_endpoint = f"https://graph.facebook.com/v18.0/{media_id}"
            headers = {
                'Authorization': f'Bearer {access_token}',
            }
            
            _logger.info(f"Fetching media URL for media_id: {media_id}")
            response = requests.get(media_url_endpoint, headers=headers, timeout=30)
            
            if response.status_code != 200:
                _logger.error(f"Failed to get media URL: {response.status_code} - {response.text}")
                return False
            
            media_info = response.json()
            download_url = media_info.get('url')
            mime_type = media_info.get('mime_type', 'application/octet-stream')
            file_size = media_info.get('file_size', 0)
            sha256 = media_info.get('sha256')
            
            if not download_url:
                _logger.error("No download URL in media info response")
                return False
            
            # Step 2: Download the media binary content
            _logger.info(f"Downloading media from: {download_url}")
            download_response = requests.get(download_url, headers=headers, timeout=60)
            
            if download_response.status_code != 200:
                _logger.error(f"Failed to download media: {download_response.status_code}")
                return False
            
            media_content = download_response.content
            
            # Generate filename if not provided
            if not filename:
                extension_map = {
                    'image': 'jpg',
                    'video': 'mp4',
                    'audio': 'mp3',
                    'document': 'pdf',
                    'sticker': 'webp',
                }
                extension = extension_map.get(media_type, 'bin')
                # Try to get extension from mime type
                if mime_type:
                    mime_extensions = {
                        'image/jpeg': 'jpg',
                        'image/png': 'png',
                        'image/gif': 'gif',
                        'image/webp': 'webp',
                        'video/mp4': 'mp4',
                        'video/quicktime': 'mov',
                        'audio/mpeg': 'mp3',
                        'audio/ogg': 'ogg',
                        'application/pdf': 'pdf',
                        'application/msword': 'doc',
                        'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
                    }
                    extension = mime_extensions.get(mime_type, extension)
                filename = f"whatsapp_{media_type}_{self.message_id or 'media'}.{extension}"
            
            # Step 3: Create attachment
            attachment_vals = {
                'name': filename,
                'type': 'binary',
                'datas': base64.b64encode(media_content).decode('utf-8'),
                'mimetype': mime_type,
                'res_model': 'whatsapp.message',
                'res_id': self.id,
            }
            
            attachment = self.env['ir.attachment'].sudo().create(attachment_vals)
            _logger.info(f"Created attachment {attachment.id} for media {media_id}")
            
            return attachment
            
        except Exception as e:
            _logger.error(f"Error downloading and storing media: {e}", exc_info=True)
            return False
    
    # Metadata
    message_timestamp = fields.Datetime(string='Message Timestamp', required=True, readonly=True, index=True)
    timestamp_unix = fields.Char(string='Unix Timestamp', readonly=True, help='Original Unix timestamp from webhook')
    
    # Business account info
    phone_number_id = fields.Char(string='Phone Number ID', readonly=True, help='Meta phone number ID')
    display_phone_number = fields.Char(string='Display Phone Number', readonly=True, help='Display phone number')
    business_account_id = fields.Char(string='Business Account ID', readonly=True, help='Meta business account ID')
    # Link back to the WABA account this message belongs to. Populated
    # automatically on inbound (via phone_number_id) and on outbound (from
    # the sender). Backfills lazily so historic rows pick it up on next read.
    account_id = fields.Many2one(
        'comm.whatsapp.account', string='WhatsApp Account',
        compute='_compute_account_id', store=True, index=True,
        help="The WABA account this message belongs to.",
    )
    # Human-readable "who owns this number" resolver. Prefers what the
    # webhook told us (display_phone_number, populated on inbound) and
    # falls back to whatever the linked account has on file. Lets authors
    # scan the list without ever seeing the raw phone_number_id.
    sender_phone_number = fields.Char(
        string='Sender Phone', compute='_compute_sender_phone_number',
        store=True,
        help="Actual phone number of the WABA that sent/received this "
             "message. Derived from display_phone_number on inbound, or "
             "from the linked account's phone_number.",
    )

    @api.depends('phone_number_id')
    def _compute_account_id(self):
        Account = self.env['comm.whatsapp.account'].sudo()
        cache = {}
        for rec in self:
            pnid = rec.phone_number_id or False
            if not pnid:
                rec.account_id = False
                continue
            if pnid not in cache:
                cache[pnid] = Account.find_for_phone_number_id(pnid)
            rec.account_id = cache[pnid]

    @api.depends('display_phone_number', 'account_id.phone_number')
    def _compute_sender_phone_number(self):
        for rec in self:
            rec.sender_phone_number = (
                rec.display_phone_number
                or (rec.account_id.phone_number if rec.account_id else '')
                or ''
            )
    
    # Status tracking
    status = fields.Selection([
        ('received', 'Received'),
        ('processed', 'Processed'),
        ('replied', 'Replied'),
        ('error', 'Error'),
    ], string='Status', default='received', readonly=True, index=True)
    
    # Additional fields
    is_incoming = fields.Boolean(string='Incoming Message', default=True, readonly=True, help='True if message is incoming, False if outgoing')
    error_message = fields.Text(string='Error Message', readonly=True, help='Error message if processing failed')

    # Note: No unique constraint on message_id to allow handling of duplicate webhook deliveries

    @api.model
    def _reply_summary(self, webhook_data):
        """What a person chose when they tapped something instead of typing:
        the button or menu row they picked, in words an agent can read.

        It starts with what it was ("Button: ...") so it is never mistaken
        for typed text, by a reader or by a chatbot's trigger words."""
        if webhook_data.get('type') == 'button':
            button = webhook_data.get('button') or {}
            return "Button: %s" % (button.get('text') or button.get('payload') or 'no label')
        interactive = webhook_data.get('interactive') or {}
        kind = interactive.get('type')
        reply = interactive.get(kind) if isinstance(interactive.get(kind), dict) else {}
        if kind == 'button_reply':
            return "Button: %s" % (reply.get('title') or reply.get('id') or 'no label')
        if kind == 'list_reply':
            body = "Menu choice: %s" % (reply.get('title') or reply.get('id') or 'no label')
            return "%s (%s)" % (body, reply['description']) if reply.get('description') else body
        if kind == 'nfm_reply':
            # The answers stay in the raw data: they can hold personal details.
            return "Form submitted"
        if kind == 'call_permission_reply':
            if reply.get('response') == 'accept':
                return "Call permission: allowed permanently" if reply.get('is_permanent') else "Call permission: allowed"
            if reply.get('response_source') == 'automatic':
                return "Call permission: turned off by WhatsApp"
            return "Call permission: declined"
        return "Interactive: %s" % kind

    @api.model
    def create_from_webhook(self, webhook_data, entry_data):
        """
        Create a WhatsApp message record from webhook data.
        
        :param webhook_data: The message data from webhook
        :param entry_data: The entry data containing metadata and contacts
        :return: Created message record
        """
        try:
            # Extract metadata
            metadata = entry_data.get('metadata', {})
            contacts = entry_data.get('contacts', [])
            contact = contacts[0] if contacts else {}
            
            # Extract message info
            message_id = webhook_data.get('id')
            wa_id = webhook_data.get('from')
            # Prefer the message-level property; fall back to the
            # contacts-block one — Meta documents both as carrying the
            # same BSUID, but doesn't guarantee both are always present.
            bsuid = webhook_data.get('from_user_id') or contact.get('user_id')
            timestamp_str = webhook_data.get('timestamp')
            message_type = webhook_data.get('type', 'text')
            
            # Convert Unix timestamp to datetime
            message_timestamp = False
            if timestamp_str:
                try:
                    timestamp_int = int(timestamp_str)
                    message_timestamp = datetime.fromtimestamp(timestamp_int)
                except (ValueError, TypeError, OSError):
                    message_timestamp = fields.Datetime.now()
            else:
                message_timestamp = fields.Datetime.now()
            
            # Extract message body and type-specific data
            message_body = ''
            media_id = None
            media_url = None
            media_mime_type = None
            media_sha256 = None
            media_size = None
            caption = None
            image_width = None
            image_height = None
            document_filename = None
            audio_voice = False
            location_latitude = None
            location_longitude = None
            location_name = None
            location_address = None
            contact_data = None
            interactive_type = None
            interactive_data = None
            template_name = None
            template_language = None
            template_params = None
            context_message_id = None
            context_from = None
            context_referred_product_id = None
            reaction_message_id = None
            reaction_emoji = None
            text_preview_url = False
            
            # Extract context if present
            context = webhook_data.get('context', {})
            if context:
                context_message_id = context.get('message_id')
                context_from = context.get('from')
                context_referred_product_id = context.get('referred_product', {}).get('product_retailer_id')
            
            # Extract data based on message type
            if message_type == 'text':
                text_data = webhook_data.get('text', {})
                message_body = text_data.get('body', '')
                text_preview_url = text_data.get('preview_url', False)
            elif message_type == 'image':
                image_data = webhook_data.get('image', {})
                message_body = f"Image: {image_data.get('caption', 'No caption')}"
                caption = image_data.get('caption')
                media_id = image_data.get('id')
                media_mime_type = image_data.get('mime_type')
                media_sha256 = image_data.get('sha256')
                media_size = image_data.get('file_size')
                image_width = image_data.get('width')
                image_height = image_data.get('height')
            elif message_type == 'video':
                video_data = webhook_data.get('video', {})
                message_body = f"Video: {video_data.get('caption', 'No caption')}"
                caption = video_data.get('caption')
                media_id = video_data.get('id')
                media_mime_type = video_data.get('mime_type')
                media_sha256 = video_data.get('sha256')
                media_size = video_data.get('file_size')
            elif message_type == 'audio':
                audio_data = webhook_data.get('audio', {})
                message_body = "Audio message"
                media_id = audio_data.get('id')
                media_mime_type = audio_data.get('mime_type')
                media_sha256 = audio_data.get('sha256')
                media_size = audio_data.get('file_size')
                audio_voice = audio_data.get('voice', False)
            elif message_type == 'document':
                doc_data = webhook_data.get('document', {})
                document_filename = doc_data.get('filename', 'Unknown')
                message_body = f"Document: {document_filename}"
                media_id = doc_data.get('id')
                media_mime_type = doc_data.get('mime_type')
                media_sha256 = doc_data.get('sha256')
                media_size = doc_data.get('file_size')
                caption = doc_data.get('caption')
            elif message_type == 'location':
                loc_data = webhook_data.get('location', {})
                location_latitude = loc_data.get('latitude')
                location_longitude = loc_data.get('longitude')
                location_name = loc_data.get('name')
                location_address = loc_data.get('address')
                message_body = f"Location: {location_name or f'{location_latitude}, {location_longitude}'}"
            elif message_type == 'contacts':
                contacts_data = webhook_data.get('contacts', [])
                import json
                contact_data = json.dumps(contacts_data, indent=2) if contacts_data else None
                message_body = f"Contact(s): {len(contacts_data)} contact(s) shared"
            elif message_type == 'interactive':
                interactive_data_obj = webhook_data.get('interactive', {})
                interactive_type = interactive_data_obj.get('type')
                import json
                interactive_data = json.dumps(interactive_data_obj, indent=2)
                message_body = self._reply_summary(webhook_data)
            elif message_type == 'button':
                # A quick-reply button on a template.
                message_body = self._reply_summary(webhook_data)
            elif message_type == 'template':
                template_data = webhook_data.get('template', {})
                template_name = template_data.get('name')
                template_language = template_data.get('language')
                import json
                template_params = json.dumps(template_data.get('components', []), indent=2)
                message_body = f"Template: {template_name}"
            elif message_type == 'sticker':
                sticker_data = webhook_data.get('sticker', {})
                media_id = sticker_data.get('id')
                media_mime_type = sticker_data.get('mime_type')
                media_sha256 = sticker_data.get('sha256')
                media_size = sticker_data.get('file_size')
                message_body = "Sticker"
            elif message_type == 'reaction':
                reaction_data = webhook_data.get('reaction', {})
                reaction_message_id = reaction_data.get('message_id')
                reaction_emoji = reaction_data.get('emoji')
                message_body = f"Reaction: {reaction_emoji}"
            else:
                message_body = f"{message_type} message"
            
            # Get contact name — falls back to bsuid when the sender's
            # phone (wa_id) is also absent (30+ days quiet after
            # adopting a username), so this isn't just blank.
            contact_name = contact.get('profile', {}).get('name', '')
            if not contact_name:
                contact_name = wa_id or bsuid
            
            # Check if message already exists (use sudo to ensure we can search)
            existing = self.sudo().search([('message_id', '=', message_id)], limit=1)
            if existing:
                _logger.info(f"Message {message_id} already exists, skipping")
                return existing
            
            # Create message record
            import json
            values = {
                'message_id': message_id,
                'wa_id': wa_id,
                'phone_number': wa_id,  # Use wa_id as phone number
                'bsuid': bsuid,
                'contact_name': contact_name,
                'message_type': message_type,
                'message_body': message_body,
                'raw_message_data': json.dumps(webhook_data, indent=2),
                'message_timestamp': message_timestamp,
                'timestamp_unix': timestamp_str,
                'phone_number_id': metadata.get('phone_number_id', ''),
                'display_phone_number': metadata.get('display_phone_number', ''),
                'business_account_id': entry_data.get('id', ''),
                'status': 'received',
                'is_incoming': True,
                # Text fields
                'text_preview_url': text_preview_url,
                # Media fields
                'media_id': media_id,
                'media_mime_type': media_mime_type,
                'media_sha256': media_sha256,
                'media_size': media_size,
                # Image/Video fields
                'caption': caption,
                'image_width': image_width,
                'image_height': image_height,
                # Document fields
                'document_filename': document_filename,
                # Audio fields
                'audio_voice': audio_voice,
                # Location fields
                'location_latitude': location_latitude,
                'location_longitude': location_longitude,
                'location_name': location_name,
                'location_address': location_address,
                # Contact fields
                'contact_data': contact_data,
                # Interactive fields
                'interactive_type': interactive_type,
                'interactive_data': interactive_data,
                # Template fields
                'template_name': template_name,
                'template_language': template_language,
                'template_params': template_params,
                # Context fields
                'context_message_id': context_message_id,
                'context_from': context_from,
                'context_referred_product_id': context_referred_product_id,
                # Reaction fields
                'reaction_message_id': reaction_message_id,
                'reaction_emoji': reaction_emoji,
            }
            
            # Try to create, but handle race condition where another request creates it first
            try:
                message = self.sudo().create(values)
            except Exception as create_error:
                # Check if it's a duplicate key violation
                error_str = str(create_error)
                if 'duplicate key' in error_str.lower() or 'unique constraint' in error_str.lower() or 'already exists' in error_str.lower():
                    # Another request created it first, fetch the existing record
                    _logger.info(f"Message {message_id} was created by another request, fetching existing record")
                    existing = self.sudo().search([('message_id', '=', message_id)], limit=1)
                    if existing:
                        return existing
                    # If we still can't find it, re-raise the error
                    raise
                else:
                    # Different error, re-raise it
                    raise
            
            # Download and store media if present
            if media_id and message_type in ('image', 'video', 'audio', 'document', 'sticker'):
                _logger.info(f"Downloading media for message {message_id}")
                attachment = message._download_and_store_media(
                    media_id=media_id,
                    media_type=message_type,
                    filename=document_filename if message_type == 'document' else None
                )
                if attachment:
                    message.write({'media_attachment_id': attachment.id})
                    _logger.info(f"Media downloaded and stored as attachment {attachment.id}")
                else:
                    _logger.warning(f"Failed to download media for message {message_id}")
            
            return message
            
        except Exception as e:
            _logger.error(f"Error creating message from webhook: {e}", exc_info=True)
            
            # Check if it's a duplicate key error - if so, return the existing record
            error_str = str(e)
            if 'duplicate key' in error_str.lower() or 'unique constraint' in error_str.lower():
                message_id = webhook_data.get('id')
                if message_id:
                    existing = self.sudo().search([('message_id', '=', message_id)], limit=1)
                    if existing:
                        _logger.info(f"Found existing message {message_id} after duplicate key error")
                        return existing
            
            # Try to create a minimal record with error status (only if message_id doesn't exist)
            message_id = webhook_data.get('id')
            if message_id:
                # Check if message already exists before trying to create error record
                existing = self.sudo().search([('message_id', '=', message_id)], limit=1)
                if existing:
                    return existing
            
            # Only create error record if we don't have a message_id or it doesn't exist
            try:
                error_message_id = message_id or f'error_{fields.Datetime.now()}'
                # Check one more time to avoid duplicate
                existing = self.sudo().search([('message_id', '=', error_message_id)], limit=1)
                if existing:
                    return existing
                    
                return self.sudo().create({
                    'message_id': error_message_id,
                    'wa_id': webhook_data.get('from', 'unknown'),
                    'message_type': webhook_data.get('type', 'unknown'),
                    'message_body': f'Error processing message: {str(e)}',
                    'message_timestamp': fields.Datetime.now(),
                    'status': 'error',
                    'error_message': str(e),
                    'is_incoming': True,
                })
            except Exception as create_error:
                # If we still get a duplicate error, try to find the existing record
                error_str = str(create_error)
                if 'duplicate key' in error_str.lower() or 'unique constraint' in error_str.lower():
                    if message_id:
                        existing = self.sudo().search([('message_id', '=', message_id)], limit=1)
                        if existing:
                            return existing
                _logger.error(f"Failed to create error record: {create_error}", exc_info=True)
                return False

    def send_whatsapp_message(self, recipient_phone, message_text, phone_number_id=None,
                              context_message_id=None, account=None, bsuid=None):
        """
        Send a WhatsApp message using Meta Cloud API.

        Based on: https://developers.facebook.com/documentation/business-messaging/whatsapp/overview

        :param recipient_phone: Recipient phone number in international format
                       (e.g., '27683208874'). May be falsy if the contact is
                       only known by bsuid (adopted a WhatsApp username and
                       gone 30+ days quiet with this business number).
        :param message_text: Text content of the message
        :param phone_number_id: Phone number ID (optional, will resolve to an account)
        :param context_message_id: Message ID to quote/reply to (optional, will show as quoted message)
        :param account: comm.whatsapp.account record (optional). If provided,
                       overrides phone_number_id + global config for both the
                       phone_number_id and access_token. This is the preferred
                       multi-account API.
        :param bsuid: Meta's business-scoped user ID for the recipient, when
                       known. Sent as the "recipient" field alongside "to" —
                       per Meta's docs, "to" (phone) takes precedence when
                       both are present, so this is purely a fallback for
                       when recipient_phone is unavailable.
        :return: Dictionary with success status and message ID or error
        """
        try:
            import requests
            import json

            # Credential resolution order:
            #   1. Explicit `account` argument (preferred for multi-account callers)
            #   2. account looked up by phone_number_id
            #   3. global ir.config_parameter (legacy fallback)
            access_token = None
            Account = self.env['comm.whatsapp.account'].sudo()
            if not account and phone_number_id:
                account = Account.find_for_phone_number_id(phone_number_id)
            if account:
                access_token = account.sudo().access_token
                phone_number_id = account.phone_number_id

            if not access_token:
                IrConfigParameter = self.env['ir.config_parameter'].sudo()
                access_token = IrConfigParameter.get_param('comm_whatsapp.access_token') or \
                              IrConfigParameter.get_param('comm_whatsapp.long_lived_token')
                if not phone_number_id:
                    phone_number_id = IrConfigParameter.get_param('comm_whatsapp.phone_number_id')

            if not access_token:
                return {
                    'success': False,
                    'error': 'Access token not configured. Please authenticate first.'
                }
            if not phone_number_id:
                return {
                    'success': False,
                    'error': 'Phone number ID not configured.'
                }
            if not recipient_phone and not bsuid:
                return {
                    'success': False,
                    'error': 'No recipient phone number or WhatsApp ID (bsuid) provided.'
                }

            # Format recipient phone number (remove + and spaces)
            if recipient_phone:
                recipient_phone = recipient_phone.replace('+', '').replace(' ', '').replace('-', '')

            # API endpoint
            url = f"https://graph.facebook.com/v18.0/{phone_number_id}/messages"

            # Headers
            headers = {
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json',
            }

            # Message payload. "to" (phone) takes precedence over
            # "recipient" (bsuid) when both are present per Meta's docs,
            # so it's safe to always send whichever we have — no need to
            # choose one.
            payload = {
                'messaging_product': 'whatsapp',
                'recipient_type': 'individual',
                'type': 'text',
                'text': {
                    'preview_url': False,
                    'body': message_text
                }
            }
            if recipient_phone:
                payload['to'] = recipient_phone
            if bsuid:
                payload['recipient'] = bsuid

            # Add context to quote/reply to a message if provided
            if context_message_id:
                payload['context'] = {
                    'message_id': context_message_id
                }
                _logger.info(f"Including context message_id: {context_message_id} for quoted reply")

            _logger.info(f"Sending WhatsApp message to {recipient_phone or bsuid} via {url}")
            _logger.debug(f"Payload: {json.dumps(payload, indent=2)}")
            
            # Send request
            response = requests.post(url, headers=headers, json=payload, timeout=30)
            
            if response.status_code == 200:
                response_data = response.json()
                message_id = response_data.get('messages', [{}])[0].get('id')
                
                _logger.info(f"Message sent successfully. Message ID: {message_id}")
                
                # Create outgoing message record (use sudo to ensure permissions)
                self.sudo().create({
                    'message_id': message_id or f'sent_{fields.Datetime.now()}',
                    'wa_id': recipient_phone or False,
                    'phone_number': recipient_phone or False,
                    'contact_name': recipient_phone or bsuid,
                    'bsuid': bsuid,
                    'message_type': 'text',
                    'message_body': message_text,
                    'message_timestamp': fields.Datetime.now(),
                    'phone_number_id': phone_number_id,
                    'status': 'processed',
                    'is_incoming': False,
                })
                
                return {
                    'success': True,
                    'message_id': message_id,
                    'response': response_data
                }
            else:
                error_data = response.json() if response.text else {}
                error_message = error_data.get('error', {}).get('message', response.text)
                
                _logger.error(f"Failed to send message: {response.status_code} - {error_message}")
                
                return {
                    'success': False,
                    'error': error_message,
                    'status_code': response.status_code,
                    'response': error_data
                }
                
        except Exception as e:
            _logger.error(f"Error sending WhatsApp message: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e)
            }

    def send_whatsapp_payload(self, recipient_phone, content, account=None,
                              log_body='', log_type='interactive'):
        """Send any Cloud API message body and log it like send_whatsapp_message.

        `content` is the type-specific part of the payload, e.g.
        ``{'type': 'interactive', 'interactive': {...}}``,
        ``{'type': 'image', 'image': {'link': ..., 'caption': ...}}`` or
        ``{'type': 'template', 'template': {...}}``. The outgoing
        whatsapp.message record keeps Meta's message id, so delivery-status
        webhooks (sent/delivered/read/failed) land on it.

        Returns {'success', 'message_id', 'error'} like send_whatsapp_message.
        """
        import requests

        Account = self.env['comm.whatsapp.account'].sudo()
        account = account or Account.get_default()
        if not account or not account.access_token or not account.phone_number_id:
            return {'success': False, 'error': 'WhatsApp account not configured.'}
        recipient = re.sub(r'[^0-9]', '', recipient_phone or '')
        if not recipient:
            return {'success': False, 'error': 'No recipient phone number.'}
        payload = dict(content, messaging_product='whatsapp',
                       recipient_type='individual', to=recipient)
        url = f"https://graph.facebook.com/v18.0/{account.phone_number_id}/messages"
        headers = {'Authorization': f'Bearer {account.access_token}',
                   'Content-Type': 'application/json'}
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=30)
            data = response.json() if response.text else {}
        except Exception as e:
            _logger.error("WhatsApp %s send to %s failed: %s", log_type, recipient, e)
            return {'success': False, 'error': str(e)}
        if response.status_code != 200:
            error = (data.get('error') or {}).get('message') or response.text[:200]
            _logger.error("WhatsApp %s send to %s failed (%s): %s",
                          log_type, recipient, response.status_code, error)
            return {'success': False, 'error': error, 'status_code': response.status_code}
        message_id = (data.get('messages') or [{}])[0].get('id')
        self.sudo().create({
            'message_id': message_id or f'sent_{fields.Datetime.now()}',
            'wa_id': recipient,
            'phone_number': recipient,
            'contact_name': recipient,
            'message_type': log_type if log_type in dict(self._fields['message_type'].selection) else 'unknown',
            'message_body': log_body,
            'message_timestamp': fields.Datetime.now(),
            'phone_number_id': account.phone_number_id,
            'status': 'processed',
            'is_incoming': False,
        })
        return {'success': True, 'message_id': message_id}

    def send_whatsapp_interactive_flow(self, recipient_phone, step, phone_number_id=None,
                                       context_message_id=None, account=None):
        """Send a WhatsApp interactive flow message for a chatbot step."""
        try:
            import requests
            import json
            import uuid

            access_token = None
            Account = self.env['comm.whatsapp.account'].sudo()
            if not account and phone_number_id:
                account = Account.find_for_phone_number_id(phone_number_id)
            if account:
                access_token = account.sudo().access_token
                phone_number_id = account.phone_number_id

            if not access_token:
                IrConfigParameter = self.env['ir.config_parameter'].sudo()
                access_token = IrConfigParameter.get_param('comm_whatsapp.access_token') or \
                               IrConfigParameter.get_param('comm_whatsapp.long_lived_token')
                if not phone_number_id:
                    phone_number_id = IrConfigParameter.get_param('comm_whatsapp.phone_number_id')

            if not access_token:
                return {'success': False, 'error': 'Access token not configured.'}
            if not phone_number_id:
                return {'success': False, 'error': 'Phone number ID not configured.'}

            recipient_phone = recipient_phone.replace('+', '').replace(' ', '').replace('-', '')
            url = f"https://graph.facebook.com/v18.0/{phone_number_id}/messages"
            headers = {
                'Authorization': f'Bearer {access_token}',
                'Content-Type': 'application/json',
            }

            flow_action = step.flow_action or 'navigate'
            action_params = {
                'flow_message_version': '3',
                'flow_token': str(uuid.uuid4()),
                'flow_id': step.flow_uid,
                'flow_cta': step.flow_cta or 'Get Started',
                'flow_action': flow_action,
            }
            if flow_action == 'navigate' and step.screen_id:
                payload_data = {'screen': step.screen_id}
                if step.screen_payload_data:
                    payload_data['data'] = step.screen_payload_data
                action_params['flow_action_payload'] = payload_data

            interactive = {
                'type': 'flow',
                'body': {'text': step.body_plain or ''},
                'action': {'name': 'flow', 'parameters': action_params},
            }
            if step.header and step.header_type == 'text' and step.header_text:
                interactive['header'] = {'type': 'text', 'text': step.header_text}
            if step.footer:
                interactive['footer'] = {'text': step.footer}

            payload = {
                'messaging_product': 'whatsapp',
                'recipient_type': 'individual',
                'to': recipient_phone,
                'type': 'interactive',
                'interactive': interactive,
            }
            if context_message_id:
                payload['context'] = {'message_id': context_message_id}

            _logger.info(f"Sending interactive flow to {recipient_phone}: flow_id={step.flow_uid}, action={flow_action}")
            _logger.info(f"Interactive flow payload: {json.dumps(payload)}")

            response = requests.post(url, headers=headers, json=payload, timeout=30)
            if response.status_code == 200:
                response_data = response.json()
                message_id = response_data.get('messages', [{}])[0].get('id')
                _logger.info(f"Interactive flow message sent. Message ID: {message_id}")
                self.sudo().create({
                    'message_id': message_id or f'sent_{fields.Datetime.now()}',
                    'wa_id': recipient_phone,
                    'phone_number': recipient_phone,
                    'contact_name': recipient_phone,
                    'message_type': 'interactive',
                    'message_body': step.body_plain or '',
                    'message_timestamp': fields.Datetime.now(),
                    'phone_number_id': phone_number_id,
                    'status': 'processed',
                    'is_incoming': False,
                })
                return {'success': True, 'message_id': message_id, 'response': response_data}
            else:
                error_data = response.json() if response.text else {}
                error_message = error_data.get('error', {}).get('message', response.text)
                error_details = error_data.get('error', {}).get('error_data', {})
                _logger.error(f"Failed to send interactive flow: {response.status_code} - {error_message} | details: {error_details}")
                return {'success': False, 'error': error_message, 'status_code': response.status_code}

        except Exception as e:
            _logger.error(f"Error sending interactive flow message: {e}", exc_info=True)
            return {'success': False, 'error': str(e)}

    def action_send_reply(self):
        """
        Action method to send a reply to the sender of this message.
        Opens a wizard or sends a quick reply.
        """
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Send WhatsApp Reply',
            'res_model': 'whatsapp.message.reply.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_message_id': self.id,
                'default_recipient_phone': self.wa_id,
                'default_phone_number_id': self.phone_number_id,
            }
        }


    # ── Delivery status (Meta's status webhooks) ─────────────────────────────

    # Failures an agent can act on, said plainly. Anything else shows Meta's own wording.
    FAILURE_REASONS = {
        131042: "The WhatsApp Business account has unpaid charges. Settle the payment in Meta Business billing.",
        131026: "This person can't receive the message: the number isn't on WhatsApp, or their app is too old.",
        131047: "More than 24 hours have passed since their last message. Send an approved template instead.",
        131049: "WhatsApp held this message back to limit marketing messages to this person. Try again later.",
    }

    @api.depends('message_status', 'status_error_code', 'status_error_title', 'status_error_details')
    def _compute_failure_reason(self):
        for message in self:
            message.failure_reason = message.message_status == 'failed' and self._failure_reason_text(
                message.status_error_code, message.status_error_title, message.status_error_details) or False

    @api.model
    def _failure_reason_text(self, code, title=None, details=None):
        return self.FAILURE_REASONS.get(code) or details or title or (
            "WhatsApp error %s" % code if code else "WhatsApp didn't say why.")

    @api.model
    def _status_error(self, status):
        """The first error on a status webhook as {code, title, message, details}, or {}.

        Meta sends a list under "errors"; "error" is accepted too for older payloads."""
        errors = status.get('errors') or status.get('error') or []
        error = errors[0] if isinstance(errors, list) and errors else errors
        if not isinstance(error, dict) or not error:
            return {}
        try:
            code = int(error.get('code') or 0)
        except (TypeError, ValueError):
            code = 0
        return {
            'code': code,
            'title': error.get('title') or error.get('message') or False,
            'message': error.get('message') or error.get('title') or False,
            'details': (error.get('error_data') or {}).get('details') or False,
        }

    @api.model
    def _apply_status_update(self, status):
        """Record one status (sent, delivered, read, failed) from Meta on the
        message it belongs to. Returns that message, empty if we never logged it."""
        message_id = status.get('id')
        status_value = status.get('status')
        try:
            status_timestamp = datetime.fromtimestamp(int(status.get('timestamp')))
        except (ValueError, TypeError, OSError):
            status_timestamp = fields.Datetime.now()
        error = self._status_error(status) if status_value == 'failed' else {}

        message = self.sudo().search([('message_id', '=', message_id)], limit=1) if message_id else self.browse()
        if message:
            pricing = status.get('pricing') or {}
            vals = {
                'message_status': status_value,
                'status_timestamp': status_timestamp,
                'status_recipient_id': status.get('recipient_id'),
                'pricing_category': pricing.get('category'),
                'pricing_model': pricing.get('pricing_model'),
            }
            if error:
                vals.update({
                    'status_error_code': error['code'],
                    'status_error_title': error['title'],
                    'status_error_message': error['message'],
                    'status_error_details': error['details'],
                })
            elif status_value in ('sent', 'delivered', 'read') and message.status == 'received':
                vals['status'] = 'processed'
            message.write(vals)
            _logger.info("Updated message %s status to %s", message_id, status_value)
        else:
            _logger.warning("Message %s not found for status update", message_id)

        if status_value == 'failed' and message_id:
            reason = self._failure_reason_text(error.get('code'), error.get('title'), error.get('details'))
            _logger.warning("WhatsApp message %s was not delivered: %s (code %s)",
                            message_id, reason, error.get('code'))
            try:
                with self.env.cr.savepoint():
                    self._wa_delivery_failed(message_id, status.get('recipient_id'), reason, error)
            except Exception:
                _logger.exception("Follow-up on failed WhatsApp message %s raised", message_id)
        return message

    @api.model
    def _wa_delivery_failed(self, message_id, recipient_id, reason, error):
        """Hook: Meta could not deliver `message_id`. Called for every failed
        message, including ones sent without a whatsapp.message record
        (e.g. call permission requests)."""
