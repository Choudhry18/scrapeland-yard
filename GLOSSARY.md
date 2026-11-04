# siteFaceFinder

siteFaceFinder finds images on one website. A search can look for one person, for the content that a prompt describes, or for both.

siteFaceFinder also sorts and cleans the photos on one phone. The user tags the photos, reviews them, and deletes the photos that they do not want.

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
_Avoid_: Job, crawl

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
The score below which the UI hides a match, or hides a tag on a photo. In a tag rule, a photo has the tag when its score is at or above the cutoff. A cutoff does not change the stored scores.
_Avoid_: Threshold, slider

**Phone**:
One iPhone that the user connects to the computer with a USB cable. The tool keeps the data for each phone apart.
_Avoid_: Device, gallery, library

**Photo**:
One picture on the phone. A photo can have more than one file, for example the video part of a Live Photo or an edited version. The tool deletes all the files of a photo together.
_Avoid_: Image, asset, file

**Tag**:
A name and a prompt that sort the photos on a phone into one category. A photo can have many tags or no tags. A changed prompt makes a new tag.
_Avoid_: Category, label, class

**Built-in tag**:
A tag that the tool supplies for cleaning, for example "screenshot" or "near-duplicate". Some built-in tags do not use the prompt check.
_Avoid_: Default tag, preset

**Near-duplicate**:
A photo that looks almost the same as a different photo on the same phone. In each group of near-duplicates, the sharpest photo is not a near-duplicate.
_Avoid_: Duplicate, copy

**Filter**:
A rule that selects the photos on a phone by facts that the tool knows without the prompt check, for example the date or a face. Each filter can include or exclude photos. A photo must pass all the filters of a layer.
_Avoid_: Check, condition

**Layer**:
A set of filters and tag rules for one phone. A layer gets only the photos that the layers before it keep. Each tag rule keeps the photos with a tag, or the photos without it.
_Avoid_: Stage, step, pass

**Scan**:
One run of one layer over the photos on one phone. A scan gives tags only to the photos that pass the filters of the layer.
_Avoid_: Search, job, sync

**Review**:
The view of the photos that all the layers of one phone keep, with their tags. The user selects photos in the review and deletes them.
_Avoid_: Results, gallery
