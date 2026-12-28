"""Download Manager Agent - olympustaff chapter downloader (PDF output)."""

from agents.download_manager.download_manager import (
    DownloadManager,
    BatchDownloader,
    ChapterDownloader,
    DownloadQueue,
    safe_name,
    format_number,
    format_duration,
    format_size,
    write_pdf,
    write_html,
    DEFAULT_JPEG_QUALITY,
)

__all__ = [
    'DownloadManager',
    'BatchDownloader',
    'ChapterDownloader',
    'DownloadQueue',
    'safe_name',
    'format_number',
    'format_duration',
    'format_size',
    'write_pdf',
    'write_html',
    'DEFAULT_JPEG_QUALITY',
]
