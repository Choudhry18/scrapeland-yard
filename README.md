# siteFaceFinder

siteFaceFinder finds images of one person on one website. It is a personal tool that runs on your computer. Use it only to search for yourself or for people who agree to the search.

## Before you deploy

These items are not necessary during development. Complete them before other people can use the tool.

- Add a consent checkbox to the search form: "This person agreed to be searched for."
- Add a notice to the UI that tells what the tool is for.
- Decide the crawl rules for `robots.txt` and for the delay between requests.
- Replace the InsightFace models if the tool becomes commercial. The license of the pretrained models permits only non-commercial use.

## Notes for later

- The crawler collects images from `<img>` tags and `og:image` tags only. Other image sources, such as CSS backgrounds, can come later.
- The crawler fetches plain HTML. For sites that load images with JavaScript, examine a headless browser, Browserbase, or Cloudflare Browser Run.
- All face processing is local. A cloud face API can give better quality, but it sends face data to a third party.
- The tool keeps a copy of each matched image. A delete policy is not decided yet.
- The project has no tests yet.
