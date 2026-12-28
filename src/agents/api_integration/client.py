"""
API Integration Agent - olympustaff.com web scraper

Real scraping implementation for https://olympustaff.com (Team-X).

Verified site structure:
  Search : GET /search?keyword={query}          -> div.tx-grid > a.tx-card
  Series : GET /series/{slug}                   -> h1, meta og:*, div.info items
  Chapters: GET /series/{slug}?page=N           -> div.chapter-card > a.chapter-link
  Reader : GET /series/{slug}/{chapter}         -> img.manga-chapter-img (src .../uploads/.../*.webp)
"""

import time
import re
from typing import Dict, List, Any, Optional
from datetime import datetime, timedelta

import requests
from bs4 import BeautifulSoup
from urllib.parse import quote

try:
    from .image_proxy import ImageProxyManager, ImageProxyConfig
except ImportError:
    from agents.api_integration.image_proxy import ImageProxyManager, ImageProxyConfig

BASE_URL = 'https://olympustaff.com'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')


class Manga:
    """Manga data model."""

    def __init__(self, data: Dict[str, Any]):
        self.id: str = data.get('id', '')
        self.title: str = data.get('title', '')
        self.url: str = data.get('url', '')
        self.cover_image: str = data.get('cover_image', '')
        self.source: str = data.get('source', BASE_URL)
        self.description: str = data.get('description', '')
        self.author: str = data.get('author', '')
        self.status: str = data.get('status', '')
        self.type: str = data.get('type', '')
        self.rating: Optional[float] = data.get('rating')
        self.ratings_count: int = data.get('ratings_count', 0)
        self.tags: List[str] = data.get('tags', [])
        self.chapter_count: int = data.get('chapter_count', 0)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'title': self.title,
            'url': self.url,
            'cover_image': self.cover_image,
            'source': self.source,
            'description': self.description,
            'author': self.author,
            'status': self.status,
            'type': self.type,
            'rating': self.rating,
            'ratings_count': self.ratings_count,
            'tags': self.tags,
            'chapter_count': self.chapter_count,
        }

    def __repr__(self) -> str:
        return f'<Manga {self.id} "{self.title}" chapters={self.chapter_count}>'


class Chapter:
    """Chapter data model."""

    def __init__(self, data: Dict[str, Any]):
        self.id: str = data.get('id', '')
        self.manga_id: str = data.get('manga_id', '')
        self.chapter_number: Any = data.get('chapter_number', 0)
        self.title: str = data.get('title', '')
        self.url: str = data.get('url', '')
        self.date: str = data.get('date', '')

    def to_dict(self) -> Dict[str, Any]:
        return {
            'id': self.id,
            'manga_id': self.manga_id,
            'chapter_number': self.chapter_number,
            'title': self.title,
            'url': self.url,
            'date': self.date,
        }

    def __repr__(self) -> str:
        return f'<Chapter {self.chapter_number} "{self.title}">'


class WebScraper:
    """Scrapes olympustaff.com for search, manga info, chapters and page images."""

    def __init__(self, base_url: str = BASE_URL, cache_ttl: int = 600, delay: float = 0.0,
                 proxy_config: Optional[ImageProxyConfig] = None):
        self.base_url = base_url.rstrip('/')
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': USER_AGENT,
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9,ar;q=0.8',
        })
        self.cache: Dict[str, Dict[str, Any]] = {}
        self.cache_ttl = cache_ttl
        self.delay = delay
        self.proxy_manager = ImageProxyManager(proxy_config)

    # ------------------------------------------------------------------ helpers
    def _throttle(self) -> None:
        if self.delay > 0:
            time.sleep(self.delay)

    def _fetch(self, url: str, use_cache: bool = True, retries: int = 2) -> Optional[str]:
        """GET a page and return its HTML text (or None on failure)."""
        key = f'html::{url}'
        if use_cache and key in self.cache:
            entry = self.cache[key]
            if datetime.now() < datetime.fromisoformat(entry['expires']):
                return entry['data']

        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                self._throttle()
                resp = self.session.get(url, timeout=60)
                resp.raise_for_status()
                text = resp.text
                if use_cache:
                    self.cache[key] = {
                        'data': text,
                        'expires': (datetime.now() + timedelta(seconds=self.cache_ttl)).isoformat(),
                    }
                return text
            except Exception as exc:  # noqa: BLE001 - small app, log everything
                last_err = exc
                time.sleep(1.0 + attempt)

        print(f'Fetch failed for {url}: {last_err}')
        return None

    def _soup(self, url: str, use_cache: bool = True, retries: int = 2) -> Optional[BeautifulSoup]:
        html = self._fetch(url, use_cache=use_cache, retries=retries)
        if html is None:
            return None
        return BeautifulSoup(html, 'html.parser')

    @staticmethod
    def _clean(text: str) -> str:
        return re.sub(r'\s+', ' ', text or '').strip()

    @staticmethod
    def _slug(url: str) -> str:
        match = re.search(r'/series/([^/?#]+)', url or '')
        return match.group(1) if match else ''

    # ------------------------------------------------------------------ search
    def search(self, query: str, page: int = 1) -> Dict[str, Any]:
        """Search manga by keyword. Returns {'results': [...], 'page': int}."""
        url = f'{self.base_url}/search?keyword={quote(query)}&page={page}'
        soup = self._soup(url)
        if soup is None:
            return {'results': [], 'page': page, 'error': 'network'}

        results = self.parse_search_results(str(soup))
        return {'results': results, 'page': page, 'total_hint': len(results)}

    def parse_search_results(self, html: str) -> List[Dict[str, Any]]:
        """Parse a search results page into raw manga dicts."""
        soup = BeautifulSoup(html, 'html.parser')
        results: List[Dict[str, Any]] = []

        for card in soup.select('a.tx-card'):
            href = card.get('href', '')
            slug = self._slug(href) or href.rstrip('/').split('/')[-1]
            if not slug:
                continue

            title_el = card.select_one('.tx-card-title')
            title = (self._clean(title_el.get_text()) if title_el
                     else slug.replace('-', ' ').title())

            img = card.select_one('.tx-card-poster img')
            cover = self._abs(img.get('src') or img.get('data-src') or '') if img else ''

            chapter_count = 0
            badge = card.select_one('.tx-badge')
            if badge:
                match = re.search(r'(\d[\d,]*)', badge.get_text())
                if match:
                    chapter_count = int(match.group(1).replace(',', ''))

            type_el = card.select_one('.tx-type')
            type_text = self._clean(type_el.get_text()) if type_el else ''

            results.append({
                'id': slug,
                'title': title,
                'url': href or f'{self.base_url}/series/{slug}',
                'cover_image': cover,
                'source': self.base_url,
                'type': type_text,
                'chapter_count': chapter_count,
                'description': '',
                'author': '',
                'status': '',
                'rating': None,
                'ratings_count': 0,
                'tags': [],
            })

        return results

    # ------------------------------------------------------------------ details
    def get_manga_details(self, slug: str) -> Dict[str, Any]:
        """Fetch title, cover, description, author, status, type, genres, chapter count."""
        url = f'{self.base_url}/series/{slug}'
        soup = self._soup(url)
        if soup is None:
            return {'error': 'network'}

        def meta(prop: str) -> str:
            tag = soup.find('meta', attrs={'property': prop}) or soup.find('meta', attrs={'name': prop})
            return self._clean(tag.get('content', '')) if tag else ''

        title = ''
        h1 = soup.find('h1')
        if h1:
            title = self._clean(h1.get_text())
        if not title:
            title = meta('og:title') or slug.replace('-', ' ').title()

        cover = self._abs(meta('og:image'))
        description = meta('og:description') or meta('description')

        author = ''
        status = ''
        type_text = ''
        ratings_count = 0
        rating = None
        genres: List[str] = []

        # div.full-list-info holds "النوع: / الحالة: / الرسام: / التقييمات:" rows
        for block in soup.select('div.full-list-info'):
            smalls = block.find_all('small')
            if not smalls:
                continue
            label = self._clean(smalls[0].get_text())
            value = self._clean(block.find('a').get_text()) if block.find('a') else ''
            if label.startswith('\u0627\u0644\u0631\u0633\u0627\u0645'):  # الرسام (artist/author)
                author = value
            elif label.startswith('\u0627\u0644\u062d\u0627\u0644\u0629'):  # الحالة (status)
                status = value
            elif label.startswith('\u0627\u0644\u0646\u0648\u0639'):  # النوع (type)
                type_text = value

        rating_el = soup.find(id='average_rating')
        if rating_el:
            m = re.search(r'([\d.]+)\s*/', rating_el.get_text())
            if m:
                try:
                    rating = float(m.group(1))
                except ValueError:
                    rating = None
        count_el = soup.find(id='rating_count')
        if count_el:
            try:
                ratings_count = int(self._clean(count_el.get_text()).replace(',', ''))
            except ValueError:
                ratings_count = 0

        for a in soup.select('div.review-author-info a.subtitle'):
            genre = self._clean(a.get_text())
            if genre:
                genres.append(genre)

        chapter_count = self._estimate_chapter_count(soup, slug)

        return {
            'id': slug,
            'title': title,
            'url': url,
            'cover_image': cover,
            'source': self.base_url,
            'description': description,
            'author': author,
            'status': status,
            'type': type_text,
            'rating': rating,
            'ratings_count': ratings_count,
            'tags': genres,
            'chapter_count': chapter_count,
        }

    def _estimate_chapter_count(self, soup: BeautifulSoup, slug: str) -> int:
        """Estimate total chapters from the pagination widget."""
        pages = [1]
        for a in soup.select('ul.pagination a.page-link'):
            m = re.search(r'page=(\d+)', a.get('href', ''))
            if m:
                pages.append(int(m.group(1)))
        per_page = len(soup.select('div.chapter-card'))
        total = max(pages) * max(per_page, 1)
        return total

    # ------------------------------------------------------------------ chapters
    def get_chapters(self, slug: str, page: int = 1) -> List[Dict[str, Any]]:
        """Fetch one page of chapters for a manga."""
        url = f'{self.base_url}/series/{slug}'
        if page and page > 1:
            url += f'?page={page}'
        soup = self._soup(url)
        if soup is None:
            return []
        return self.parse_chapters(str(soup), slug)

    def parse_chapters(self, html: str, slug: str) -> List[Dict[str, Any]]:
        """Parse a series listing page into raw chapter dicts."""
        soup = BeautifulSoup(html, 'html.parser')
        chapters: List[Dict[str, Any]] = []

        for card in soup.select('div.chapter-card'):
            link = card.select_one('a.chapter-link')
            if not link:
                continue
            href = link.get('href', '')

            # Chapter numbers can be integers (921) or decimals (884.1)
            num = card.get('data-number')
            if not num:
                match = re.search(r'/(\d+(?:\.\d+)?)(?:[/?#]|$)', href)
                num = match.group(1) if match else ''
            if num == '':
                continue
            try:
                number: Any = float(num) if '.' in num else int(num)
                if isinstance(number, float) and number.is_integer():
                    number = int(number)
            except ValueError:
                continue

            title_el = card.select_one('.chapter-title') or card.select_one('.chapter-number')
            title = self._clean(title_el.get_text()) if title_el else f'Chapter {number}'

            date_el = card.select_one('.chapter-date span')
            date = self._clean(date_el.get_text()) if date_el else ''

            chapters.append({
                'id': f'{slug}-{num}',
                'manga_id': slug,
                'chapter_number': number,
                'title': f'Chapter {number}: {title}',
                'url': href,
                'date': date,
            })

        chapters.sort(key=lambda c: c['chapter_number'])
        return chapters

    def get_all_chapters(self, slug: str, max_pages: int = 100, progress=None) -> List[Dict[str, Any]]:
        """Walk every pagination page and return all chapters for a manga."""
        all_chapters: List[Dict[str, Any]] = []
        seen: set = set()
        page = 1
        empty_streak = 0

        while page <= max_pages:
            batch = self.get_chapters(slug, page)
            fresh = [c for c in batch if c['chapter_number'] not in seen]
            for c in fresh:
                seen.add(c['chapter_number'])
            all_chapters.extend(fresh)

            if progress:
                progress(page, len(all_chapters))

            if not batch:
                empty_streak += 1
                if empty_streak >= 2:
                    break
            else:
                empty_streak = 0

            if not fresh:
                break
            page += 1

        all_chapters.sort(key=lambda c: c['chapter_number'])
        return all_chapters

    # ------------------------------------------------------------------ reader
    def get_chapter_pages(self, slug: str, chapter_number: int) -> List[Dict[str, Any]]:
        """Return the ordered list of page images for a chapter."""
        url = f'{self.base_url}/series/{slug}/{chapter_number}'
        soup = self._soup(url, use_cache=False)
        if soup is None:
            return []

        pages: List[Dict[str, Any]] = []
        for index, img in enumerate(soup.select('img.manga-chapter-img'), start=1):
            src = img.get('src') or img.get('data-src') or ''
            if not src:
                continue
            pages.append({
                'page_number': index,
                'image_url': self._abs(src),
            })

        if not pages:
            # Fallback: any uploads/webp|jpg|png image on the page
            for match in re.finditer(r'(https://[^"\'\s]*uploads/[^"\'\s]+\.(?:webp|jpg|jpeg|png))',
                                     str(soup)):
                pages.append({'page_number': len(pages) + 1, 'image_url': match.group(1)})
        return pages

    def download_image(self, image_url: str, dest_path: str, retries: int = 2) -> bool:
        """Download a single image to dest_path using edge compression proxy with fallback."""
        self._throttle()
        ok, _size, _proxied = self.proxy_manager.download_image(
            self.session, image_url, dest_path, referer=self.base_url, retries=retries)
        return ok

    def _abs(self, src: str) -> str:
        if not src:
            return ''
        if src.startswith('//'):
            return 'https:' + src
        if src.startswith('http'):
            return src
        return f'{self.base_url}/{src.lstrip("/")}'

    def clear_cache(self) -> None:
        self.cache.clear()


class APIManager:
    """Facade used by the GUI and downloader."""

    def __init__(self, cache_ttl: int = 600, delay: float = 0.0,
                 proxy_config: Optional[ImageProxyConfig] = None):
        self.scraper = WebScraper(cache_ttl=cache_ttl, delay=delay, proxy_config=proxy_config)
        self._manga_cache: Dict[str, Dict[str, Any]] = {}
        self._chapters_cache: Dict[str, List[Dict[str, Any]]] = {}

    @property
    def proxy_manager(self) -> ImageProxyManager:
        return self.scraper.proxy_manager

    def configure_proxy(self, enabled: bool = True, provider: str = 'photon',
                        quality: int = 75, max_width: int = 1200,
                        custom_url_template: str = '') -> None:
        """Configure edge compression CDN / proxy settings."""
        self.scraper.proxy_manager.config = ImageProxyConfig(
            enabled=enabled,
            provider=provider,
            quality=quality,
            max_width=max_width,
            custom_url_template=custom_url_template,
        )

    def get_proxy_stats(self) -> str:
        """Return bandwidth savings summary."""
        return self.scraper.proxy_manager.get_stats_summary()

    def search(self, query: str, page: int = 1) -> List[Manga]:
        """Search for manga and return a list of Manga objects."""
        try:
            data = self.scraper.search(query, page)
            return [Manga(r) for r in data.get('results', [])]
        except Exception as exc:  # noqa: BLE001
            print(f'Search failed: {exc}')
            return []

    def get_manga_details(self, slug: str) -> Manga:
        """Get manga details by slug/id."""
        if slug in self._manga_cache:
            return Manga(self._manga_cache[slug])
        data = self.scraper.get_manga_details(slug)
        if 'error' in data:
            raise Exception(data['error'])
        self._manga_cache[slug] = data
        return Manga(data)

    def get_chapters(self, slug: str, all_chapters: bool = False,
                     progress=None, page: int = 1) -> List[Chapter]:
        """Get chapters. all_chapters=True walks every pagination page."""
        try:
            if all_chapters:
                raw = self.scraper.get_all_chapters(slug, progress=progress)
            else:
                raw = self.scraper.get_chapters(slug, page)
            return [Chapter(c) for c in raw]
        except Exception as exc:  # noqa: BLE001
            print(f'Failed to get chapters: {exc}')
            return []

    def get_chapter_pages(self, slug: str, chapter_number: int) -> List[Dict[str, Any]]:
        """Return page image list for a chapter."""
        try:
            return self.scraper.get_chapter_pages(slug, chapter_number)
        except Exception as exc:  # noqa: BLE001
            print(f'Failed to get chapter pages: {exc}')
            return []

    def download_image(self, image_url: str, dest_path: str) -> bool:
        """Download one image."""
        return self.scraper.download_image(image_url, dest_path)

    def clear_cache(self) -> None:
        self._manga_cache.clear()
        self._chapters_cache.clear()
        self.scraper.clear_cache()
