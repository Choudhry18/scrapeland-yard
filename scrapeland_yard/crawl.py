"""Crawl one site and collect the images on each page."""

import re
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

MIN_SIDE = 80  # smaller images are icons and avatars, too small for reliable matching
SKIP_EXTENSIONS = (".svg", ".gif")
BATCH = 12  # pages that the crawler requests together
RENDER_BELOW = 2  # a page with fewer images than this possibly adds its images with JavaScript
GIVE_UP = 5  # after this many renders in a row that find nothing new, the browser does not help on this site
USER_AGENT = "ScrapelandYard/0.1 (+https://github.com/Choudhry18/scrapeland-yard)"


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


def too_small(img) -> bool:
    for attr in ("width", "height"):
        size = re.match(r"\s*(\d+)", img.get(attr) or "")
        if size and int(size[1]) < MIN_SIDE:
            return True
    return False


def page_images(soup: BeautifulSoup, page_url: str) -> list[str]:
    urls = []
    for img in soup.find_all("img"):
        if too_small(img):
            continue
        src = (img.get("srcset") and largest_srcset(img["srcset"])) or img.get("src")
        if src:
            urls.append(src)
    for meta in soup.find_all("meta", property="og:image"):
        if meta.get("content"):
            urls.append(meta["content"])
    urls = [urljoin(page_url, u) for u in urls if not u.startswith("data:")]
    return [u for u in urls if not urlsplit(u).path.lower().endswith(SKIP_EXTENSIONS)]


def _tags(soup: BeautifulSoup) -> int:
    """Count the image and link tags, to compare a rendered page with its plain HTML."""
    return len(soup.find_all(["img", "a"]))


def fetch_page(client: httpx.Client, url: str, hosts: set[str]):
    """Return (page_url, soup), or the reason as a string when the URL is not an HTML page on the site."""
    try:
        resp = client.get(url)
    except httpx.HTTPError as e:
        return f"{type(e).__name__} {e}".strip()
    if resp.status_code != 200:
        return f"HTTP {resp.status_code}"
    if "text/html" not in resp.headers.get("content-type", ""):
        return f"content type {resp.headers.get('content-type', 'unknown')}"
    if resp.url.host not in hosts:
        return f"a redirect to {resp.url.host}"
    return str(resp.url), BeautifulSoup(resp.text, "html.parser")


def crawl(client: httpx.Client, pool, start_url: str, depth: int, page_limit: int, stop, render=None, record=None):
    """Yield (page_url, image_urls) for each HTML page, one depth level at a time.

    render(url) returns (page_url, html) from a browser, or None. Without it, the crawler reads plain HTML only.
    record(url, parent, page_url, images, rendered, skipped) gets each requested page, also the skipped pages.
    The parent is the requested URL of the page with the link, or None for the start page.
    """
    hosts = site_hosts(start_url)
    level, seen, fetched = [(start_url, None)], {start_url}, 0
    misses = 0  # rendered pages in a row with no more images or links than the plain HTML

    def load_page(url: str):
        """Like fetch_page, and tell if the browser rendered the page.

        When the page has almost no images, render it in a browser and use that HTML.
        """
        nonlocal misses
        result = fetch_page(client, url, hosts)
        if isinstance(result, str) or not render or misses >= GIVE_UP:
            return result, False
        page_url, soup = result
        if len(page_images(soup, page_url)) >= RENDER_BELOW:
            return result, False
        rendered = render(url)
        if not rendered or urlsplit(rendered[0]).hostname not in hosts:
            return result, False
        rendered_soup = BeautifulSoup(rendered[1], "html.parser")
        # The threads share the count without a lock. A wrong count only renders some pages more or less.
        misses = 0 if _tags(rendered_soup) > _tags(soup) else misses + 1
        return (rendered[0], rendered_soup), True

    for hops in range(depth + 1):
        next_level = []
        while level and fetched < page_limit and not stop.is_set():
            batch, level = level[: min(BATCH, page_limit - fetched)], level[BATCH:]
            fetched += len(batch)
            for (url, parent), (result, rendered) in zip(batch, pool.map(load_page, [u for u, _ in batch])):
                if isinstance(result, str):
                    if record:
                        record(url, parent, None, None, False, result)
                    if url == start_url:
                        raise RuntimeError(f"The start page could not be read: {result}.")
                    continue
                page_url, soup = result
                images = page_images(soup, page_url)
                if record:
                    record(url, parent, page_url, len(images), rendered, None)
                yield page_url, images
                if hops < depth:
                    for a in soup.find_all("a", href=True):
                        link = urldefrag(urljoin(page_url, a["href"])).url
                        parts = urlsplit(link)
                        if parts.scheme in ("http", "https") and parts.hostname in hosts and link not in seen:
                            seen.add(link)
                            next_level.append((link, url))
        level = next_level
