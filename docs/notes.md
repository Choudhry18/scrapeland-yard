# Design notes

These items are open. They are not bugs.

## Before a wider release

- Decide the crawl rules for `robots.txt` and for the delay between requests.
- Replace the InsightFace models if the tool becomes commercial. The license of the pretrained models permits only non-commercial use.

## Crawler

- The crawler collects images from `<img>` tags and `og:image` tags only. Other image sources, such as CSS backgrounds, can come later.
- The crawler renders a page in a browser only when the plain HTML has fewer than 2 images. A page with a few images in its HTML and more images from JavaScript keeps the plain result.
- The browser does not get past bot checks such as Cloudflare challenges. The crawler skips a page that returns an error status.

## Face check

- All face processing is local. A cloud face API can give better quality, but it sends face data to a third party.

## Prompt check

- The prompt check sends the images of the site to Jev. It never sends reference photos or face data. Jev image input is experimental.
- The prompt check skips images with a side shorter than 280 pixels, because Jev does not accept them.
- The default prompt check limit is 500 images. Change it when the Jev prices are known.

## Storage

- The tool keeps a copy of each matched image. A delete policy is not decided yet.
