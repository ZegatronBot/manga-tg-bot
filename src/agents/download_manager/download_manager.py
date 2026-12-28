"""
Download Manager Agent - real chapter downloader for olympustaff.com

Downloads chapter page images and writes them to a PDF (one PDF per file).
Supports single chapter, batch, ranges and grouping (e.g. 20 chapters per file).
"""

import io
import os
import re
import shutil
import time
from datetime import datetime
from typing import Callable, Dict, List, Any, Optional

from PIL import Image

ProgressCallback = Optional[Callable[[int, int, str], None]]


# JPEG quality for embedded images in PDF (75 balances file size and visual quality).
# Chroma subsampling (4:2:0) further reduces size with negligible quality loss for manga.
DEFAULT_JPEG_QUALITY = 75


def format_duration(seconds: Any) -> str:
    """Human readable duration: 95 -> '1m 35s', 3720 -> '1h 02m 00s'."""
    try:
        seconds = max(0.0, float(seconds))
    except (TypeError, ValueError):
        return '?'
    whole = int(round(seconds))
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f'{hours}h {minutes:02d}m {secs:02d}s'
    if minutes:
        return f'{minutes}m {secs:02d}s'
    return f'{secs}s'


def format_size(num_bytes: Any) -> str:
    """Human readable byte count."""
    try:
        size = float(num_bytes)
    except (TypeError, ValueError):
        return '?'
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024.0 or unit == 'GB':
            return f'{size:.1f} {unit}'
        size /= 1024.0
    return '?'


def safe_name(name: str) -> str:
    """Make a string safe for use as a file name."""
    cleaned = re.sub(r'[<>:"/\\|?*]', '_', name or '')
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().strip('.')
    return cleaned[:120] or 'untitled'


def format_number(num: Any) -> str:
    """Render a chapter number for file names (884 -> 0884, 884.1 -> 884-1)."""
    if isinstance(num, float):
        if num.is_integer():
            num = int(num)
        else:
            return str(num).replace('.', '-')
    return f'{int(num):04d}'


def write_pdf(pages: List[str], dest_path: str,
              quality: int = DEFAULT_JPEG_QUALITY) -> int:
    """Write one PDF page per image and return the page count written.

    Each image is embedded at its native resolution, recompressed as JPEG
    to keep the PDF reasonably sized without visible quality loss.
    """
    from reportlab.pdfgen import canvas as pdf_canvas
    from reportlab.lib.utils import ImageReader

    canvas = pdf_canvas.Canvas(dest_path)
    written = 0

    for path in pages:
        try:
            with Image.open(path) as image:
                width, height = image.size
                img_format = image.format
                if not width or not height:
                    continue

            canvas.setPageSize((width, height))
            if img_format == 'JPEG':
                # Embed JPEG directly: fast and preserves exact compressed size
                canvas.drawImage(path, 0, 0, width, height)
            else:
                with Image.open(path) as image:
                    image = image.convert('RGB')
                    buffer = io.BytesIO()
                    image.save(buffer, format='JPEG', quality=quality, optimize=True,
                               progressive=True, subsampling=2)
                    buffer.seek(0)
                canvas.drawImage(ImageReader(buffer), 0, 0, width, height, mask='auto')
            canvas.showPage()
            written += 1
        except Exception:
            continue

    canvas.save()
    return written


def write_html(pages: List[str], dest_path: str,
               quality: int = DEFAULT_JPEG_QUALITY,
               chapters: List[Dict[str, Any]] = None) -> int:
    """Write a self-contained HTML file with images embedded as base64 data URIs.

    No external files, no JavaScript. Includes a chapter navigation sidebar
    that can be toggled with a button. Clicking chapter links keeps the sidebar
    open; use the close button to dismiss it.
    Each entry in `chapters` should have: 'number', 'title', 'start_page'.
    """
    import base64
    from html import escape

    # Build chapter markers for navigation
    chapter_links = []
    if chapters:
        for ch in chapters:
            num = ch.get('number', '?')
            title = ch.get('title', '')
            start = ch.get('start_page', 1)
            label = f'Ch {num}: {title}' if title else f'Ch {num}'
            chapter_links.append((start, escape(label)))

    html_parts = [
        '<!DOCTYPE html>',
        '<html lang="en">',
        '<head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">',
        '<title>Manga</title>',
        '<style>',
        '  body { margin: 0; padding: 0; background: #1a1a1a; font-family: sans-serif; }',
        '  #toc-toggle { position: fixed; top: 0; left: 0; width: 0; height: 0;',
        '    opacity: 0; pointer-events: none; margin: 0; padding: 0; }',
        '  .toc-btn {',
        '    position: fixed; top: 12px; left: 12px; z-index: 9999;',
        '    background: #3a3b40; color: #fff; border: none; border-radius: 6px;',
        '    padding: 8px 14px; font-size: 13px; cursor: pointer; }',
        '  .toc-btn:hover { background: #4a4b50; }',
        '  .toc {',
        '    position: fixed; top: 0; left: 0; bottom: 0; width: 250px; max-width: 90vw;',
        '    background: #2a2b30; overflow-y: auto;',
        '    transform: translateX(-100%); transition: transform 0.3s ease;',
        '    z-index: 9998; }',
        '  body:has(#toc-toggle:checked) .toc { transform: translateX(0); }',
        '  body:has(#toc-toggle:checked) .content { margin-left: 250px; }',
        '  .toc-close {',
        '    display: block; padding: 12px 16px; color: #fff;',
        '    font-size: 16px; font-weight: bold; cursor: pointer;',
        '    border-bottom: 1px solid #3a3b40; }',
        '  .toc h3 { color: #fff; font-size: 14px; padding: 0 16px; margin: 0 0 8px 0; }',
        '  .chapter-link { display: block; color: #aaa; text-decoration: none; padding: 6px 16px;',
        '    font-size: 13px; border-bottom: 1px solid #3a3b40; }',
        '  .chapter-link:hover { background: #3a3b40; color: #fff; }',
        '  .content { padding: 12px; }',
        '  .page { display: block; width: 100%; height: auto; }',
        '  .page-label { color: #666; font-size: 12px; padding: 4px 8px; text-align: right; }',
        '</style>',
        '</head>',
        '<body>',
        '<label class="toc-btn" for="toc-toggle">&#9776; Chapters</label>',
        '<div class="toc">',
        '  <label class="toc-close" for="toc-toggle">&#10005;</label>',
        '  <h3>Chapters</h3>',
    ]

    if chapter_links:
        for start, label in chapter_links:
            html_parts.append(f'<a class="chapter-link" href="#page{start}">{label}</a>')
    html_parts.append('</div>')

    html_parts.append('<div class="content">')

    written = 0
    for index, path in enumerate(pages, start=1):
        try:
            with Image.open(path) as image:
                image = image.convert('RGB')
                width, height = image.size
                if not width or not height:
                    continue
                buffer = io.BytesIO()
                image.save(buffer, format='JPEG', quality=quality, optimize=True,
                           progressive=True, subsampling=2)
                buffer.seek(0)
                data = base64.b64encode(buffer.read()).decode('ascii')
                if not data:
                    continue
        except Exception:
            continue

        data_uri = f'data:image/jpeg;base64,{escape(data)}'
        html_parts.append(f'<div id="page{index}">')
        html_parts.append(f'<div class="page-label">Page {index}</div>')
        html_parts.append(f'<img class="page" src="{data_uri}" alt="Page {index}">')
        html_parts.append('</div>')
        written += 1

    html_parts.extend(['</div>', '<input type="checkbox" id="toc-toggle">', '</body>', '</html>'])

    with open(dest_path, 'w', encoding='utf-8') as fh:
        fh.write('\n'.join(html_parts))

    return written


class ChapterDownloader:
    """Downloads one chapter's pages and writes them into a single PDF."""

    def __init__(self, api_manager, work_dir: str):
        self.api = api_manager
        self.work_dir = work_dir

    def download(self, manga_slug: str, chapter: Any, dest_path: str,
                 progress: ProgressCallback = None,
                 fmt: str = 'pdf') -> Dict[str, Any]:
        """Download one chapter into dest_path (.pdf or .html)."""
        result = {
            'success': False,
            'chapter': getattr(chapter, 'chapter_number', chapter),
            'output': dest_path,
            'pages': 0,
            'size': 0,
            'error': None,
            'seconds': 0.0,
            'bytes_downloaded': 0,
        }

        chapter_num = getattr(chapter, 'chapter_number', chapter)
        started = time.time()
        tmp_dir = None
        try:
            if progress:
                progress(0, 0, f'Ch {chapter_num}: fetching page list')

            pages = self.api.get_chapter_pages(manga_slug, chapter_num)
            if not pages:
                result['seconds'] = time.time() - started
                result['error'] = f'No pages found for chapter {chapter_num}'
                return result

            total = len(pages)
            os.makedirs(os.path.dirname(os.path.abspath(dest_path)) or '.', exist_ok=True)

            tmp_dir = os.path.join(
                self.work_dir, f'{safe_name(manga_slug)}_{format_number(chapter_num)}')
            if os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)
            os.makedirs(tmp_dir, exist_ok=True)

            image_paths: List[str] = []
            bytes_downloaded = 0
            for page in pages:
                ext = os.path.splitext(page['image_url'])[1] or '.webp'
                target = os.path.join(tmp_dir, f'page_{page["page_number"]:03d}{ext}')
                if not os.path.exists(target):
                    if not self.api.download_image(page['image_url'], target):
                        continue
                    # Track bytes downloaded
                    bytes_downloaded += os.path.getsize(target)
                image_paths.append(target)
                if progress:
                    elapsed = time.time() - started
                    rate = len(image_paths) / elapsed if elapsed > 0 else 0.0
                    eta = format_duration((total - len(image_paths)) / rate) if rate > 0 else '?'
                    progress(len(image_paths), total,
                             f'Ch {chapter_num}: page {page["page_number"]}/{total}'
                             f'  |  {format_duration(elapsed)} elapsed  |  eta {eta}')

            if not image_paths:
                result['seconds'] = time.time() - started
                result['error'] = f'All page downloads failed for chapter {chapter_num}'
                return result

            if fmt == 'html':
                chapter_info = [{'number': chapter_num, 'title': getattr(chapter, 'title', ''),
                                  'start_page': 1}]
                written = write_html(image_paths, dest_path, chapters=chapter_info)
                if written == 0:
                    result['seconds'] = time.time() - started
                    result['error'] = f'HTML writing failed for chapter {chapter_num}'
                    return result
            else:
                written = write_pdf(image_paths, dest_path)
                if written == 0:
                    result['seconds'] = time.time() - started
                    result['error'] = f'PDF writing failed for chapter {chapter_num}'
                    return result

            result['success'] = True
            result['pages'] = written
            result['size'] = os.path.getsize(dest_path)
            result['bytes_downloaded'] = sum(os.path.getsize(p) for p in image_paths if os.path.exists(p))
            result['seconds'] = time.time() - started

        except Exception as exc:  # noqa: BLE001
            result['error'] = str(exc)
            result['seconds'] = time.time() - started
        finally:
            if tmp_dir and os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)

        return result


class BatchDownloader:
    """Downloads several chapters, optionally grouping them into shared PDFs."""

    def __init__(self, api_manager, work_dir: str):
        self.chapter_downloader = ChapterDownloader(api_manager, work_dir)
        self.work_dir = work_dir

    def group_chapters(self, chapters: List[Any], group_size: int = 1) -> List[List[Any]]:
        """Split a chapter list into groups of group_size."""
        if group_size <= 1:
            return [[c] for c in chapters]
        return [chapters[i:i + group_size] for i in range(0, len(chapters), group_size)]

    def group_name(self, manga_title: str, group: List[Any], fmt: str = 'pdf') -> str:
        """Build the output file name for a group of chapters."""
        first = format_number(getattr(group[0], 'chapter_number', group[0]))
        last = format_number(getattr(group[-1], 'chapter_number', group[-1]))
        name = safe_name(manga_title)
        ext = '.pdf' if fmt == 'pdf' else '.html'
        if first == last:
            return f'{name}_Ch_{first}{ext}'
        return f'{name}_Ch_{first}-{last}{ext}'

    def download(self, manga_title: str, slug: str, chapters: List[Any], output_dir: str,
                 group_size: int = 20, progress: ProgressCallback = None,
                 fmt: str = 'pdf') -> Dict[str, Any]:
        """Download chapters as PDF or HTML, grouping chapters per file."""
        result = {
            'success': False,
            'manga': manga_title,
            'format': fmt,
            'group_size': group_size,
            'total_chapters': len(chapters),
            'total_groups': 0,
            'completed_groups': 0,
            'failed_groups': 0,
            'files': [],
            'errors': [],
            'started_at': None,
            'finished_at': None,
            'seconds': 0.0,
            'group_times': [],
            'bytes_downloaded': 0,
            'proxy_stats': '',
        }
        if not chapters:
            result['errors'].append('no chapters selected')
            return result

        groups = self.group_chapters(chapters, group_size)
        result['total_groups'] = len(groups)
        os.makedirs(output_dir, exist_ok=True)

        # Reset proxy stats for this download session
        if hasattr(self.chapter_downloader.api, 'proxy_manager'):
            self.chapter_downloader.api.proxy_manager.reset_stats()

        started = time.time()
        result['started_at'] = datetime.now().isoformat(timespec='seconds')

        for group_index, group in enumerate(groups, start=1):
            group_started = time.time()
            dest_path = os.path.join(output_dir, self.group_name(manga_title, group, fmt))
            error = None
            group_bytes = 0

            if group_size <= 1:
                outcome = self.chapter_downloader.download(
                    slug, group[0], dest_path, progress, fmt)
                if outcome['success']:
                    result['files'].append(dest_path)
                    result['completed_groups'] += 1
                    group_bytes = outcome.get('bytes_downloaded', 0)
                else:
                    result['failed_groups'] += 1
                    error = outcome.get('error') or 'unknown error'
                    result['errors'].append(error)
            else:
                ok, error, group_dl_bytes = self._download_group(slug, group, dest_path, progress, fmt)
                if ok:
                    result['files'].append(dest_path)
                    result['completed_groups'] += 1
                    # Use actual bytes downloaded for this group
                    group_bytes = group_dl_bytes
                else:
                    result['failed_groups'] += 1
                    result['errors'].append(f'group {group_index} failed: '
                                            f'{error or "unknown error"}')

            group_seconds = time.time() - group_started
            elapsed = time.time() - started
            done = result['completed_groups'] + result['failed_groups']
            remaining_groups = len(groups) - done
            average = elapsed / done if done else 0.0
            eta = (format_duration(average * remaining_groups) if remaining_groups
                   else 'final group')

            file_name = os.path.basename(dest_path)
            size = os.path.getsize(dest_path) if os.path.exists(dest_path) else 0
            result['group_times'].append({
                'group': group_index,
                'file': file_name,
                'chapters': [getattr(c, 'chapter_number', c) for c in group],
                'seconds': group_seconds,
                'bytes': size,
                'download_bytes': group_bytes,
                'error': error,
            })
            result['bytes_downloaded'] += group_bytes

            if progress:
                status = 'done' if not error else f'failed ({error})'
                progress(group_index, len(groups),
                         f'Group {group_index}/{len(groups)} {status} in '
                         f'{format_duration(group_seconds)} -> {file_name} '
                         f'({format_size(size)})'
                         f'  |  {format_duration(elapsed)} elapsed  |  eta {eta}')

        result['seconds'] = time.time() - started
        result['finished_at'] = datetime.now().isoformat(timespec='seconds')
        result['success'] = result['failed_groups'] == 0
        if hasattr(self.chapter_downloader.api, 'get_proxy_stats'):
            result['proxy_stats'] = self.chapter_downloader.api.get_proxy_stats()
        return result

    def _download_group(self, manga_slug: str, group: List[Any], dest_path: str,
                        progress: ProgressCallback, fmt: str = 'pdf'):
        """Download every chapter in the group into one PDF or HTML.

        Returns (written: bool, error: str|None, bytes_downloaded: int).
        """
        chapters_dir = os.path.join(
            self.work_dir,
            f'_group_{safe_name(manga_slug)}_{format_number(getattr(group[0], "chapter_number", group[0]))}')
        if os.path.isdir(chapters_dir):
            shutil.rmtree(chapters_dir, ignore_errors=True)
        os.makedirs(chapters_dir, exist_ok=True)

        collected: List[str] = []
        bytes_downloaded = 0
        started = time.time()
        # Track chapter boundaries for HTML navigation
        chapter_info: List[Dict[str, Any]] = []
        page_counter = 0
        try:
            for chapter in group:
                num = getattr(chapter, 'chapter_number', chapter)
                title = getattr(chapter, 'title', '')
                pages = self.chapter_downloader.api.get_chapter_pages(manga_slug, num)
                if not pages:
                    continue

                # Record chapter start page (1-indexed)
                chapter_info.append({
                    'number': num,
                    'title': title,
                    'start_page': page_counter + 1,
                })

                for page in pages:
                    ext = os.path.splitext(page['image_url'])[1] or '.webp'
                    target = os.path.join(
                        chapters_dir,
                        f'{format_number(num)}_{page["page_number"]:03d}{ext}')
                    if os.path.exists(target):
                        collected.append(target)
                        page_counter += 1
                        continue
                    if self.chapter_downloader.api.download_image(page['image_url'], target):
                        collected.append(target)
                        bytes_downloaded += os.path.getsize(target)
                        page_counter += 1
                    if progress:
                        elapsed = time.time() - started
                        progress(len(collected), 0,
                                 f'Group ch {num} page {page["page_number"]}'
                                 f'  |  {format_duration(elapsed)} elapsed')

            if not collected:
                return False, 'no pages downloaded', bytes_downloaded

            collected.sort()
            if fmt == 'html':
                written = write_html(collected, dest_path, chapters=chapter_info)
                if written == 0:
                    return False, 'HTML writing failed', bytes_downloaded
            else:
                written = write_pdf(collected, dest_path)
                if written == 0:
                    return False, 'PDF writing failed', bytes_downloaded
            return True, None, bytes_downloaded
        except Exception as exc:  # noqa: BLE001
            return False, str(exc), bytes_downloaded
        finally:
            shutil.rmtree(chapters_dir, ignore_errors=True)


class DownloadQueue:
    """Simple sequential download queue."""

    def __init__(self):
        self.items: List[Dict[str, Any]] = []
        self.running = False

    def add(self, manga_title: str, slug: str, chapters: List[Any], output_dir: str,
            group_size: int = 20, fmt: str = 'pdf') -> None:
        self.items.append({
            'manga': manga_title,
            'slug': slug,
            'chapters': chapters,
            'output_dir': output_dir,
            'group_size': group_size,
            'format': fmt,
            'status': 'pending',
            'result': None,
        })

    def clear(self) -> None:
        self.items.clear()

    def status(self) -> Dict[str, int]:
        counts = {'pending': 0, 'running': 0, 'done': 0, 'failed': 0}
        for item in self.items:
            counts[item['status']] = counts.get(item['status'], 0) + 1
        return counts

    def run(self, batch_downloader: 'BatchDownloader',
            progress: ProgressCallback = None) -> Dict[str, Any]:
        """Process the whole queue sequentially."""
        summary = {'completed': 0, 'failed': 0, 'tasks': [], 'seconds': 0.0,
                   'group_times': []}
        started = time.time()
        self.running = True
        try:
            for index, item in enumerate(self.items, start=1):
                if item['status'] == 'done':
                    continue
                item['status'] = 'running'

                def task_progress(done, total, message, _i=index):
                    if progress:
                        progress(_i, len(self.items), message)

                outcome = batch_downloader.download(
                    item['manga'], item['slug'], item['chapters'], item['output_dir'],
                    item['group_size'], task_progress, item.get('format', 'pdf'))
                item['result'] = outcome
                item['status'] = 'done' if outcome['success'] else 'failed'
                key = 'completed' if outcome['success'] else 'failed'
                summary[key] += 1
                summary['tasks'].append(outcome)
                summary['group_times'].extend(outcome.get('group_times', []))
        finally:
            self.running = False
            summary['seconds'] = time.time() - started
        return summary


class DownloadManager:
    """High-level downloader for tests and callers that need grouped files."""

    def __init__(self, api_manager, output_root: str = None, work_dir: str = None):
        self.api = api_manager
        base = output_root or os.path.join(os.path.expanduser('~'), 'manga-downloads')
        self.work_dir = work_dir or os.path.join(base, '.tmp')
        os.makedirs(self.work_dir, exist_ok=True)
        self.output_root = base
        self.batch_downloader = BatchDownloader(api_manager, self.work_dir)
        self.queue = DownloadQueue()

    def download_chapters(self, manga_title: str, slug: str, chapters: List[Any],
                          output_dir: str, group_size: int = 20,
                          progress: ProgressCallback = None,
                          fmt: str = 'pdf') -> Dict[str, Any]:
        """Download chapters as PDF or HTML, grouped chapters-per-file."""
        return self.batch_downloader.download(
            manga_title, slug, chapters, output_dir, group_size, progress, fmt)

    def download_all(self, manga_title: str, slug: str, chapters: List[Any], output_dir: str,
                     group_size: int = 20,
                     progress: ProgressCallback = None,
                     fmt: str = 'pdf') -> Dict[str, Any]:
        """Download every chapter supplied."""
        return self.download_chapters(manga_title, slug, chapters, output_dir,
                                      group_size, progress, fmt)

    def download_range(self, manga_title: str, slug: str, chapters: List[Any], start, end,
                       output_dir: str, group_size: int = 20,
                       progress: ProgressCallback = None,
                       fmt: str = 'pdf') -> Dict[str, Any]:
        """Download only chapters whose number falls in [start, end]."""
        wanted = []
        for chapter in chapters:
            num = getattr(chapter, 'chapter_number', chapter)
            try:
                if float(start) <= float(num) <= float(end):
                    wanted.append(chapter)
            except (TypeError, ValueError):
                continue
        return self.download_chapters(manga_title, slug, wanted, output_dir,
                                      group_size, progress, fmt)

    def enqueue(self, manga_title: str, slug: str, chapters: List[Any],
                output_dir: str, group_size: int = 20, fmt: str = 'pdf') -> None:
        self.queue.add(manga_title, slug, chapters, output_dir, group_size, fmt)

    def run_queue(self, progress: ProgressCallback = None) -> Dict[str, Any]:
        return self.queue.run(self.batch_downloader, progress)

    def clear_queue(self) -> None:
        self.queue.clear()

    def queue_status(self) -> Dict[str, int]:
        return self.queue.status()
