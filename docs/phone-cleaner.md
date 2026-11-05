# Phone cleaner: design

This document gives the agreed design for the Phone page. The user agreed to it on 2026-11-03. `GLOSSARY.md` defines the terms.

## Goal

The Phone page sorts and cleans the photos on one iPhone. The user gives tags. TypeSafe Jev gives a score to each photo for each tag. The user reviews the photos and deletes the photos that they do not want. The tool keeps references and scores only. It does not keep copies of the photos.

## Access to the phone

- The phone connects to the Mac with a USB cable. The tool does not use iCloud Photos.
- The tool uses Apple ImageCaptureCore through pyobjc. It gets small previews from the phone. It does not copy the full photos.
- The phone must be unlocked and must trust the Mac. If not, a scan stops with the message "Unlock your iPhone and tap Trust, then try again."
- The status line shows only if a phone is plugged in.
- The tool never deletes files through AFC, because that corrupts the Photos library of the phone.

## Data

- The tool keeps one SQLite store. It keeps the data of each phone apart, by the serial number of the phone.
- For each photo, the store keeps a key, the metadata, the face count, a perceptual hash, and the scores.
- The tool does not keep previews. The review gets the previews from the phone when the user looks at them.

## Tags

- A tag is a name and a prompt. The user edits the tags on the Phone page.
- Each tag is one yes/no question to Jev. All the Jev tags of one layer go to Jev in one request for each photo.
- The request puts only the photo in the Jev state. Each prompt goes in the text of its own question. All questions see the full state, so a prompt in the state can change the scores of the other tags.
- A photo can have many tags or no tags.
- A changed prompt makes a new tag. The tool archives the old tag and its scores.
- The user can delete a Jev tag. The tool deletes its scores, and the layers stop using it. The user cannot delete a built-in tag that does not use Jev.
- Built-in tags that use Jev: blurry, accidental shot, document or receipt, meme.
- Built-in tags that do not use Jev: screenshot, near-duplicate, unpicked burst. In each group of near-duplicates, the sharpest photo is not a near-duplicate.

## Filters

- Faces: none or any. The tool finds faces on the Mac. All faces that the detector finds count, also small faces. It does not identify people.
- Screenshots: only, or exclude.
- Date range: the date that the photo was taken. If the photo has no camera date, the tool uses the file date.
- Favorites and album: these filters need a read-only copy of `Photos.sqlite` from the phone. If the tool cannot read it, these filters stop with an error, and the tool guesses screenshots.
- A photo must pass all the filters of a layer. Each filter can include or exclude photos.

## Layers

- Each phone has a list of layers. A layer has filters and tag rules.
- A tag rule keeps the photos with a tag, or the photos without it. The rule compares the score with a cutoff. The default cutoff is 0.7.
- The first layer gets all the photos on the phone. Each other layer gets only the photos that the layer before it keeps.
- The page shows, for each layer, the number of photos that it gets, keeps, and cannot check yet.
- Save changes a layer and costs nothing. Apply runs a scan with the layer.
- A changed prompt moves the tag rules of the layers to the new tag.
- The tool finds near-duplicates only among the photos that pass the filters of the layer.

## Scan

- A scan applies one layer. First, it gets the face count and the hash, if the layer needs them. Then it sends to Jev only the photos that pass all the free checks of the layer.
- A scan copies the catalog and the Photos database from the phone again before it starts.
- A scan runs in the background. While it runs, a screen covers the page. The screen shows the progress and has a Stop button.
- While a scan runs, the server refuses changes to layers and tags, and refuses deletes.
- If the server stops during a scan, the page marks that scan as failed.
- Each scan has a Jev call limit. The default is 200. A limit of 0 makes a free scan.
- The page shows the cost of the scan, from the token count that Jev returns.
- A scan does not send a photo again for a tag that already has a score. It finds faces and hashes only for new photos.
- A scan checks still photos only. For a Live Photo, it checks the still part.

## Review and delete

- The review shows the photos that all the layers keep.
- No photo is protected. Favorites can be delete candidates.
- The review ticks the shown photos only when a layer has a filter or a tag rule.
- The user unticks the photos to keep, and confirms in a dialog.
- Before the delete, the tool finds each photo on the phone again. It shows the photos that it cannot find.
- The tool deletes all the files of a photo together: the still, the video part of a Live Photo, the edited version, and the `.AAE` file.
- After the first delete on each phone, the user tells the tool if the photos are in Recently Deleted. Until then, the dialog says that the delete can be permanent. If deletes are permanent, the dialog shows "PERMANENT" and the user types the number of photos.
- Before Apply, the page shows an estimate of the Jev cost. The estimate is the smaller of the Jev call limit and the photos not asked yet, times the average tokens for each call on this phone.

## Not in version 1

- Videos.
- Tags for site searches.
- Face recognition on the phone.
- Albums on the phone. No API can make them over USB.
