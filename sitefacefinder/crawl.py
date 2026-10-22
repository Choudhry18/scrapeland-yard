"""Crawl one site and collect the images on each page."""

from collections import deque
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup


def site_hosts(start_url: str) -> set[str]:
    bare = (urlsplit(start_url).hostname or "").removeprefix("www.")
    return {bare, "www." + bare}


def largest_srcset(srcset: str) -> str | None:
    best, best_size = None, -1.0
    for candidate in srcset.split(","):
        parts = candidate.split()
        if not parts:
            continue
        try:
            size = float(parts[1][:-1]) if len(parts) > 1 else 1.0
        except ValueError:
            size = 1.0
        if size > best_size:
            best, best_size = parts[0], size
    return best


def page_images(soup: BeautifulSoup, page_url: str) -> list[str]:
    urls = []
    for img in soup.find_all("img"):
        src = (img.get("srcset") and largest_srcset(img["srcset"])) or img.get("src")
        if src:
            urls.append(src)
    for meta in soup.find_all("meta", property="og:image"):
        if meta.get("content"):
            urls.append(meta["content"])
    return [urljoin(page_url, u) for u in urls if not u.startswith("data:")]


def crawl(client: httpx.Client, start_url: str, depth: int, page_limit: int, stop):
    """Yield (page_url, image_urls) for each HTML page, breadth first."""
    hosts = site_hosts(start_url)
    queue = deque([(start_url, 0)])
    seen = {start_url}
    fetched = 0
    while queue and fetched < page_limit and not stop.is_set():
        url, hops = queue.popleft()
        fetched += 1
        try:
            resp = client.get(url)
        except httpx.HTTPError:
            continue
        if (
            resp.status_code != 200
            or "text/html" not in resp.headers.get("content-type", "")
            or resp.url.host not in hosts  # a redirect left the site
        ):
            continue
        page_url = str(resp.url)
        soup = BeautifulSoup(resp.text, "html.parser")
        yield page_url, page_images(soup, page_url)
        if hops < depth:
            for a in soup.find_all("a", href=True):
                link = urldefrag(urljoin(page_url, a["href"])).url
                parts = urlsplit(link)
                if parts.scheme in ("http", "https") and parts.hostname in hosts and link not in seen:
                    seen.add(link)
                    queue.append((link, hops + 1))
