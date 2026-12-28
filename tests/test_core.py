"""Tests for the Manga Downloader Tool.

Pure unit tests (no network) plus optional live tests marked with `live`.
Run with:

    python -m pytest tests/test_core.py -v
    python tests/test_core.py                    # unittest runner

Offline tests cover the parsing and packaging logic that does not need the
network. Live tests hit olympustaff.com and are skipped unless LIVE=1.
"""

import os
import re
import sys
import unittest
from unittest.mock import MagicMock, patch

# Make `agents` importable when this file is run directly.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'src'))

from agents.api_integration.client import (  # noqa: E402
    APIManager, Manga, Chapter, WebScraper)
from agents.api_integration.image_proxy import (  # noqa: E402
    ImageProxyManager, ImageProxyConfig, is_valid_image_bytes)
from agents.download_manager import (  # noqa: E402
    BatchDownloader, DownloadManager, DownloadQueue,
    format_number, safe_name, write_pdf, write_html,
    format_duration, format_size)

LIVE = os.environ.get('LIVE') == '1'


# ---------------------------------------------------------------- unit tests
class TestModels(unittest.TestCase):
    def test_manga_to_dict(self):
        manga = Manga({'id': 'a-b', 'title': 'Test', 'chapter_count': 12,
                       'tags': ['x'], 'rating': 4.5})
        data = manga.to_dict()
        self.assertEqual(data['title'], 'Test')
        self.assertEqual(data['chapter_count'], 12)
        self.assertEqual(data['tags'], ['x'])
        self.assertEqual(data['rating'], 4.5)

    def test_chapter_decimal_numbers(self):
        self.assertEqual(Chapter({'chapter_number': 884.1}).chapter_number, 884.1)
        self.assertEqual(Chapter({'chapter_number': 3}).chapter_number, 3)
        self.assertEqual(Chapter({}).chapter_number, 0)


class TestHelpers(unittest.TestCase):
    def test_format_number(self):
        self.assertEqual(format_number(1), '0001')
        self.assertEqual(format_number(884), '0884')
        self.assertEqual(format_number(884.1), '884-1')
        self.assertEqual(format_number(884.0), '0884')

    def test_format_duration(self):
        self.assertEqual(format_duration(5), '5s')
        self.assertEqual(format_duration(95), '1m 35s')
        self.assertEqual(format_duration(3720), '1h 02m 00s')
        self.assertEqual(format_duration(0), '0s')
        self.assertEqual(format_duration(-4), '0s')

    def test_format_size(self):
        self.assertEqual(format_size(512), '512.0 B')
        self.assertEqual(format_size(2048), '2.0 KB')
        self.assertEqual(format_size(5 * 1024 * 1024), '5.0 MB')

    def test_safe_name(self):
        # each forbidden character becomes one underscore
        self.assertEqual(safe_name('a/b:c*d?"<>|'), 'a_b_c_d_____')
        self.assertEqual(safe_name('   spaced   '), 'spaced')
        self.assertEqual(safe_name(''), 'untitled')
        self.assertEqual(safe_name('normal-name_1'), 'normal-name_1')


class TestSearchParsing(unittest.TestCase):
    """Search scraping against a real captured results page."""

    HTML = """
    <div class="tx-search-wrap">
      <div class="tx-grid">
        <a href="https://olympustaff.com/series/demonic-emperor" class="tx-card">
          <div class="tx-card-poster">
            <img src="/images/manga/thumbnail_abc.jpg" alt="Demonic Emperor">
            <span class="tx-badge">940 فصل</span>
          </div>
          <div class="tx-card-body">
            <h3 class="tx-card-title">Demonic Emperor</h3>
            <span class="tx-type">مانها صيني</span>
          </div>
        </a>
      </div>
    </div>
    """

    def test_parses_card(self):
        scraper = WebScraper()
        parsed = scraper.parse_search_results(self.HTML)
        self.assertEqual(len(parsed), 1)
        item = parsed[0]
        self.assertEqual(item['id'], 'demonic-emperor')
        self.assertEqual(item['title'], 'Demonic Emperor')
        self.assertEqual(item['chapter_count'], 940)
        self.assertEqual(item['type'], 'مانها صيني')
        self.assertTrue(item['cover_image'].endswith('thumbnail_abc.jpg'))

    def test_empty_page(self):
        scraper = WebScraper()
        self.assertEqual(scraper.parse_search_results('<html></html>'), [])


class TestChapterParsing(unittest.TestCase):
    HTML = """
    <div class="chapter-card" data-number="921">
      <a href="https://olympustaff.com/series/demonic-emperor/921" class="chapter-link">
        <div class="chapter-info">
          <div class="chapter-number">الفصل 921</div>
          <div class="chapter-title">Kingdom!!</div>
          <div class="chapter-date"><span>1 day ago</span></div>
        </div>
      </a>
    </div>
    <div class="chapter-card" data-number="884.1">
      <a href="https://olympustaff.com/series/demonic-emperor/884.1" class="chapter-link">
        <div class="chapter-info">
          <div class="chapter-number">الفصل 884.1</div>
          <div class="chapter-title">Part 2</div>
        </div>
      </a>
    </div>
    """

    def test_chapters_parsed_and_sorted(self):
        scraper = WebScraper()
        chapters = scraper.parse_chapters(self.HTML, 'demonic-emperor')
        self.assertEqual(len(chapters), 2)
        self.assertEqual(chapters[0]['chapter_number'], 884.1)
        self.assertEqual(chapters[1]['chapter_number'], 921)
        self.assertEqual(chapters[1]['title'], 'Chapter 921: Kingdom!!')
        self.assertEqual(chapters[1]['date'], '1 day ago')

    def test_slug_from_url(self):
        scraper = WebScraper()
        self.assertEqual(scraper._slug('https://olympustaff.com/series/foo-bar/12'),
                         'foo-bar')


class TestReaderParsing(unittest.TestCase):
    HTML = """
    <div class="page-break">
      <img class="manga-chapter-img" src="https://olympustaff.com/uploads/manga_c0c7c/001/01.webp">
      <img class="manga-chapter-img" src="https://olympustaff.com/uploads/manga_c0c7c/001/02.webp">
    </div>
    """

    def test_pages_extracted(self):
        from bs4 import BeautifulSoup
        scraper = WebScraper()
        pages = []
        for index, img in enumerate(BeautifulSoup(self.HTML, 'html.parser')
                                    .select('img.manga-chapter-img'), start=1):
            pages.append({'page_number': index, 'image_url': scraper._abs(img['src'])})
        self.assertEqual([p['page_number'] for p in pages], [1, 2])
        self.assertTrue(pages[0]['image_url'].endswith('/01.webp'))

    def test_abs(self):
        scraper = WebScraper()
        self.assertEqual(scraper._abs('/img/a.png'),
                         'https://olympustaff.com/img/a.png')
        self.assertEqual(scraper._abs('//cdn/x.png'), 'https://cdn/x.png')
        self.assertEqual(scraper._abs('https://x/y'), 'https://x/y')


class TestGrouping(unittest.TestCase):
    def _chapters(self, numbers):
        return [Chapter({'manga_id': 'm', 'chapter_number': n,
                         'title': f'Chapter {n}'}) for n in numbers]

    def test_group_chunks(self):
        bd = BatchDownloader(MagicMock(), work_dir='.')
        groups = bd.group_chapters(self._chapters(list(range(1, 101))), 20)
        self.assertEqual(len(groups), 5)
        self.assertEqual([g[0].chapter_number for g in groups], [1, 21, 41, 61, 81])
        self.assertEqual(len(groups[-1]), 20)

    def test_group_size_one(self):
        bd = BatchDownloader(MagicMock(), work_dir='.')
        groups = bd.group_chapters(self._chapters([1, 2, 3]), 1)
        self.assertEqual(len(groups), 3)

    def test_group_name(self):
        bd = BatchDownloader(MagicMock(), work_dir='.')
        self.assertEqual(bd.group_name('m', self._chapters([1])), 'm_Ch_0001.pdf')
        self.assertEqual(bd.group_name('m', self._chapters(list(range(1, 21)))),
                         'm_Ch_0001-0020.pdf')
        self.assertEqual(bd.group_name('a:b/c', self._chapters([2, 3])),
                         'a_b_c_Ch_0002-0003.pdf')


class TestPdfWriting(unittest.TestCase):
    def test_write_pdf_one_page_per_image(self):
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, size in [('a', (80, 300)), ('b', (160, 500))]:
                path = os.path.join(tmp, f'{name}.png')
                Image.new('RGB', size, 'white').save(path)
                paths.append(path)

            out = os.path.join(tmp, 'out.pdf')
            written = write_pdf(paths, out)
            self.assertEqual(written, 2)
            self.assertTrue(os.path.exists(out))
            self.assertGreater(os.path.getsize(out), 0)

    def test_unreadable_image_is_skipped(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, 'bad.png')
            with open(bad, 'w', encoding='utf-8') as fh:
                fh.write('not an image')
            out = os.path.join(tmp, 'out.pdf')
            self.assertEqual(write_pdf([bad], out), 0)
            self.assertTrue(os.path.exists(out))


class TestHtmlWriting(unittest.TestCase):
    def test_write_html_single_file(self):
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ['a', 'b']:
                path = os.path.join(tmp, f'{name}.png')
                Image.new('RGB', (100, 200), 'white').save(path)
                paths.append(path)

            out = os.path.join(tmp, 'out.html')
            written = write_html(paths, out)
            self.assertEqual(written, 2)
            self.assertTrue(os.path.exists(out))
            # Should be a single HTML file (no images/ directory needed)
            images_dir = os.path.join(tmp, 'images')
            self.assertFalse(os.path.isdir(images_dir))

    def test_html_no_javascript(self):
        """HTML output must not contain javascript."""
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'a.png')
            Image.new('RGB', (50, 100), 'white').save(path)
            out = os.path.join(tmp, 'out.html')
            write_html([path], out)
            with open(out, encoding='utf-8') as fh:
                content = fh.read()
            self.assertNotIn('<script', content.lower())
            self.assertNotIn('javascript:', content.lower())

    def test_html_uses_data_uris(self):
        """HTML output should embed images as base64 data URIs."""
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'a.png')
            Image.new('RGB', (50, 100), 'white').save(path)
            out = os.path.join(tmp, 'out.html')
            write_html([path], out)
            with open(out, encoding='utf-8') as fh:
                content = fh.read()
            self.assertIn('data:image/jpeg;base64,', content)

    def test_html_has_chapter_navigation(self):
        """HTML output should include a chapter navigation sidebar with toggle."""
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i in range(4):
                path = os.path.join(tmp, f'p{i}.png')
                Image.new('RGB', (50, 100), 'white').save(path)
                paths.append(path)

            chapters = [
                {'number': 1, 'title': 'Beginning', 'start_page': 1},
                {'number': 2, 'title': 'Middle', 'start_page': 3},
            ]
            out = os.path.join(tmp, 'out.html')
            write_html(paths, out, chapters=chapters)
            with open(out, encoding='utf-8') as fh:
                content = fh.read()
            self.assertIn('Chapters', content)
            self.assertIn('toc-toggle', content)  # checkbox toggle
            self.assertIn('toc-btn', content)     # open button
            self.assertIn('toc-close', content)   # close button
            self.assertIn('href="#page1"', content)
            self.assertIn('href="#page3"', content)
            self.assertIn('Ch 1: Beginning', content)
            self.assertIn('Ch 2: Middle', content)


class TestDownloadManager(unittest.TestCase):
    def test_range_filters(self):
        api = MagicMock()
        api.get_chapter_pages.return_value = []
        dm = DownloadManager(api, work_dir='.')
        chapters = [Chapter({'chapter_number': n}) for n in [1, 2, 5, 884.1, 10]]
        outcome = dm.download_range('m', 'm', chapters, 2, 10, '.', group_size=1)
        self.assertEqual(outcome['total_chapters'], 3)

    def test_no_chapters_selected(self):
        dm = DownloadManager(MagicMock(), work_dir='.')
        outcome = dm.download_chapters('m', 'm', [], '.', group_size=20)
        self.assertFalse(outcome['success'])
        self.assertIn('no chapters selected', outcome['errors'])

    def test_result_carries_timing_fields(self):
        """A batch result must expose per-group and total timing for the log."""
        api = MagicMock()
        api.get_chapter_pages.return_value = []
        api.download_image.return_value = False
        bd = BatchDownloader(api, work_dir='.')
        outcome = bd.download('m', 'm', [Chapter({'chapter_number': 1}), Chapter({'chapter_number': 2})],
                              '.', group_size=2)
        self.assertFalse(outcome['success'])
        self.assertIn('seconds', outcome)
        self.assertIn('started_at', outcome)
        self.assertIn('finished_at', outcome)
        self.assertIn('group_times', outcome)
        self.assertEqual(len(outcome['group_times']), 1)
        self.assertGreaterEqual(outcome['seconds'], 0.0)

    def test_queue_status(self):
        q = DownloadQueue()
        q.add('m', [], '.', 20)
        q.items[0]['status'] = 'done'
        self.assertEqual(q.status()['done'], 1)
        self.assertEqual(q.status()['pending'], 0)


class TestApiManager(unittest.TestCase):
    def test_search_returns_manga_objects(self):
        api = APIManager()
        with patch.object(api.scraper, 'search', return_value={'results': [
                {'id': 'x', 'title': 'X', 'chapter_count': 3}]}):
            results = api.search('x')
        self.assertEqual(len(results), 1)
        self.assertIsInstance(results[0], Manga)
        self.assertEqual(results[0].title, 'X')

    def test_search_network_error_returns_empty(self):
        api = APIManager()
        with patch.object(api.scraper, 'search', side_effect=RuntimeError('boom')):
            self.assertEqual(api.search('x'), [])

    def test_chapters_network_error_returns_empty(self):
        api = APIManager()
        with patch.object(api.scraper, 'get_chapters', return_value={
                'chapters': [], 'error': 'boom'}):
            self.assertEqual(api.get_chapters('x'), [])


# ---------------------------------------------------------------- live tests
@unittest.skipUnless(LIVE, 'set LIVE=1 to run network tests')
class TestLive(unittest.TestCase):
    """Real round trips against olympustaff.com."""

    MANGA_SLUG = 'regressing-as-the-reincarnated-bastard-of-the-sword-clan'
    MANGA_TITLE = 'Regressing as the Reincarnated Bastard of the Sword Clan'

    @classmethod
    def setUpClass(cls):
        cls.api = APIManager()

    def test_search(self):
        results = self.api.search('Regressing as the Reincarnated')
        self.assertTrue(results)
        self.assertEqual(results[0].id, self.MANGA_SLUG)

    def test_details(self):
        details = self.api.get_manga_details(self.MANGA_SLUG)
        self.assertEqual(details.title, self.MANGA_TITLE)
        self.assertGreater(details.chapter_count, 0)

    def test_all_chapters(self):
        chapters = self.api.get_chapters(self.MANGA_SLUG, all_chapters=True)
        self.assertGreater(len(chapters), 50)  # 117 chapters total
        numbers = [c.chapter_number for c in chapters]
        self.assertEqual(numbers, sorted(numbers))

    def test_chapter_pages_and_download(self):
        import tempfile
        from PIL import Image
        pages = self.api.get_chapter_pages(self.MANGA_SLUG, 1)
        self.assertTrue(pages)
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, 'p.webp')
            self.assertTrue(self.api.download_image(pages[0]['image_url'], target))
            with Image.open(target) as image:
                self.assertGreater(image.size[1], 0)

    def test_download_to_pdf(self):
        import tempfile
        chapters = self.api.get_chapters(self.MANGA_SLUG, all_chapters=True)
        # Use middle 2 chapters
        mid = len(chapters) // 2
        selected = chapters[mid:mid+2]
        with tempfile.TemporaryDirectory() as tmp:
            out = DownloadManager(self.api, work_dir=tmp)
            result = out.download_chapters(self.MANGA_TITLE, self.MANGA_SLUG,
                                           selected, tmp, group_size=2)
            self.assertTrue(result['success'])
            self.assertEqual(len(result['files']), 1)

    def test_download_to_html(self):
        import tempfile
        chapters = self.api.get_chapters(self.MANGA_SLUG, all_chapters=True)
        # Use middle 2 chapters
        mid = len(chapters) // 2
        selected = chapters[mid:mid+2]
        with tempfile.TemporaryDirectory() as tmp:
            out = DownloadManager(self.api, work_dir=tmp)
            result = out.download_chapters(self.MANGA_TITLE, self.MANGA_SLUG,
                                           selected, tmp, group_size=2, fmt='html')
            self.assertTrue(result['success'])
            self.assertEqual(len(result['files']), 1)
            self.assertTrue(result['files'][0].endswith('.html'))



class TestImageProxy(unittest.TestCase):
    """Unit tests for ImageProxyManager and cloud compression features."""

    def test_photon_url_generation(self):
        cfg = ImageProxyConfig(enabled=True, provider='photon', quality=75, max_width=1200)
        mgr = ImageProxyManager(cfg)
        url = 'https://olympustaff.com/uploads/manga/ch1/01.webp'
        proxied = mgr.get_proxied_url(url)
        self.assertTrue(proxied.startswith('https://i'))
        self.assertIn('.wp.com/olympustaff.com/uploads/manga/ch1/01.webp', proxied)
        self.assertIn('quality=75', proxied)
        self.assertIn('strip=all', proxied)
        self.assertIn('w=1200', proxied)

    def test_photon_domain_sharding(self):
        cfg = ImageProxyConfig(enabled=True, provider='photon')
        mgr = ImageProxyManager(cfg)
        url = 'https://olympustaff.com/uploads/manga/ch1/01.webp'
        shards = []
        for _ in range(4):
            u = mgr.get_proxied_url(url)
            # extract i{0..3}
            m = re.search(r'https://i(\d)\.wp\.com', u)
            self.assertIsNotNone(m)
            shards.append(int(m.group(1)))
        self.assertEqual(shards, [0, 1, 2, 3])

    def test_custom_url_generation(self):
        template = 'https://my-worker.workers.dev/?url={url}&quality={quality}&w={width}'
        cfg = ImageProxyConfig(enabled=True, provider='custom', quality=80, max_width=1000,
                               custom_url_template=template)
        mgr = ImageProxyManager(cfg)
        url = 'https://olympustaff.com/img.jpg'
        proxied = mgr.get_proxied_url(url)
        self.assertEqual(proxied,
                         'https://my-worker.workers.dev/?url=https://olympustaff.com/img.jpg&quality=80&w=1000')

    def test_direct_and_disabled(self):
        url = 'https://olympustaff.com/img.jpg'
        # provider='direct'
        mgr1 = ImageProxyManager(ImageProxyConfig(enabled=True, provider='direct'))
        self.assertEqual(mgr1.get_proxied_url(url), url)
        # enabled=False
        mgr2 = ImageProxyManager(ImageProxyConfig(enabled=False, provider='photon'))
        self.assertEqual(mgr2.get_proxied_url(url), url)

    def test_image_signature_validation(self):
        self.assertTrue(is_valid_image_bytes(b'\xff\xd8\xff\xe0\x00\x10JFIF'))
        self.assertTrue(is_valid_image_bytes(b'RIFF\x20\x00\x00\x00WEBPVP8 '))
        self.assertTrue(is_valid_image_bytes(b'\x89PNG\r\n\x1a\n\x00\x00\x00\r'))
        # Reject HTML / error payloads
        self.assertFalse(is_valid_image_bytes(b'<!DOCTYPE html><html>'))
        self.assertFalse(is_valid_image_bytes(b'{"error": "forbidden"}'))
        self.assertFalse(is_valid_image_bytes(b''))

    def test_api_manager_proxy_configuration(self):
        api = APIManager()
        self.assertTrue(api.proxy_manager.config.enabled)
        self.assertEqual(api.proxy_manager.config.provider, 'photon')
        self.assertEqual(api.proxy_manager.config.quality, 60)
        self.assertEqual(api.proxy_manager.config.max_width, 650)

        api.configure_proxy(enabled=False, provider='direct', quality=90, max_width=800)
        self.assertFalse(api.proxy_manager.config.enabled)
        self.assertEqual(api.proxy_manager.config.provider, 'direct')
        self.assertEqual(api.proxy_manager.config.quality, 90)
        self.assertEqual(api.proxy_manager.config.max_width, 800)

    @patch('requests.Session.get')
    def test_fallback_to_direct_on_proxy_failure(self, mock_get):
        import tempfile
        # First call (proxy) returns 502 Bad Gateway
        # Second call (direct fallback) returns 200 OK with valid JPEG bytes
        resp_proxy_fail = MagicMock()
        resp_proxy_fail.status_code = 502

        resp_direct_ok = MagicMock()
        resp_direct_ok.status_code = 200
        # Valid JPEG magic bytes + padding
        valid_jpeg = b'\xff\xd8\xff\xe0\x00\x10JFIF' + b'\x00' * 1024
        resp_direct_ok.iter_content = MagicMock(return_value=[valid_jpeg])

        mock_get.side_effect = [resp_proxy_fail, resp_direct_ok]

        mgr = ImageProxyManager(ImageProxyConfig(enabled=True, provider='photon'))
        session = MagicMock()
        session.get = mock_get

        with tempfile.NamedTemporaryFile(delete=False) as f:
            dest = f.name
        try:
            ok, size, proxied = mgr.download_image(session, 'https://olympustaff.com/img.jpg', dest, retries=0)
            self.assertTrue(ok)
            self.assertFalse(proxied)  # Fell back to direct!
            self.assertEqual(size, len(valid_jpeg))
            self.assertEqual(mgr.direct_images_count, 1)
        finally:
            if os.path.exists(dest):
                os.remove(dest)


if __name__ == '__main__':
    unittest.main(verbosity=2)
