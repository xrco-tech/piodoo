# -*- coding: utf-8 -*-
"""A video shown in a company doc.

The file is kept beside the doc and its place in the text is one line:
<div class="o_sdb_video o_sdb_video_<id>">. A video is not part of a doc's
versions: every version that has the line shows the same file, the way a
visual block shows today's figures. The words spoken are kept as text, for
the assistants, for search and for the PDF, none of which can watch.
"""
import base64
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

VIDEO_TYPES = ('video/mp4', 'video/webm')
VIDEO_BYTES = 60 * 1024 * 1024
POSTER_BYTES = 2 * 1024 * 1024
VIDEO_IN_TEXT = re.compile(r'o_sdb_video_(\d{1,9})\b')


def video_type(data):
    """The kind of video the bytes are, read from the file itself and not
    from what the browser called it. False for anything else."""
    head = bytes(data[:12])
    if head[4:8] == b'ftyp':
        return 'video/mp4'
    if head[:4] == b'\x1a\x45\xdf\xa3':
        return 'video/webm'
    return False


def video_ids(body):
    return [int(found) for found in dict.fromkeys(VIDEO_IN_TEXT.findall(body or ''))]


class SedibaVideo(models.Model):
    _name = 'sediba.video'
    _description = 'Video in a company doc'
    _order = 'id'

    name = fields.Char(required=True)
    # Empty until the doc it was added to is saved for the first time.
    doc_id = fields.Many2one('sediba.doc', ondelete='cascade', index=True)
    file = fields.Binary(attachment=True, required=True)
    mimetype = fields.Char(required=True)
    poster = fields.Binary(attachment=True, help="A still picture, shown before it plays and in the PDF.")
    seconds = fields.Float()
    transcript = fields.Text(string="What is said")

    def _length(self):
        self.ensure_one()
        seconds = int(round(self.seconds or 0))
        return "%d:%02d" % divmod(seconds, 60) if seconds else ''


class SedibaWorkspaceVideo(models.AbstractModel):
    _inherit = 'sediba.workspace'

    @api.model
    def _video_add(self, name, data, poster=False, seconds=0, transcript='', doc_id=False):
        """Keep an uploaded video. Returns it; the doc's text gets its line
        from the editor, and the doc claims it when it is saved."""
        self._need_writer()
        name = (name or '').strip()
        if not name:
            raise UserError(_("Give the video a title first."))
        if not data:
            raise UserError(_("Choose a video file first."))
        if len(data) > VIDEO_BYTES:
            raise UserError(_("That video is larger than %s MB. Make it shorter or smaller.", VIDEO_BYTES // (1024 * 1024)))
        kind = video_type(data)
        if not kind:
            raise UserError(_("That file is not an MP4 or WebM video."))
        if poster and (len(poster) > POSTER_BYTES or bytes(poster[:3]) != b'\xff\xd8\xff'):
            poster = False
        doc = self.env['sediba.doc'].browse(doc_id).exists()
        return self.env['sediba.video'].create({
            'name': name[:120],
            'doc_id': doc.id or False,
            'file': base64.b64encode(data),
            'mimetype': kind,
            'poster': base64.b64encode(poster) if poster else False,
            'seconds': max(0.0, min(float(seconds or 0), 4 * 3600.0)),
            'transcript': (transcript or '').strip() or False,
        })

    @api.model
    def _video_label(self, video_id, doc=False):
        """The line of words a video keeps in a doc's text, or False when the
        video is gone or belongs to another doc. One just uploaded by this
        person belongs to no doc yet."""
        video = self.env['sediba.video'].sudo().browse(video_id).exists()
        if not video:
            return False
        own = doc and video.doc_id == doc
        loose = not video.doc_id and video.create_uid == self.env.user
        return _("Video: %s", video.name) if own or loose else False

    @api.model
    def _video_claim(self, doc):
        """Videos uploaded while the doc was being written now belong to it."""
        loose = self.env['sediba.video'].sudo().browse(video_ids(doc.body)).exists().filtered(
            lambda v: not v.doc_id and v.create_uid == self.env.user)
        loose.write({'doc_id': doc.id})

    @api.model
    def _video_text(self, video_id):
        """How a video reads to an assistant and to search: its title and
        the words spoken."""
        video = self.env['sediba.video'].sudo().browse(video_id).exists()
        if not video:
            return ''
        return "\n".join(filter(None, [_("Video: %s", video.name), video.transcript]))

    @api.model
    def _video_part(self, video_id, space=False):
        video = self.env['sediba.video'].sudo().browse(video_id).exists()
        if not video:
            return False
        query = '?space=%s' % space if space and space != '-' else ''
        return {
            'id': video.id,
            'name': video.name,
            'length': video._length(),
            'transcript': video.transcript or '',
            'url': '/library/video/%d%s' % (video.id, query),
            'poster': '/library/video/%d/poster%s' % (video.id, query) if video.poster else False,
        }

    @api.model
    def _video_for(self, video_id, space=False):
        """The video for someone signed in, or False when they may not see
        the doc it is in. Inside an app: only while the published text shows it."""
        video = self.env['sediba.video'].sudo().browse(video_id).exists()
        if not video:
            return False
        if not video.doc_id:
            return video if video.create_uid == self.env.user else False
        try:
            doc = self.env['sediba.doc'].browse(video.doc_id.id).exists() & self._docs(space)
        except AccessError:
            return False
        if not doc:
            return False
        if space and video.id not in video_ids(doc._published().body):
            return False
        return video

    @api.model
    def _video_shared(self, token, video_id):
        """The video behind a shared link, or False: the link must be on, and
        the text that link shows must have this video in it."""
        if not token or len(token) < 20:
            return False
        doc = self.env['sediba.doc'].sudo().search([('share_token', '=', token)], limit=1)
        video = self.env['sediba.video'].sudo().browse(video_id).exists()
        if not doc or not video or video.doc_id != doc or video.id not in video_ids(doc._shown_outside().body):
            return False
        return video
