# -*- coding: utf-8 -*-
"""Shared links and PDF downloads for company docs.

`/library/shared/<key>` needs no sign-in: whoever has the link reads the doc.
The key is long and random, and a writer turns it off in the doc's
Properties, after which the link is gone for good.
"""
from odoo import http
from odoo.exceptions import UserError
from odoo.http import content_disposition, request

# The shared page runs no script and fetches nothing but pictures and the doc's own videos.
PAGE_HEADERS = [
    ('X-Robots-Tag', 'noindex, nofollow, noarchive'),
    ('Referrer-Policy', 'no-referrer'),
    ('Cache-Control', 'no-store'),
    ('Content-Security-Policy',
     "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; media-src 'self'; "
     "base-uri 'none'; form-action 'none'"),
]


class SedibaShareController(http.Controller):

    def _play(self, video, field='file'):
        """Send a video (or its still). The player asks for it in pieces."""
        stream = request.env['ir.binary']._get_stream_from(
            video, field, filename=video.name, mimetype=video.mimetype if field == 'file' else 'image/jpeg')
        response = stream.get_response(as_attachment=False, immutable=False)
        response.headers['X-Robots-Tag'] = 'noindex, nofollow, noarchive'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response

    def _pdf(self, values):
        Workspace = request.env['sediba.workspace']
        pdf = Workspace._doc_page_pdf(values)
        return request.make_response(pdf, headers=[
            ('Content-Type', 'application/pdf'),
            ('Content-Length', str(len(pdf))),
            ('Content-Disposition', content_disposition(Workspace._doc_file_name(values))),
            ('X-Robots-Tag', 'noindex, nofollow, noarchive'),
            ('Cache-Control', 'no-store'),
        ])

    @http.route('/library/shared/<string:token>', type='http', auth='public', methods=['GET'], sitemap=False)
    def shared(self, token, **_kw):
        Workspace = request.env['sediba.workspace']
        values = Workspace._doc_page_shared(token)
        if not values:
            raise request.not_found()
        html = Workspace._doc_page_html(values, pdf_url='/library/shared/%s/pdf' % token)
        return request.make_response(html, headers=[('Content-Type', 'text/html; charset=utf-8')] + PAGE_HEADERS)

    @http.route('/library/shared/<string:token>/pdf', type='http', auth='public', methods=['GET'], sitemap=False)
    def shared_pdf(self, token, **_kw):
        values = request.env['sediba.workspace']._doc_page_shared(token)
        if not values:
            raise request.not_found()
        return self._pdf(values)

    @http.route('/library/doc/<int:doc_id>/pdf', type='http', auth='user', methods=['GET'])
    def doc_pdf(self, doc_id, space='', version=0, **_kw):
        try:
            version = int(version or 0)
        except ValueError:
            version = 0
        values = request.env['sediba.workspace']._doc_page_for(doc_id, space or False, version)
        if not values:
            raise request.not_found()
        return self._pdf(values)

    # ── Videos in a doc ──────────────────────────────────────────────────────

    @http.route('/library/video/upload', type='http', auth='user', methods=['POST'])
    def video_upload(self, name='', transcript='', seconds=0, doc_id=0, **_kw):
        """A writer adds a video while writing a doc. Answers {id, name} or {error}."""
        files = request.httprequest.files
        upload, still = files.get('file'), files.get('poster')
        try:
            video = request.env['sediba.workspace']._video_add(
                name, upload.read() if upload else b'', still.read() if still else False,
                float(seconds or 0), transcript, int(doc_id or 0))
        except (UserError, ValueError) as error:
            return request.make_json_response({'error': str(error.args[0]) if error.args else str(error)})
        return request.make_json_response({'id': video.id, 'name': video.name})

    @http.route('/library/video/<int:video_id>', type='http', auth='user', methods=['GET'])
    def video(self, video_id, space='', **_kw):
        video = request.env['sediba.workspace']._video_for(video_id, space or False)
        if not video:
            raise request.not_found()
        return self._play(video)

    @http.route('/library/video/<int:video_id>/poster', type='http', auth='user', methods=['GET'])
    def video_poster(self, video_id, space='', **_kw):
        video = request.env['sediba.workspace']._video_for(video_id, space or False)
        if not video or not video.poster:
            raise request.not_found()
        return self._play(video, 'poster')

    @http.route('/library/shared/<string:token>/video/<int:video_id>', type='http', auth='public', methods=['GET'], sitemap=False)
    def shared_video(self, token, video_id, **_kw):
        video = request.env['sediba.workspace']._video_shared(token, video_id)
        if not video:
            raise request.not_found()
        return self._play(video)
