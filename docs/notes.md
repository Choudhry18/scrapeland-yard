# Design notes

These items are open. They are not bugs.

## Before a wider release

- Decide the crawl rules for `robots.txt` and for the delay between requests.
- Replace the InsightFace models if the tool becomes commercial. The license of the pretrained models permits only non-commercial use.

## Crawler

- The crawler collects images from `<img>` tags and `og:image` tags only. Other image sources, such as CSS backgrounds, can come later.
- The crawler fetches plain HTML. Some sites load their images with JavaScript, and gallery-dl does not support all of them. For these sites, examine a headless browser, Browserbase, or Cloudflare Browser Run.

## Face check

- All face processing is local. A cloud face API can give better quality, but it sends face data to a third party.

## Prompt check

- The prompt check sends the images of the site to Jev. It never sends reference photos or face data. Jev image input is experimental.
- The prompt check skips images with a side shorter than 280 pixels, because Jev does not accept them.
- The default prompt check limit is 500 images. Change it when the Jev prices are known.

## Storage

- The tool keeps a copy of each matched image. A delete policy is not decided yet.
