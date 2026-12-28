"""API Integration Agent package - olympustaff.com scraper."""

from .client import APIManager, WebScraper, Manga, Chapter, BASE_URL
from .image_proxy import ImageProxyManager, ImageProxyConfig

__all__ = ['APIManager', 'WebScraper', 'Manga', 'Chapter', 'BASE_URL',
           'ImageProxyManager', 'ImageProxyConfig']

