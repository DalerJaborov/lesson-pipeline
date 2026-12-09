#!/usr/bin/env python3
"""Offline test (fake data, no network, no ffmpeg): resume skips finished items/lessons in fetch.py, merge.py writes _state.json.
Run: python test_resume.py"""
import importlib, json, os, sys, tempfile
from pathlib import Path

os.environ["LESSON_FRAMES"] = "false"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lessonlib as L

ITEMS = [(Path("a/1 Intro.mp4"), "url", "u1"), (Path("a/2 Second.mp4"), "url", "u2"),
         (Path("readme.txt"), "url", "u3"), (Path("b/3 Third.mp4"), "url", "u4")]


def run_fetch(skip):
    """one fake fetch run in a fresh folder; returns (meta, downloaded refs, split calls)"""
    d = Path(tempfile.mkdtemp(prefix="lt-"))
    os.chdir(d)
    sf = d / "skip.json"
    if skip is not None:
        sf.write_text(json.dumps(skip), encoding="utf-8")
        os.environ["LESSON_SKIP_FILE"] = str(sf)
    else:
        os.environ.pop("LESSON_SKIP_FILE", None)
    os.environ["LESSON_URL"] = "https://example.invalid/x"
    os.environ.pop("GITHUB_OUTPUT", None)
    import fetch as F
    importlib.reload(F)
    got, splits = [], []

    def fake_fetch_item(kind, ref, rel, tmp):
        tmp.mkdir(parents=True, exist_ok=True)
        got.append(ref)
        p = tmp / (L.safe(rel.stem) + rel.suffix.lower())
        p.write_bytes(b"x")
        return [(p, rel, None)]

    def fake_split(p, lid):
        splits.append(lid)
        return 600.0, [{"f": f"{lid}/000.ogg", "s": 0.0, "d": 600.0}], -20.0

    L.resolve = lambda url: ("Fake Course", list(ITEMS))
    L.fetch_item = fake_fetch_item
    L.is_media = lambda p: True
    L.has_audio = lambda p: True  # the fake files are not real media
    L.pause = lambda *a: None
    F.split_audio = fake_split
    F.main()
    return json.loads((d / "meta.json").read_text(encoding="utf-8")), got, splits, d


def test_fetch():
    m, got, splits, _ = run_fetch(None)
    assert got == ["u3", "u1", "u2", "u4"], got  # docs first
    assert [l["lid"] for l in m["lessons"]] == ["01-1_Intro", "02-2_Second", "03-3_Third"], m["lessons"]
    assert m["lessons"][0]["key"] == "a/1 Intro.mp4" and m["lessons"][0]["item"] == "a/1 Intro.mp4"
    assert m["items"]["a/2 Second.mp4"]["bad"] is False

    # items 1+2 finished: only the document (passwords) and item 4 are fetched, numbering continues at 03
    skip = {"v": 1, "items": {L.hkey("a/1 Intro.mp4"): 1, L.hkey("a/2 Second.mp4"): 1}, "lessons": []}
    m, got, splits, _ = run_fetch(skip)
    assert got == ["u3", "u4"], got
    assert [l["lid"] for l in m["lessons"]] == ["03-3_Third"], m["lessons"]
    assert m["skipped"] == {"items": 2, "lessons": 2}, m["skipped"]

    # everything finished: nothing downloaded at all (documents too), no lessons, no error
    skip["items"][L.hkey("b/3 Third.mp4")] = 1
    skip["items"][L.hkey("readme.txt")] = 0
    m, got, splits, _ = run_fetch(skip)
    assert got == [] and m["lessons"] == [] and splits == [], (got, m["lessons"])

    # lesson-level skip inside a not skipped item: downloaded, but not cut
    m, got, splits, _ = run_fetch({"v": 1, "items": {}, "lessons": [L.hkey("a/2 Second.mp4")]})
    assert len(got) == 4 and "02-2_Second" not in splits and len(splits) == 2, (got, splits)
    assert [l["lid"] for l in m["lessons"]] == ["01-1_Intro", "03-3_Third"]

    # broken skip file: process everything
    d = Path(tempfile.mkdtemp(prefix="lt-"))
    (d / "s.json").write_text("not json", encoding="utf-8")
    assert L.load_skip(str(d / "s.json")) == {"items": {}, "lessons": set()}
    assert L.hkey("Урок 1.mp4") == L.hkey("Урок 1.mp4") and len(L.hkey("x")) == 10


def test_merge():
    d = Path(tempfile.mkdtemp(prefix="lt-"))
    os.chdir(d)
    (d / "parts").mkdir()
    ch = lambda lid, n: [{"f": f"{lid}/{i:03d}.ogg", "s": i * 300.0, "d": 300.0} for i in range(n)]
    lessons = [
        {"lid": "01-ok", "name": "ok", "key": "k/ok.mp4", "item": "k/ok.mp4", "dur": 300.0, "chunks": ch("01-ok", 1), "frames": 0, "done": False},
        {"lid": "02-quiet", "name": "quiet", "key": "k/quiet.mp4", "item": "k/quiet.mp4", "dur": 300.0, "chunks": ch("02-quiet", 1), "frames": 0, "done": False, "db": -70},
        {"lid": "03-partial", "name": "partial", "key": "k/partial.mp4", "item": "k/partial.mp4", "dur": 600.0, "chunks": ch("03-partial", 2), "frames": 0, "done": False},
    ]
    meta = {"course": "Fake", "lessons": lessons, "other": [], "links": [], "items": {"k/ok.mp4": {"bad": False, "other": [], "links": []}},
            "skipped": {"items": 0, "lessons": 4}}
    (d / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    part = lambda lid, i, segs, db: (d / "parts" / f"{lid}__{i:03d}.json").write_text(json.dumps({"lang": "ru", "segs": segs, "db": db}), encoding="utf-8")
    part("01-ok", 0, [[1.0, "Hello there this is a real sentence."]], -20)
    part("02-quiet", 0, [], -70)
    part("03-partial", 0, [[1.0, "Only the first half was transcribed."]], -20)
    import merge
    importlib.reload(merge)
    merge.main()
    st = json.loads((d / "out" / "_state.json").read_text(encoding="utf-8"))
    kinds = {l["lid"]: l["kind"] for l in st["lessons"]}
    assert kinds == {"01-ok": "ok", "02-quiet": "silent", "03-partial": "bad"}, kinds
    assert st["course"] == "Fake" and st["skipped"]["lessons"] == 4 and st["new"] == 3
    quiet = next(l for l in st["lessons"] if l["lid"] == "02-quiet")
    assert "no audio" in quiet["row"][5]
    bad = next(l for l in st["lessons"] if l["lid"] == "03-partial")
    assert "not transcribed" in bad["row"][5] and "1 audio chunk" in bad["warn"], bad


if __name__ == "__main__":
    test_fetch()
    test_merge()
    print("OK: resume tests passed")
