"""Render pages in a headless browser with Crawl4AI, for sites that add their images with JavaScript.

Crawl4AI is async, and the crawler uses threads. Thus each Renderer runs its own event loop in a
thread, and the crawler threads send pages to that loop.
"""

import asyncio
import threading

CONCURRENT = 3  # pages that the browser renders at the same time; each page uses memory
TIMEOUT = 90  # seconds for one page, with the scroll to the bottom


class Renderer:
    """One headless browser for one search. The browser starts at the first page that needs it."""

    def __init__(self, user_agent: str):
        self.pages = 0  # pages that the browser rendered
        self.error = None  # the reason, when the browser cannot start
        self._user_agent = user_agent
        self._crawler = None
        self._loop = asyncio.new_event_loop()
        self._start_lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(CONCURRENT)
        threading.Thread(target=self._loop.run_forever, daemon=True).start()

    def html(self, url: str) -> tuple[str, str] | None:
        """Return (page_url, rendered HTML), or None when the browser cannot render the page."""
        if self.error:
            return None
        try:
            return asyncio.run_coroutine_threadsafe(self._render(url), self._loop).result(TIMEOUT)
        except Exception:
            return None

    def close(self):
        if self._crawler is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._crawler.close(), self._loop).result(30)
            except Exception:
                pass  # the browser process ends with the server in the worst case
        self._loop.call_soon_threadsafe(self._loop.stop)

    async def _render(self, url: str):
        async with self._start_lock:
            if self._crawler is None and self.error is None:
                await self._start()
        if self._crawler is None:
            return None
        from crawl4ai import CacheMode, CrawlerRunConfig

        # scan_full_page scrolls to the bottom, so that lazy images load.
        config = CrawlerRunConfig(scan_full_page=True, cache_mode=CacheMode.BYPASS, verbose=False)
        async with self._slots:
            result = await self._crawler.arun(url, config=config)
        # Crawl4AI sets success to False for small pages, because it guesses that a bot check blocked them.
        # The HTML is still correct. Thus the HTTP status decides here.
        if not result.html or (result.status_code or 0) >= 400:
            return None
        self.pages += 1
        return result.redirected_url or result.url, result.html

    async def _start(self):
        try:
            from crawl4ai import AsyncWebCrawler, BrowserConfig

            crawler = AsyncWebCrawler(
                config=BrowserConfig(headless=True, verbose=False, user_agent=self._user_agent)
            )
            await crawler.start()
            self._crawler = crawler
        except Exception as e:
            # The usual cause is a missing Chromium. `uv run playwright install chromium` installs it.
            self.error = (str(e).strip().splitlines() or [type(e).__name__])[0][:200]
