# -*- coding: utf-8 -*-
"""A video in a company doc: what is kept, whose it is, and who may play it."""
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from ..models.sediba_flow import doc_text
from .test_sediba_docs import DocsCase

MP4 = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 64
WEBM = b'\x1a\x45\xdf\xa3' + b'\x00' * 64


def line(video):
    return '<div class="o_sdb_video o_sdb_video_%d">anything</div>' % video.id


@tagged('post_install', '-at_install')
class TestSedibaVideo(DocsCase):

    def _video(self, name='Publish a doc', doc=False, words='Choose the plus beside Company docs.'):
        return self.Ws._video_add(name, MP4, seconds=58, transcript=words, doc_id=doc and doc.id)

    def test_only_a_writer_adds_a_real_video(self):
        self.assertEqual(self._video().mimetype, 'video/mp4')
        self.assertEqual(self.Ws._video_add('Clip', WEBM).mimetype, 'video/webm')
        with self.assertRaises(UserError):
            self.Ws._video_add('Clip', b'<html><script>alert(1)</script></html>')
        with self.assertRaises(UserError):
            self.Ws._video_add('', MP4)
        with self.assertRaises(AccessError):
            self.ReaderWs._video_add('Clip', MP4)

    def test_a_doc_keeps_its_own_video_and_drops_another_docs(self):
        other = self.Doc.create({'name': 'Other doc'})
        theirs, mine = self._video(doc=other), self._video()
        doc = self.Doc.browse(self.Ws.ws_doc_save(False, {
            'name': 'Library manual', 'body': '<p>Before</p>%s%s%s<p>After</p>' % (line(mine), line(theirs), line(mine))}))
        self.assertEqual(doc.body.count('o_sdb_video_%d' % mine.id), 1, "the same video is not kept twice")
        self.assertNotIn('o_sdb_video_%d' % theirs.id, doc.body)
        self.assertEqual(mine.doc_id, doc, "a video uploaded while writing belongs to the doc once it is saved")

        parts = self.Ws.ws_doc(doc.id)['parts']
        video = [part['video'] for part in parts if 'video' in part]
        self.assertEqual(len(video), 1)
        self.assertEqual((video[0]['name'], video[0]['length'], video[0]['url']),
                         ('Publish a doc', '0:58', '/library/video/%d' % mine.id))
        self.assertEqual(self.Ws.ws_doc_edit(doc.id)['videos'], [[mine.id, 'Publish a doc']])

    def test_search_and_the_assistants_read_the_words(self):
        video = self._video()
        doc = self.Doc.browse(self.Ws.ws_doc_save(False, {'name': 'Manual', 'body': '<p>Intro</p>' + line(video)}))
        text = doc_text(doc.body, doc.flows, video_text=self.Ws._video_text)
        self.assertIn('Video: Publish a doc', text)
        self.assertIn('Choose the plus beside Company docs.', text)
        self.assertEqual(self.Ws.ws_docs('plus beside')['total'], 1)
        self.assertEqual(self.Ws.ws_docs('nothing says this')['total'], 0)

    def test_an_app_plays_it_only_while_the_published_text_shows_it(self):
        video = self._video()
        doc = self.Doc.browse(self.Ws.ws_doc_save(False, {
            'name': 'Manual', 'body': '<p>Intro</p>' + line(video), 'space_ids': self.jobs.ids}))
        self.assertTrue(self.Ws._video_for(video.id), "the writer plays it in the Library while it is a draft")
        self.assertFalse(self.ReaderWs._video_for(video.id, 'test_jobs'), "an app does not show a draft")
        doc.action_publish()
        self.assertEqual(self.ReaderWs._video_for(video.id, 'test_jobs'), video)
        self.assertFalse(self.ReaderWs._video_for(video.id, 'test_calls'), "another app does not show this doc")
        part = [p['video'] for p in self.ReaderWs.ws_doc(doc.id, 'test_jobs')['parts'] if 'video' in p][0]
        self.assertEqual(part['url'], '/library/video/%d?space=test_jobs' % video.id)
        self.assertFalse(self.env['sediba.workspace'].with_user(self.outsider)._video_for(video.id))

    def test_a_shared_link_plays_it_until_the_link_is_turned_off(self):
        video = self._video()
        doc = self.Doc.browse(self.Ws.ws_doc_save(False, {'name': 'Manual', 'body': '<p>Intro</p>' + line(video)}, True))
        doc.action_share()
        token = doc.share_token
        Public = self.env['sediba.workspace'].with_user(self.env.ref('base.public_user'))
        self.assertEqual(Public._video_shared(token, video.id), video)
        page = str(Public._doc_page_html(Public._doc_page_shared(token)))
        self.assertIn('/library/shared/%s/video/%d' % (token, video.id), page)
        self.assertIn('Choose the plus beside Company docs.', page)
        other = self._video(doc=self.Doc.create({'name': 'Private doc'}))
        self.assertFalse(Public._video_shared(token, other.id), "the link opens only the videos in its own doc")
        doc.action_share(False)
        self.assertFalse(Public._video_shared(token, video.id))
