# siteFaceFinder

siteFaceFinder finds images on one website. It is a personal tool that runs on your computer. A search has a face check, a prompt check, or both:

- The face check finds images of one person. Use it only to search for yourself or for people who agree to the search.
- The prompt check finds images that show what a text prompt describes. The tool sends each image to TypeSafe Jev for this check.

## Run the tool

You must have [uv](https://docs.astral.sh/uv/) on your computer.

1. To use the prompt check, put your TypeSafe API key in a `.env` file in the project folder: `TYPESAFE_API_KEY=...`. Git ignores this file.
2. Start the server with `uv run uvicorn sitefacefinder.app:app`.
3. Open http://127.0.0.1:8000 in a browser.

The first search downloads the InsightFace `buffalo_l` models (approximately 280 MB) to `~/.insightface`. The tool keeps searches, reference photos, and matched images in the `data/` folder. Git ignores this folder.

## Clean the photos on an iPhone

The Phone page sorts and cleans the photos on an iPhone. `docs/phone-cleaner.md` gives the design.

1. Connect the iPhone to the Mac with a USB cable.
2. Unlock the iPhone. If the iPhone asks "Trust This Computer?", tap Trust.
3. Open http://127.0.0.1:8000/phone.
4. Add a layer with free filters, for example "Screenshots only" and "No faces". Click Apply with a Jev call limit of 0.
5. Add a second layer with a Jev tag rule, for example "keep photos with this tag: meme". Click Apply.
6. Look at the review, untick the photos to keep, and click Delete.

Each layer gets only the photos that the layer before it keeps. Thus put the free layers first, and the Jev layers last.

The Phone page needs `afcclient` from libimobiledevice (`brew install libimobiledevice`). The tool uses it to read a copy of the Photos database of the phone, for favorites, albums, and screenshots. Without it, the scan still runs, but screenshots are a guess and the favorites and album filters do not work.

The tool gets small previews from the phone. It does not copy the photos to the Mac. It sends the previews to TypeSafe Jev for the tags that use Jev. Deletes over USB can be permanent. On the test phone, they did not go to Recently Deleted.

## How the tool finds images

The tool has two image sources and picks one per search.

1. [gallery-dl](https://github.com/mikf/gallery-dl), when it has an extractor for the start URL. This covers Instagram, X, Reddit, Flickr, Wikimedia Commons, and many other sites. gallery-dl talks to each site's API and does not need a browser. The depth setting has no effect here. The page limit counts posts.
2. The custom crawler, for every other site, and when gallery-dl finds no images at the start URL. The crawler follows links on the site to the given depth and collects `<img>` and `og:image` tags.

The search page shows which source ran.

### Sites that need a login, such as Instagram

gallery-dl reads its own configuration file, `~/.config/gallery-dl/config.json`. Put the login cookies and the request delay there. The tool does not override these settings. An example that reads the cookies from Chrome and waits between requests:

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

Run `uv run gallery-dl --config-create` to create the file, and `uv run gallery-dl --no-download --print "{extension}" <url>` to test a URL by hand. Automated access with your own account is against the terms of most social sites, and the site can restrict the account. Keep the delays long and the number of accounts small.

## Before you deploy

These items are not necessary during development. Complete them before other people can use the tool.

- Add a consent checkbox to the search form: "This person agreed to be searched for."
- Add a notice to the UI that tells what the tool is for.
- Decide the crawl rules for `robots.txt` and for the delay between requests.
- Replace the InsightFace models if the tool becomes commercial. The license of the pretrained models permits only non-commercial use.

## Notes for later

- The crawler collects images from `<img>` tags and `og:image` tags only. Other image sources, such as CSS backgrounds, can come later.
- The crawler fetches plain HTML. For sites that load images with JavaScript and that gallery-dl does not support, examine a headless browser, Browserbase, or Cloudflare Browser Run.
- All face processing is local. A cloud face API can give better quality, but it sends face data to a third party.
- The prompt check sends the images of the site to Jev. It never sends reference photos or face data. Jev image input is experimental.
- The prompt check skips images with a side shorter than 280 pixels, because Jev does not accept them.
- The default prompt check limit is 500 images. Change it when the Jev prices are known.
- The tool keeps a copy of each matched image. A delete policy is not decided yet.
- The automated checks are `uv run python -m tests.check_prompt` and `uv run python -m tests.check_phone`.
