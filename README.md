# Frame Log

One-tap time + GPS logging for film photography. A single-page PWA: no server,
no accounts, all data stays on your phone in localStorage until you export it.

## Files

- `index.html` — the entire app (UI + logic)
- `manifest.json` — makes it installable to the home screen
- `sw.js` — service worker; caches the app so it works fully offline
- `icon-192.png`, `icon-512.png` — home screen icons
- `tagger/` — desktop companion that writes a roll's log into the lab scans'
  EXIF/XMP; see [tagger/README.md](tagger/README.md). Not part of the PWA.
- `scripts/photos_keywords_from_files.py` — macOS helper that copies the
  keywords embedded in each photo's original file into Apple Photos (for
  uploads from the iCloud.com website, which stopped importing them in 2026).
  Needs osxphotos and ExifTool; usage is in the script's docstring. Not part of
  the PWA.

## Install on your phone

**iPhone:** open the URL in Safari → Share button → **Add to Home Screen**.
**Android:** open in Chrome → you'll get an install prompt, or menu (⋮) →
**Add to Home screen / Install app**.

Open it once while online so the service worker caches everything. After
that it works in airplane mode. On first log you'll be asked for location
permission — choose "Allow While Using App" and (iOS) enable Precise Location.

## Updating the app

Edit the files, push to GitHub, and **bump `CACHE_VERSION` in `sw.js`**
(e.g. `framelog-v2`). Installed phones pick up the new version on the next
launch with connectivity (sometimes the launch after that — service worker
updates activate once the old version is fully closed).

## Using it

- **Rolls.** Switch rolls from the dropdown, start a new one with **+ Roll**,
  rename the current one with **Rename**, or delete it (and all its frames)
  with **✕** after a confirmation. Deleting the last roll leaves a fresh,
  empty "Roll 1".
- **Logging a frame.** Tap the shutter button. The frame is saved right away
  with the time of the press, and its GPS fix is filled in when it arrives
  (the row shows "acquiring fix…" until then), so a slow fix doesn't skew
  your times, pocketing the phone mid-fix doesn't lose the frame, and you can
  log the next frame without waiting. The phone's current time zone is saved
  with the frame, so travel rolls tag correctly later. If GPS fails (deep
  canyon, building), the frame keeps the time and blank coordinates; a fix
  never overwrites coordinates you typed in by hand.
- **Shot details** (lens/aperture/shutter/frame #/notes) are optional and
  apply to the next frame you log. Lens/aperture/shutter are sticky across
  frames; frame # and notes clear after each log. Frame # auto-increments
  from the highest frame number on the roll if left blank.
- **Editing a frame.** Tap the pencil icon on any logged entry to fix a typo,
  correct the time, or fill in/clear coordinates by hand (e.g. if the GPS
  fix was bad or missing). Tap the ✕ to delete it.
- **Reordering frames.** Drag an entry by the ≡ handle on its left to move
  it, e.g. to slot a forgotten frame 5 in between 4 and 6 after logging it
  with a manual frame #. Only the order changes; frame numbers stay as you
  entered them. The handle hides while a frame is open for editing. The
  tagger orders frames by frame number, so the dragged order only decides
  between frames that share a number: if a frame is out of place, fix its
  frame number.
- **Exporting.** Export JSON (everything, including gear fields; this is
  what the tagger reads), GPX (for third-party geotagging tools that align
  waypoints to photos), or both at once as a ZIP.
- **Export when you finish each roll.** iOS can evict web-app storage after
  long periods of disuse; treating export-per-roll as part of the workflow
  makes that a non-issue.

## After the scans come back

Export the roll's JSON from the phone, then on your computer run the tagger:

```
framelog-tagger
```

It opens a browser page where you pick the folder of JPEGs from the lab and
the roll's export, pairs scans with logged frames (drag to fix mismatches,
one-click shift for a forgotten frame), and writes time, GPS, lens, aperture,
shutter and notes into tagged copies. Each frame is written in the time zone
the phone was in when you pressed the button, so a roll that starts in Tokyo
and ends in Boston comes out right. Details and install steps in
[tagger/README.md](tagger/README.md).

## Data & privacy

Everything you log is stored in the phone browser's `localStorage` for this
app's URL — nothing is sent anywhere, and nothing you log is ever in this
repo. That also means it lives in exactly one place: the specific browser
(or installed home-screen icon) you logged it in. It isn't synced across
devices or browsers, so treat export as your backup, not just a convenience.

Updating the app (editing these files, pushing to GitHub) only changes the
code GitHub Pages serves — it never touches your stored rolls. Your data and
the app's code are two independent systems that happen to share a screen.
