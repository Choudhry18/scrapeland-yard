# Scrapeland Yard

Scrapeland Yard finds images on one website. A search can look for one person, for the content that a prompt describes, or for both.

## Language

**Subject**:
The person that a face check looks for. The subject must agree to the search.
_Avoid_: Target, person of interest

**Reference photo**:
A photo of the subject that the user uploads for one search. If the photo shows more than one face, the user selects the face of the subject.
_Avoid_: Query image, source photo

**Site**:
The domain that one search crawls. The site includes the "www" form of the domain, but not other subdomains.
_Avoid_: Target, target site, website

**Search**:
One run on one site, with a depth and a page limit. A search has a face check, a prompt check, or both.
_Avoid_: Job, scan, crawl

**Face check**:
The part of a search that finds images that show the subject. It uses the reference photos.
_Avoid_: Face filter, face search

**Prompt**:
A text that describes the content of the images that the user wants to find.
_Avoid_: Query, description

**Prompt check**:
The part of a search that finds images that agree with the prompt. When a search has both checks, an image must pass the face check and the prompt check.
_Avoid_: Prompt filter, AI filter

**Depth**:
The number of link hops from the start URL that a search follows. Depth 0 is the start page only.
_Avoid_: Level

**Page limit**:
The maximum number of pages that one search fetches.
_Avoid_: Max pages, cap

**Prompt check limit**:
The maximum number of images that one search sends to the prompt check.
_Avoid_: Budget, cost cap

**Match**:
An image on the site that passes every check of the search. A match has one score for each check and lists every page that shows the image.
_Avoid_: Hit, result

**Cutoff**:
The score for one check below which the UI hides a match. A cutoff does not change which images are matches.
_Avoid_: Threshold, slider
