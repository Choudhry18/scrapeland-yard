"""Collect image URLs with gallery-dl on the sites that it supports, such as Instagram."""

import subprocess
import sys
import threading

from gallery_dl import extractor

from .crawl import SKIP_EXTENSIONS

SEP = "\t"  # URLs never contain a tab
# gallery-dl prints one line per file: the file URL, the page that shows it, and the extension.
# The "metadata-url" option adds the file URL to the metadata under the name "file_url".
FORMAT = SEP.join(["{file_url}", "{post_url|descriptionurl}", "{extension}"])
VIDEO_EXTENSIONS = (".mp4", ".webm", ".mov", ".m4v", ".mkv", ".m3u8")


def supports(url: str) -> bool:
    """Return True when gallery-dl has an extractor for the URL."""
    try:
        return extractor.find(url) is not None
    except Exception:
        return False


def images(start_url: str, page_limit: int, stop: threading.Event, errors: list[str]):
    """Yield (page_url, image_urls) for each page that gallery-dl finds, up to page_limit pages.

    gallery-dl reads its own configuration file, so cookies and request delays are set there.
    The last error message that gallery-dl prints goes into `errors`.
    """
    cmd = [
        sys.executable,
        "-m",
        "gallery_dl",
        "--no-download",
        "--no-colors",
        "-o",
        "metadata-url=file_url",
        "--print",
        FORMAT,
        start_url,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    stderr_lines: list[str] = []
    reader = threading.Thread(target=lambda: stderr_lines.extend(proc.stderr), daemon=True)
    reader.start()

    page, urls, pages = None, [], 0
    try:
        for line in proc.stdout:
            if stop.is_set():
                break
            parts = line.rstrip("\n").split(SEP)
            if len(parts) != 3 or parts[0] in ("", "None"):
                continue  # a log line, or a file without a URL
            url, page_url, ext = parts
            if ("." + ext.lower()) in SKIP_EXTENSIONS + VIDEO_EXTENSIONS:
                continue
            if page_url in ("", "None"):
                page_url = start_url
            if page_url != page:
                if page is not None:
                    yield page, urls
                    pages += 1
                    if pages >= page_limit:
                        page = None
                        break
                page, urls = page_url, []
            urls.append(url)
        if page is not None and not stop.is_set():
            yield page, urls
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        reader.join(timeout=5)
    if messages := [line.strip() for line in stderr_lines if "[error]" in line or "[warning]" in line]:
        errors.append(messages[-1])
