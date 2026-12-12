#!/usr/bin/env python3
"""Copy the keywords embedded in each photo's original file into Apple Photos.

Photos uploaded through the iCloud.com website stopped getting their keyword
tags around March/April 2026, even though Lightroom Classic embeds them in the
JPEG (IPTC Keywords and XMP Subject). This script reads those embedded
keywords from the originals in your Photos library and adds any that are
missing as Photos keywords, which then sync to your other devices. Albums,
favorites and edits are kept; keywords are only ever added, never removed.

It is a dry run unless you pass --run. A real run can be reverted with
`osxphotos batch-edit --undo` (that undoes the most recent batch-edit run).

Requirements (macOS only):
  - osxphotos   uv tool install osxphotos   (the Homebrew tap's formula is broken)
  - exiftool    brew install exiftool
  - Full Disk Access for the app running this script (Terminal, or the binary
    your tool actually runs), so it can read the Photos library.
  - Photos > Settings > iCloud > "Download Originals to this Mac", so the files
    are on disk. Photos whose originals aren't downloaded yet are listed and
    skipped; run again once they're down.
  - On the first real run macOS asks whether the app may control Photos:
    allow it.

Usage:
  python3 scripts/photos_keywords_from_files.py --added-after 2026-03-01
  python3 scripts/photos_keywords_from_files.py --added-after 2026-03-01 --run
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TEMPLATES = {
    "iptc": ["{exiftool:IPTC:Keywords,}"],
    "xmp": ["{exiftool:XMP:Subject,}"],
    "both": ["{exiftool:IPTC:Keywords,}", "{exiftool:XMP:Subject,}"],
}
EXIF_TAGS = {"iptc": ["Keywords"], "xmp": ["Subject"], "both": ["Keywords", "Subject"]}


class Progress:
    """A one-line progress bar on stderr (plain periodic lines when not a terminal)."""

    def __init__(self, label: str, total: int) -> None:
        self.label, self.total, self.done = label, max(total, 1), 0
        self.tty = sys.stderr.isatty()
        self._last_pct = -1
        self._draw()

    def advance(self, n: int = 1) -> None:
        self.done = min(self.done + n, self.total)
        self._draw()

    def _draw(self) -> None:
        pct = self.done * 100 // self.total
        if self.tty:
            width = 30
            filled = width * self.done // self.total
            bar = "█" * filled + "░" * (width - filled)
            sys.stderr.write(f"\r{self.label} {bar} {self.done}/{self.total} ({pct}%)")
            sys.stderr.flush()
        elif pct // 10 != self._last_pct // 10 or self.done == self.total:
            sys.stderr.write(f"{self.label}: {self.done}/{self.total} ({pct}%)\n")
        self._last_pct = pct

    def finish(self) -> None:
        if self.tty:
            sys.stderr.write("\n")
            sys.stderr.flush()


def find_tool(name: str, override: str | None) -> str:
    path = override or shutil.which(name)
    if not path and name == "osxphotos":
        candidate = Path.home() / ".local/bin/osxphotos"
        path = str(candidate) if candidate.exists() else None
    if not path:
        sys.exit(f"error: {name} not found on PATH (see the requirements at the top of this script)")
    return path


def query_photos(osxphotos: str, args: argparse.Namespace) -> list[dict]:
    cmd = [osxphotos, "query", "--json"]
    if args.library:
        cmd += ["--library", args.library]
    if args.added_after:
        cmd += ["--added-after", args.added_after]
    if args.added_before:
        cmd += ["--added-before", args.added_before]
    print("Reading the Photos library…", file=sys.stderr)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write(proc.stderr[-2000:])
        if "Error copying" in proc.stderr or "Operation not permitted" in proc.stderr:
            sys.exit("error: can't read the Photos library; give this app Full Disk Access and restart it")
        sys.exit("error: osxphotos query failed")
    return json.loads(proc.stdout or "[]")


def as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [str(value)]


def embedded_keywords(exiftool: str, paths: list[str], tags: list[str]) -> dict[str, set[str]]:
    """Map each file path to the keywords embedded in it."""
    result: dict[str, set[str]] = {}
    if not paths:
        return result
    progress = Progress("Reading keywords from files", len(paths))
    chunk = 200  # exiftool per chunk, so the bar can move between chunks
    for start in range(0, len(paths), chunk):
        batch = paths[start : start + chunk]
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("\n".join(batch) + "\n")
            argfile = f.name
        try:
            cmd = [exiftool, "-j", "-q", "-q", "-charset", "filename=UTF8"]
            cmd += [f"-{t}" for t in ("IPTC:Keywords", "XMP:Subject")]
            cmd += ["-@", argfile]
            proc = subprocess.run(cmd, capture_output=True, text=True)
        finally:
            Path(argfile).unlink(missing_ok=True)
        for entry in json.loads(proc.stdout or "[]"):
            kws: set[str] = set()
            for tag in tags:
                kws.update(k.strip() for k in as_list(entry.get(tag)) if k.strip())
            result[entry["SourceFile"]] = kws
        progress.advance(len(batch))
    progress.finish()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Add keywords embedded in original files to Apple Photos (dry run unless --run).",
    )
    parser.add_argument("--added-after", metavar="DATE", help="only photos added on or after DATE, e.g. 2026-03-01")
    parser.add_argument("--added-before", metavar="DATE", help="only photos added before DATE")
    parser.add_argument("--library", metavar="PATH", help="Photos library (default: the last one opened)")
    parser.add_argument(
        "--source",
        choices=sorted(TEMPLATES),
        default="both",
        help="which embedded field to read: IPTC Keywords, XMP Subject, or both (default)",
    )
    parser.add_argument("--run", action="store_true", help="actually add the keywords (default: dry run)")
    parser.add_argument("--osxphotos", metavar="PATH", help="path to osxphotos")
    parser.add_argument("--exiftool", metavar="PATH", help="path to exiftool")
    parser.add_argument("--list", action="store_true", help="print every photo that would change")
    args = parser.parse_args()

    if sys.platform != "darwin":
        sys.exit("error: this needs macOS and the Photos app")
    osxphotos = find_tool("osxphotos", args.osxphotos)
    exiftool = find_tool("exiftool", args.exiftool)

    photos = query_photos(osxphotos, args)

    # Photos only lets us edit assets that are really in the library: not
    # items from shared albums, and not photos shared in Messages that were
    # never saved ("Invalid photo id" in osxphotos otherwise).
    skipped_shared = [p for p in photos if p.get("shared")]
    skipped_syndicated = [p for p in photos if p.get("syndicated") and not p.get("saved_to_library")]
    editable = [
        p
        for p in photos
        if not p.get("shared")
        and not (p.get("syndicated") and not p.get("saved_to_library"))
        and not p.get("intrash")
        and p.get("isphoto")
    ]
    missing = [p for p in editable if p.get("ismissing") or not p.get("path")]
    on_disk = [p for p in editable if not (p.get("ismissing") or not p.get("path"))]

    embedded = embedded_keywords(exiftool, [p["path"] for p in on_disk], EXIF_TAGS[args.source])

    to_change: list[tuple[dict, set[str]]] = []
    already_tagged = no_embedded = 0
    for p in on_disk:
        kws = embedded.get(p["path"], set())
        if not kws:
            no_embedded += 1
            continue
        new = kws - set(p.get("keywords") or [])
        if new:
            to_change.append((p, new))
        else:
            already_tagged += 1

    all_new = set().union(*(new for _, new in to_change)) if to_change else set()
    print()
    print(f"Photos matched:                       {len(photos)}")
    print(f"  skipped (shared album / Messages):  {len(skipped_shared) + len(skipped_syndicated)}")
    print(f"  original not downloaded yet:        {len(missing)}")
    print(f"  no keywords in the file:            {no_embedded}")
    print(f"  already have every keyword:         {already_tagged}")
    print(f"  will get keywords added:            {len(to_change)}")
    print(f"Distinct keywords to add:             {len(all_new)}")
    if missing:
        print("\nNot downloaded yet (run again once Photos has them):")
        for p in missing:
            print(f"  {p.get('original_filename')}  (added {str(p.get('date_added'))[:10]})")
    if args.list:
        print("\nWould change:")
        for p, new in sorted(to_change, key=lambda x: x[0].get("original_filename") or ""):
            print(f"  {p.get('original_filename')}: + {', '.join(sorted(new))}")

    if not to_change:
        print("\nNothing to do.")
        return

    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("\n".join(p["uuid"] for p, _ in to_change) + "\n")
        uuid_file = f.name
    try:
        cmd = [osxphotos, "batch-edit", "--verbose", "--uuid-from-file", uuid_file]
        if args.library:
            cmd += ["--library", args.library]
        for template in TEMPLATES[args.source]:
            cmd += ["--keyword", template]
        if not args.run:
            cmd.append("--dry-run")
        print(f"\n{'Adding' if args.run else 'Dry run: would add'} keywords to {len(to_change)} photos…", flush=True)
        progress = Progress("Adding keywords" if args.run else "Checking", len(to_change))
        changed = 0
        tail: list[str] = []
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        assert proc.stdout is not None
        for line in proc.stdout:
            tail = (tail + [line])[-40:]
            if line.startswith("Processing "):
                progress.advance()
            elif line.startswith("Setting keywords"):
                changed += 1
        proc.wait()
        progress.finish()
    finally:
        Path(uuid_file).unlink(missing_ok=True)

    if proc.returncode != 0:
        sys.stderr.write("".join(tail))
        sys.exit(f"error: osxphotos batch-edit failed after {changed} photos")
    if args.run:
        print(f"Done: added keywords to {changed} photos. Undo with: osxphotos batch-edit --undo")
    else:
        print(f"Dry run OK ({changed} photos). Run again with --run to apply.")


if __name__ == "__main__":
    main()
