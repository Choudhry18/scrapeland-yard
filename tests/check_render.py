"""Self-check for the browser fallback of the crawler. Run it with `uv run python -m tests.check_render`.

The check needs Chromium. `uv run playwright install chromium` installs it.
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from scrapeland_yard.crawl import BATCH, USER_AGENT, crawl
from scrapeland_yard.render import Renderer

PAGES = {
    # The start page has no images and no links in its HTML. Its script adds one image and one link.
    "/": """<html><body><div id="app"></div><script>
        document.getElementById("app").innerHTML =
          '<img src="/js.jpg" width="300" height="300"><a href="/two">Two</a>';
        </script></body></html>""",
    # This page has two images in its HTML, so the crawler does not render it.
    "/two": '<html><body><img src="/a.jpg"><img src="/b.jpg"></body></html>',
    # A plain site with text pages only. The browser finds nothing new there, so the crawler stops using it.
    "/text": "<html><body>" + "".join(f'<a href="/t{i}">{i}</a>' for i in range(20)) + "</body></html>",
    **{f"/t{i}": "<html><body><p>Only text.</p></body></html>" for i in range(20)},
}


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write((body or "").encode())

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
site = f"http://127.0.0.1:{server.server_port}"


def run(render=None, start="/") -> dict[str, list[str]]:
    with httpx.Client() as client, ThreadPoolExecutor(4) as pool:
        return dict(crawl(client, pool, site + start, 1, 30, threading.Event(), render))


# Without a browser, the crawler sees no image and no link on the start page.
assert run() == {site + "/": []}, run()

renderer = Renderer(USER_AGENT)
try:
    pages = run(renderer.html)
finally:
    renderer.close()
assert renderer.error is None, f"the browser did not start: {renderer.error}"
assert pages[site + "/"] == [site + "/js.jpg"], pages
assert pages[site + "/two"] == [site + "/a.jpg", site + "/b.jpg"], pages
assert renderer.pages == 1, renderer.pages  # only the start page needed the browser

# On the plain site, the crawler stops rendering after the first batch of pages, not after all 21 pages.
renderer = Renderer(USER_AGENT)
try:
    assert len(run(renderer.html, "/text")) == 21
finally:
    renderer.close()
assert renderer.pages <= 1 + BATCH < 21, renderer.pages

# When the browser cannot start, the crawler continues with the plain HTML.
broken = Renderer(USER_AGENT)
broken.error = "no browser"
assert run(broken.html) == {site + "/": []}
broken.close()

server.shutdown()
print("All checks passed.")
