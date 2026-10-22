# siteFaceFinder

siteFaceFinder finds images of one person on one website. The person must agree to the search.

## Language

**Subject**:
The person that a search looks for. The subject must agree to the search.
_Avoid_: Target, person of interest

**Reference photo**:
A photo of the subject that the user uploads for one search. If the photo shows more than one face, the user selects the face of the subject.
_Avoid_: Query image, source photo

**Site**:
The domain that one search crawls. The site includes the "www" form of the domain, but not other subdomains.
_Avoid_: Target, target site, website

**Search**:
One run that looks for one subject on one site, with a depth and a page limit.
_Avoid_: Job, scan, crawl

**Depth**:
The number of link hops from the start URL that a search follows. Depth 0 is the start page only.
_Avoid_: Level

**Page limit**:
The maximum number of pages that one search fetches.
_Avoid_: Max pages, cap

**Match**:
An image on the site that contains a face similar to the subject. A match has one similarity score and lists every page that shows the image.
_Avoid_: Hit, result
