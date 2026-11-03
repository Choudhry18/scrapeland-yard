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

- A tag is a name and a prompt. The user edits the tags on the Phone page. Each tag has an on/off switch.
- Each tag is one yes/no question to Jev. All the tags for one photo go to Jev in one request.
- A photo can have many tags or no tags.
- A changed prompt makes a new tag. The tool archives the old tag and its scores.
- Built-in tags that use Jev: blurry, accidental shot, document or receipt, meme.
- Built-in tags that do not use Jev: screenshot, near-duplicate, unpicked burst. In each group of near-duplicates, the sharpest photo is not a near-duplicate.

## Filters

- Faces: none or any. The tool finds faces on the Mac. It ignores faces that are smaller than 2% of the photo. It does not identify people.
- Screenshots: only, or exclude.
- Date range: the date that the photo was taken. If the photo has no camera date, the tool uses the file date.
- Favorites and album: these filters need a read-only copy of `Photos.sqlite` from the phone. If the tool cannot read it, these filters stop with an error, and the tool guesses screenshots.
- A photo must pass all the filters. Each filter can include or exclude photos. The filters apply to the whole scan.

## Scan

- A scan runs in the background. It shows its progress and has a Stop button.
- Each scan has a Jev call limit. The default is 200.
- The page shows the cost of the scan, from the token count that Jev returns.
- A scan does not send a photo again for a tag that already has a score. It finds faces and hashes only for new photos.
- A scan checks still photos only. For a Live Photo, it checks the still part.

## Review and delete

- The review shows all the photos on the phone. The user narrows it with the filters and with one cutoff slider for each tag. The default cutoff is 0.7.
- No photo is protected. Favorites can be delete candidates.
- The review ticks the shown photos only after the user applies a tag or a filter.
- The user unticks the photos to keep, and confirms in a dialog.
- Before the delete, the tool finds each photo on the phone again. It shows the photos that it cannot find.
- The tool deletes all the files of a photo together: the still, the video part of a Live Photo, the edited version, and the `.AAE` file.
- The first delete on each phone is a test with one photo. The user tells the tool if the photo is in Recently Deleted. If deletes are permanent, the dialog shows "PERMANENT" and the user types the number of photos.

## Not in version 1

- Videos.
- Tags for site searches.
- Face recognition on the phone.
- Albums on the phone. No API can make them over USB.
