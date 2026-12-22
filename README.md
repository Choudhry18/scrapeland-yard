---
sdk: gradio
sdk_version: 6.33.0
python_version: "3.12"
app_file: app.py
---

# Scrapeland Yard

Scrapeland Yard searches one website for photos of a person, or for images that match a text description. You give a start URL and reference photos, a prompt, or both. The tool collects the images on the site and shows the matches.

Face matching runs with [InsightFace](https://github.com/deepinsight/insightface) on the machine that runs the tool. The prompt check sends each site image to TypeSafe Jev. Reference photos never go to Jev.

Use the face search only for yourself, or for people who agree to the search.

## Run it

You need [uv](https://docs.astral.sh/uv/).

```sh
uv run playwright install chromium   # once, for sites that add their images with JavaScript
uv run uvicorn scrapeland_yard.app:app
```

Then open http://127.0.0.1:8000.

For the prompt check, put your TypeSafe API key in a `.env` file:

```
TYPESAFE_API_KEY=...
```

The first face search downloads the InsightFace `buffalo_l` models (about 280 MB) to `~/.insightface`. The tool keeps searches, reference photos, and matched images in `data/`.

## How it finds images

If [gallery-dl](https://github.com/mikf/gallery-dl) supports the start URL, the tool uses gallery-dl. It supports Instagram, X, Reddit, Flickr, Wikimedia Commons, and many other sites. For these sites, the page limit counts posts, and the depth has no effect.

For all other sites, a built-in crawler follows links to the given depth. It collects the images from `<img>` and `og:image` tags. The crawler also runs when gallery-dl finds no images. The search page shows which source ran.

Some sites add their images with JavaScript, so the plain HTML has almost no images. When a page has fewer than 2 images, the crawler opens it in a headless Chromium with [Crawl4AI](https://github.com/unclecode/crawl4ai), scrolls to the bottom, and reads the images and links again. If 5 pages in a row show nothing new in the browser, the crawler stops using the browser for that search. Without Chromium, the crawler reads plain HTML only, and the search page tells you.

The search page shows the crawl tree: each page that the crawler requested, under the page with the link to it. The tree shows the number of images on each page and the pages with a match. It also shows the pages that the crawler skipped, with the reason, for example `HTTP 404`. During a search, the tree grows as the crawler reads more pages. For gallery-dl, the tree is a flat list of posts.

### Sites that need a login

gallery-dl reads its own config file, `~/.config/gallery-dl/config.json`. Put the login cookies and the request delays there. This example reads the Instagram cookies from Chrome and waits 3 to 6 seconds between requests:

```json
{
  "extractor": {
    "instagram": {
      "cookies": ["chrome"],
      "sleep-request": [3.0, 6.0]
    }
  }
}
```

To test a URL, run `uv run gallery-dl --no-download --print "{extension}" <url>`.

Automated access with your own account is against the terms of most social sites. The site can restrict your account.

## Deploy to Hugging Face Spaces

The tool runs on a free Gradio Space. It does not use the Gradio UI. The Space runs `app.py`, which starts the same server as on your computer. The YAML block at the top of this file configures the Space. The Space installs the packages in `requirements.txt` and `packages.txt`.

1. Create a Space with the Gradio SDK, the blank template, and the free CPU hardware.
2. In the settings of the Space, add the secret `SITE_PASSWORD`. For the prompt check, also add `TYPESAFE_API_KEY`.
3. Push the code to the Space. For the Git password, use a Hugging Face access token with write permission.

   ```sh
   git remote add space https://huggingface.co/spaces/<user>/<space>
   git push --force space main
   ```

   The Space starts with a commit of its own. `--force` replaces that commit.

4. Open `https://<user>-<space>.hf.space`. Use this direct URL, because some browsers block the password prompt in the frame of the Space page.

The browser asks for `SITE_PASSWORD` and ignores the user name. On a Space, the server does not start without this password. Without it, any visitor can run searches and spend your Jev credits.

The free tier has these limits:

- The disk is not persistent. A restart deletes all searches. To keep them, add persistent storage and set the variable `SCRAPELAND_DATA_DIR=/data`.
- The Space sleeps after 48 hours without visitors.
- After each start, the first face search downloads the InsightFace models again.
- Face matching runs on the CPU. It is slower than on a Mac.
- gallery-dl cannot read browser cookies on the Space. Sites that need a login do not work.

The Space installs Gradio and other packages next to `requirements.txt`. `space.in` lists them. After a change to the dependencies, make `requirements.txt` again, so that its versions agree with these packages:

```sh
uv pip compile pyproject.toml space.in --python-version 3.12 --python-platform x86_64-manylinux_2_28 --no-annotate -o requirements.txt
```

## Tests

```sh
uv run python -m tests.check_prompt
uv run python -m tests.check_render   # needs Chromium
```

## Credits and licenses

The license of the InsightFace pretrained models permits only non-commercial use.

This project uses [Crawl4AI](https://github.com/unclecode/crawl4ai) (Apache-2.0) to render pages in a browser.

`docs/notes.md` has the open design questions. `GLOSSARY.md` defines the terms in the code.
