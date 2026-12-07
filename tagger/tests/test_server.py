"""API tests. ExifTool is replaced with a stub script so these run anywhere."""

import json
import os
import stat
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from framelog_tagger import server
from framelog_tagger.scans import natural_key
from framelog_tagger.server import AppState, create_app


def _stub_exiftool(tmp_path: Path) -> str:
    """A fake exiftool that prints what a real one prints on success."""
    script = tmp_path / "stub_exiftool.py"
    script.write_text(
        "import sys\n"
        "if '-ver' in sys.argv: print('0.0'); sys.exit(0)\n"
        "if any('FAIL' in a for a in sys.argv): print('Error: stubbed failure', file=sys.stderr); sys.exit(1)\n"
        "print('    1 image files updated')\n"
    )
    if sys.platform == "win32":
        bat = tmp_path / "exiftool.bat"
        bat.write_text(f'@"{sys.executable}" "{script}" %*\n')
        return str(bat)
    sh = tmp_path / "exiftool"
    sh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    sh.chmod(sh.stat().st_mode | stat.S_IEXEC)
    return str(sh)


EXPORT = {
    "app": "framelog", "schema": 2, "roll": "Test roll",
    "entries": [
        {"frame": 1, "iso": "2026-08-30T14:05:12Z", "tz": "Asia/Tokyo", "lat": 40.5, "lon": -73.9},
        {"frame": 2, "iso": "2026-08-30T14:06:12Z", "notes": "FAIL me"},
    ],
}


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("FRAMELOG_TAGGER_CONFIG", str(tmp_path / "config.json"))
    scans = tmp_path / "scans"
    scans.mkdir()
    for name in ("2.jpg", "10.jpg", "1.jpg"):
        Image.new("RGB", (64, 40), (90, 60, 30)).save(scans / name)
    (scans / "readme.txt").write_text("not a scan")
    log = tmp_path / "roll.json"
    log.write_text(json.dumps(EXPORT), encoding="utf-8")
    state = AppState(exiftool=_stub_exiftool(tmp_path), default_tz="America/New_York")
    return {"client": TestClient(create_app(state)), "state": state, "scans": scans, "log": log, "tmp": tmp_path}


def _load(env, **extra):
    body = {"scans_dir": str(env["scans"]), "log_path": str(env["log"]), **extra}
    return env["client"].post("/api/load", json=body)


def test_natural_sort():
    assert sorted(["10.jpg", "2.jpg", "1.jpg", "img_9.jpg", "img_10.jpg"], key=natural_key) == \
        ["1.jpg", "2.jpg", "10.jpg", "img_9.jpg", "img_10.jpg"]


def test_foreign_host_is_refused(env):
    # DNS rebinding: a web page's own domain resolving to 127.0.0.1
    r = env["client"].get("/api/session", headers={"Host": "evil.example"})
    assert r.status_code == 400
    assert env["client"].get("/api/session", headers={"Host": "127.0.0.1:8765"}).status_code == 200


def test_foreign_origin_on_a_post_is_refused(env):
    c = env["client"]
    _load(env)
    for origin in ["https://evil.example", "http://localhost.evil.example", "null", "https://127.0.0.1:8765"]:
        assert c.post("/api/unload", headers={"Origin": origin}).status_code == 403, origin
    assert c.get("/api/session").json()["loaded"] is True


def test_local_origin_and_no_origin_work(env):
    c = env["client"]
    _load(env)
    assert c.post("/api/unload", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200
    _load(env)
    assert c.post("/api/unload", headers={"Origin": "http://localhost:9000"}).status_code == 200
    _load(env)
    assert c.post("/api/unload").status_code == 200
    assert c.get("/api/session").json()["loaded"] is False


def test_unloaded_session_and_409s(env):
    c = env["client"]
    j = c.get("/api/session").json()
    assert j["loaded"] is False and j["default_tz"] == "America/New_York" and j["exiftool"]
    assert c.get("/api/thumb/1.jpg").status_code == 409
    assert c.get("/api/preview/0").status_code == 409
    assert c.post("/api/write", json={"pairs": []}).status_code == 409
    page = c.get("/")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-cache"


def test_load_builds_session_and_resolves_zones(env):
    r = _load(env, camera="FM2", iso=400)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["loaded"] and j["roll"] == "Test roll" and j["tz"] == "America/New_York"
    assert (j["make"], j["camera"], j["film"], j["iso"]) == ("", "FM2", "", 400)
    assert [s["name"] for s in j["scans"]] == ["1.jpg", "2.jpg", "10.jpg"]
    assert Path(j["out_dir"]) == env["scans"] and j["in_place"]
    e0, e1 = j["entries"]
    assert e0["zone"] == "Asia/Tokyo" and e0["zone_source"] == "phone" and e0["offset"] == "+09:00"
    assert e0["local"] == "Aug 30, 23:05:12"
    assert e1["zone"] == "America/New_York" and e1["zone_source"] == "fallback" and e1["offset"] == "-04:00"
    assert e1["local"] == "Aug 30, 10:06:12"
    # the setup values are remembered for next time
    remembered = json.loads((env["tmp"] / "config.json").read_text())
    assert remembered["scans_dir"] == str(env["scans"]) and remembered["log_path"] == str(env["log"])
    # camera and film change roll to roll, so they start blank
    assert "camera" not in remembered and "iso" not in remembered
    assert "camera" not in env["client"].get("/api/session").json()["remembered"]


def test_load_without_log(env):
    c = env["client"]
    r = c.post("/api/load", json={"scans_dir": str(env["scans"]), "camera": "FM2", "film": "Portra 400"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["roll"] == "scans" and j["entries"] == [] and j["log_path"] == ""
    r = c.post("/api/write", json={"pairs": [{"scan": "1.jpg"}, {"scan": "2.jpg", "entry": None}]})
    assert r.status_code == 200 and r.json()["written"] == 2
    assert c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": 0}]}).status_code == 400
    r = c.post("/api/load", json={"scans_dir": str(env["scans"]), "log_path": str(env["tmp"] / "nope.json")})
    assert r.status_code == 400 and "log file not found" in r.json()["detail"]


def test_load_rejects_bad_input(env):
    c = env["client"]
    r = c.post("/api/load", json={"scans_dir": str(env["tmp"] / "nope"), "log_path": str(env["log"])})
    assert r.status_code == 400 and "scans folder not found" in r.json()["detail"]
    r = _load(env, tz="Mars/Olympus")
    assert r.status_code == 400 and "unknown time zone" in r.json()["detail"]
    bad = env["tmp"] / "bad.json"
    bad.write_text("{}")
    r = c.post("/api/load", json={"scans_dir": str(env["scans"]), "log_path": str(bad)})
    assert r.status_code == 400 and "not a Frame Log export" in r.json()["detail"]
    empty = env["tmp"] / "empty"
    empty.mkdir()
    r = c.post("/api/load", json={"scans_dir": str(empty), "log_path": str(env["log"])})
    assert r.status_code == 400 and "no JPEGs" in r.json()["detail"]


def test_large_thumbnail_for_big_cells(env):
    # The grid asks for the pixels a cell needs; past the small thumbnail it gets the large one, and only those two exist.
    from io import BytesIO
    c = env["client"]
    Image.new("RGB", (3000, 2000), (20, 90, 160)).save(env["scans"] / "1.jpg")
    assert _load(env).status_code == 200
    size = lambda r: Image.open(BytesIO(r.content)).size
    assert size(c.get("/api/thumb/1.jpg")) == (360, 240)
    assert size(c.get("/api/thumb/1.jpg", params={"size": 300})) == (360, 240)
    assert size(c.get("/api/thumb/1.jpg", params={"size": 500})) == (1600, 1067)
    assert size(c.get("/api/thumb/1.jpg", params={"size": 99999})) == (1600, 1067)


def test_thumbnail_and_preview(env):
    c = env["client"]
    assert _load(env).status_code == 200
    r = c.get("/api/thumb/2.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert c.get("/api/thumb/nope.jpg").status_code == 404
    r = c.get("/api/view/2.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert c.get("/api/thumb/2.jpg", params={"size": 5000}).status_code == 200
    assert c.get("/api/thumb/nope.jpg", params={"size": 5000}).status_code == 404
    assert c.get("/api/view/nope.jpg").status_code == 404
    r = c.get("/api/full/2.jpg")
    assert r.status_code == 200 and r.content == (env["scans"] / "2.jpg").read_bytes()
    assert c.get("/api/full/nope.jpg").status_code == 404
    args = c.get("/api/preview/0").json()["args"]
    assert "-DateTimeOriginal=2026:08:30 23:05:12" in args and "-OffsetTimeOriginal=+09:00" in args
    args = c.get("/api/preview/1").json()["args"]
    assert "-DateTimeOriginal=2026:08:30 10:06:12" in args and "-OffsetTimeOriginal=-04:00" in args
    assert c.get("/api/preview/5").status_code == 404


def test_write_copies_and_reports_per_file(env):
    c = env["client"]
    out = env["tmp"] / "out"
    assert _load(env, out_dir=str(out)).status_code == 200
    r = c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": 0}, {"scan": "2.jpg", "entry": 1}]})
    assert r.status_code == 200
    j = r.json()
    assert j["written"] == 1
    ok, bad = j["results"]
    assert ok["ok"] and Path(ok["path"]) == out / "1.jpg" and (out / "1.jpg").exists()
    assert not bad["ok"] and "stubbed failure" in bad["error"]
    assert (env["scans"] / "1.jpg").exists()  # originals untouched


def test_write_defaults_to_in_place(env):
    assert _load(env).status_code == 200
    j = env["client"].post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": 0}]}).json()
    assert j["written"] == 1 and Path(j["results"][0]["path"]) == env["scans"] / "1.jpg"
    assert not (env["scans"] / "tagged").exists()


def test_scan_version_follows_the_file(env):
    # The UI puts "v" in thumbnail URLs, so a rewritten file must get a new one.
    c, scan = env["client"], env["scans"] / "1.jpg"
    v1 = {sc["name"]: sc["v"] for sc in _load(env).json()["scans"]}["1.jpg"]
    assert v1 == scan.stat().st_mtime_ns
    Image.new("RGB", (64, 40), (0, 0, 200)).save(scan)
    os.utime(scan, ns=(v1 + 10**9, v1 + 10**9))   # don't rely on the clock having ticked
    v2 = {sc["name"]: sc["v"] for sc in _load(env).json()["scans"]}["1.jpg"]
    assert v2 == v1 + 10**9
    # An in-place write reports the file's version afterwards (the stub leaves the file alone, so touch it).
    os.utime(scan, ns=(v2 + 10**9, v2 + 10**9))
    j = c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": 0}]}).json()
    assert j["results"][0]["v"] == v2 + 10**9
    assert {sc["name"]: sc["v"] for sc in c.get("/api/session").json()["scans"]}["1.jpg"] == v2 + 10**9


def test_write_validates_input(env):
    c = env["client"]
    assert _load(env).status_code == 200
    assert c.post("/api/write", json={"pairs": [{"scan": "zzz.jpg", "entry": 0}]}).status_code == 400
    assert c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": 42}]}).status_code == 400
    env["state"].exiftool = None
    assert c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": 0}]}).status_code == 400


def test_unload_returns_to_setup(env):
    c = env["client"]
    assert _load(env).status_code == 200
    j = c.post("/api/unload").json()
    assert j["loaded"] is False and j["remembered"]["scans_dir"] == str(env["scans"])
    assert c.get("/api/preview/0").status_code == 409


def test_pick_endpoint_delegates_to_native_dialog(env, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "native_pick", lambda kind, title, initial: (calls.append((kind, title, initial)) or {"path": "/chosen"}))
    r = env["client"].post("/api/pick", json={"kind": "folder", "title": "T", "initial": "/start"})
    assert r.json() == {"path": "/chosen"} and calls == [("folder", "T", "/start")]


def _card(j, entry_id):
    return next(e for e in j["entries"] if e["id"] == entry_id)


def test_edit_marks_card_edited_and_revert_restores(env):
    c = env["client"]
    j = _load(env).json()
    assert [e["status"] for e in j["entries"]] == ["original", "original"]
    e0 = _card(j, 0)
    fields = {"frame": 1, "local": e0["local_iso"], "tz": "Asia/Tokyo", "lat": 40.5, "lon": -73.9}
    # same values back (the editor saves whole seconds): still original
    assert _card(c.put("/api/entries/0", json=fields).json(), 0)["status"] == "original"
    j = c.put("/api/entries/0", json={**fields, "local": "2026-08-30T23:10:00", "lens": "50mm"}).json()
    e0 = _card(j, 0)
    assert e0["status"] == "edited" and e0["iso"] == "2026-08-30T14:10:00Z" and e0["lens"] == "50mm"
    assert "-LensModel=50mm" in c.get("/api/preview/0").json()["args"]
    assert _card(c.post("/api/entries/0/revert").json(), 0)["status"] == "original"
    assert c.delete("/api/entries/0").status_code == 400   # log cards can't be deleted


def test_edit_validates(env):
    c = env["client"]
    _load(env)
    assert c.put("/api/entries/0", json={"frame": 1, "tz": "Mars/Olympus"}).status_code == 400
    assert c.put("/api/entries/0", json={"frame": 1, "lat": 40.5}).status_code == 400
    assert c.put("/api/entries/0", json={"frame": 1, "local": "yesterday"}).status_code == 400
    assert c.put("/api/entries/9", json={"frame": 1}).status_code == 404


def test_paste_and_new_cards(env):
    c = env["client"]
    _load(env)
    j = c.post("/api/entries", json={"copy_of": 0}).json()
    copy = _card(j, j["created"])
    assert copy["status"] == "added" and copy["added"] == "copy of #1" and copy["lat"] == 40.5
    j = c.post("/api/entries", json={"fields": {"frame": 7, "lens": "28mm"}}).json()
    new = _card(j, j["created"])
    assert new["status"] == "added" and new["added"] == "new" and new["local"] == "" and new["iso"] == ""
    # no time: no date tags, but the rest is written
    args = c.get(f"/api/preview/{new['id']}").json()["args"]
    assert "-LensModel=28mm" in args and not any(a.startswith("-DateTimeOriginal") for a in args)
    r = c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": copy["id"]}, {"scan": "10.jpg", "entry": new["id"]}]})
    assert r.json()["written"] == 2
    assert c.post(f"/api/entries/{new['id']}/revert").status_code == 400
    j = c.delete(f"/api/entries/{new['id']}").json()
    assert new["id"] not in [e["id"] for e in j["entries"]]
    # ids are never reused
    assert c.post("/api/entries", json={"copy_of": 1}).json()["created"] == new["id"] + 1
    assert c.post("/api/entries", json={}).status_code == 400


def test_cards_without_a_log(env):
    c = env["client"]
    c.post("/api/load", json={"scans_dir": str(env["scans"])})
    j = c.post("/api/entries", json={"fields": {"frame": 1, "local": "2026-08-30T10:00:00"}}).json()
    assert _card(j, j["created"])["offset"] == "-04:00"   # fallback zone
    r = c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": j["created"]}, {"scan": "2.jpg"}]})
    assert r.json()["written"] == 2


def test_keywords_roll_wide_per_scan_and_library(env):
    c = env["client"]
    Image.new("RGB", (64, 40)).save(env["scans"] / "1.jpg", xmp=(
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:subject><rdf:Bag>'
        b'<rdf:li>old</rdf:li></rdf:Bag></dc:subject></rdf:Description></rdf:RDF></x:xmpmeta>'))
    j = _load(env, make="Nikon", camera="FE", film="Portra 400", iso=400).json()
    assert j["roll_keywords"] == ["Nikon FE", "Portra 400"]
    assert j["scans"][0]["keywords"] == ["old"]
    assert [k["name"] for k in j["keywords"]] == ["old"]   # keywords found in the scans join the library

    lib = c.post("/api/keywords", json={"add": ["beach", "Old"]}).json()["keywords"]
    assert [k["name"] for k in lib] == ["beach", "old"]   # "Old" is the same keyword as "old"

    args = c.get("/api/preview/0", params={"scan": "1.jpg", "kw": ["beach"]}).json()["args"]
    assert [a for a in args if "Subject" in a] == [
        "-XMP-dc:Subject=Nikon FE", "-XMP-dc:Subject=Portra 400", "-XMP-dc:Subject=beach"]

    r = c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "entry": 0, "keywords": ["beach"]}]}).json()
    assert r["written"] == 1
    counts = {k["name"]: k["count"] for k in r["keywords"]}
    assert counts == {"Nikon FE": 1, "Portra 400": 1, "beach": 1, "old": 0}
    assert {k["name"] for k in json.loads((env["tmp"] / "keywords.json").read_text())["keywords"]} == set(counts)
    assert env["state"].session.scans[0].keywords == ["Nikon FE", "Portra 400", "beach"]

    lib = c.post("/api/keywords", json={"remove": ["OLD"]}).json()["keywords"]
    assert "old" not in {k["name"] for k in lib}


def test_scan_without_a_card_is_written_when_a_log_is_loaded(env, monkeypatch):
    # A scan in a column with no card still gets the roll-wide tags, its keywords and its named faces;
    # only the card's date, GPS and gear are missing.
    c = env["client"]
    written = {}
    monkeypatch.setattr(server, "write_tags", lambda exe, src, dst, args: written.__setitem__(src.name, args))
    monkeypatch.setattr(server, "read_regions", lambda exe, paths: [])   # no regions in the file yet
    assert _load(env, make="Nikon", camera="FE", film="Portra 400", iso=400).status_code == 200
    r = c.post("/api/write", json={"pairs": [
        {"scan": "1.jpg", "entry": 0, "keywords": ["beach"]},
        {"scan": "10.jpg", "entry": None, "keywords": ["dog"], "faces": [{"box": [0.1, 0.1, 0.2, 0.3], "name": "Alice"}]},
    ]})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["written"] == 2
    lone = next(res for res in j["results"] if res["scan"] == "10.jpg")
    assert lone["ok"] and lone["entry"] is None and lone["faces"] == 1
    args = written["10.jpg"]
    assert {"-Make=Nikon", "-Model=FE", "-ISO=400", "-UserComment=roll: Test roll | film: Portra 400"} <= set(args)
    assert [a for a in args if a.startswith("-XMP-dc:Subject=")] == [
        "-XMP-dc:Subject=Nikon FE", "-XMP-dc:Subject=Portra 400", "-XMP-dc:Subject=dog", "-XMP-dc:Subject=Alice"]
    assert not any(a.startswith(("-DateTimeOriginal", "-GPS", "-LensModel", "-ImageDescription")) for a in args)
    # the paired scan still gets its card's tags
    assert "-DateTimeOriginal=2026:08:30 23:05:12" in written["1.jpg"] and "-GPSLatitude=40.5" in written["1.jpg"]


def test_keywords_cleared_only_when_the_scan_had_some(env):
    c = env["client"]
    _load(env)   # no camera or film: no roll keywords
    assert not any("Subject" in a for a in c.get("/api/preview/0", params={"scan": "1.jpg"}).json()["args"])
    env["state"].session.scans[0].keywords = ["old"]
    assert "-XMP-dc:Subject=" in c.get("/api/preview/0", params={"scan": "1.jpg"}).json()["args"]


def test_set_exiftool_validates_remembers_and_clears(env, monkeypatch):
    c, state = env["client"], env["state"]
    stub = state.exiftool
    state.exiftool = None
    assert c.post("/api/exiftool", json={"path": str(env["tmp"] / "nope")}).status_code == 400
    assert state.exiftool is None
    j = c.post("/api/exiftool", json={"path": f'"{stub}"'}).json()   # quotes from "Copy as path" are tolerated
    assert j["exiftool"] == stub and j["exiftool_saved"] == stub and state.exiftool == stub
    assert c.get("/api/session").json()["exiftool_saved"] == stub
    monkeypatch.setattr(server, "find_exiftool", lambda explicit=None: None)
    j = c.post("/api/exiftool", json={"path": ""}).json()
    assert j["exiftool"] is None and j["exiftool_saved"] == "" and state.exiftool is None


def test_setup_finds_the_export_next_to_the_scans_folder(env):
    (env["tmp"] / "notes.json").write_text('{"not": "an export"}', encoding="utf-8")
    j = env["client"].post("/api/setup/look", json={"scans_dir": str(env["scans"])}).json()
    assert [x["path"] for x in j["exports"]] == [str(env["log"])]
    x = j["exports"][0]
    assert x["roll"] == "Test roll" and x["frames"] == 2 and x["first"] == "2026-08-30T14:05:12Z"
    assert x["no_zone"] == 1   # frame 2 has no zone: the setup screen keeps the fallback zone in view
    assert j["renamed"] is None and j["log"] is None


def test_setup_describes_the_export_you_picked(env):
    j = env["client"].post("/api/setup/look", json={"scans_dir": "", "log_path": str(env["log"])}).json()
    assert j["log"]["roll"] == "Test roll" and j["exports"] == []
    bad = env["tmp"] / "bad.json"
    bad.write_text("[]", encoding="utf-8")
    assert env["client"].post("/api/setup/look", json={"log_path": str(bad)}).json()["log"] is None


def test_a_renamed_folder_names_the_roll(env):
    folder = env["tmp"] / "2026-10 Lisbon"
    folder.mkdir()
    for i in (1, 2):
        Image.new("RGB", (64, 40)).save(folder / f"2026-10 Lisbon-{i:02d}.jpg")
    assert env["client"].post("/api/setup/look", json={"scans_dir": str(folder)}).json()["renamed"] == "2026-10 Lisbon"
    s = env["client"].post("/api/load", json={"scans_dir": str(folder), "log_path": str(env["log"])}).json()
    assert s["roll"] == "2026-10 Lisbon"   # the name you renamed it to, not the export's "Test roll"
    assert _load(env).json()["roll"] == "Test roll"   # a folder not renamed here: the export's


def _xmp(body: bytes) -> bytes:
    return (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
            + body + b'</rdf:RDF></x:xmpmeta>')


def test_rating_and_caption_are_read_from_the_files(env):
    # Lightroom writes the rating as an attribute, ExifTool as an element
    Image.new("RGB", (64, 40)).save(env["scans"] / "1.jpg", xmp=_xmp(
        b'<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/" xmp:Rating="4">'
        b'<dc:description><rdf:Alt><rdf:li xml:lang="x-default">Mom &amp; Dad</rdf:li></rdf:Alt></dc:description>'
        b'</rdf:Description>'))
    Image.new("RGB", (64, 40)).save(env["scans"] / "2.jpg", xmp=_xmp(
        b'<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/"><xmp:Rating>2</xmp:Rating></rdf:Description>'))
    Image.new("RGB", (64, 40)).save(env["scans"] / "10.jpg", xmp=_xmp(
        b'<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="-1"/>'))   # Lightroom's reject
    scans = {s["name"]: s for s in _load(env).json()["scans"]}
    assert (scans["1.jpg"]["rating"], scans["1.jpg"]["caption"]) == (4, "Mom & Dad")
    assert (scans["2.jpg"]["rating"], scans["2.jpg"]["caption"]) == (2, "")
    assert scans["10.jpg"]["rating"] == 0


def test_rating_and_caption_written_and_cleared(env, monkeypatch):
    c = env["client"]
    written = {}   # the args other than the roll's comment
    monkeypatch.setattr(server, "write_tags", lambda exe, src, dst, args: written.__setitem__(
        src.name, [a for a in args if not a.startswith("-UserComment")]))
    _load(env)
    # without a log card: the caption and rating are still written
    r = c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "caption": "Mom", "rating": 3}]}).json()
    assert r["results"][0]["ok"] and (r["results"][0]["caption"], r["results"][0]["rating"]) == ("Mom", 3)
    assert written["1.jpg"] == ["-ImageDescription=Mom", "-XMP-dc:Description=Mom", "-XMP-xmp:Rating=3"]
    scan = env["state"].session.scans[0]
    assert (scan.caption, scan.rating) == ("Mom", 3)   # in place: the file has them now
    # taken off again: cleared, since the file has them
    c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "caption": "", "rating": 0}]})
    assert written["1.jpg"] == ["-ImageDescription=", "-XMP-dc:Description=", "-XMP-xmp:Rating="]
    assert (scan.caption, scan.rating) == ("", 0)
    # and with nothing in the file, nothing to clear
    c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "caption": "", "rating": 0}]})
    assert written["1.jpg"] == []
    assert c.post("/api/write", json={"pairs": [{"scan": "1.jpg", "rating": 6}]}).status_code == 400


def test_caption_replaces_the_cards_notes(env, monkeypatch):
    c = env["client"]
    written = {}
    monkeypatch.setattr(server, "write_tags", lambda exe, src, dst, args: written.__setitem__(src.name, args))
    _load(env)
    assert "-XMP-dc:Description=FAIL me" in c.post("/api/preview", json={"scan": "2.jpg", "entry": 1}).json()["args"]
    args = c.post("/api/preview", json={"scan": "2.jpg", "entry": 1, "caption": "the harbour", "rating": 5}).json()["args"]
    assert "-XMP-dc:Description=the harbour" in args and "-XMP-xmp:Rating=5" in args
    assert not any("FAIL" in a for a in args)
    c.post("/api/write", json={"pairs": [{"scan": "2.jpg", "entry": 1}]})
    assert env["state"].session.scans[1].caption == "FAIL me"   # the notes went in as the caption
