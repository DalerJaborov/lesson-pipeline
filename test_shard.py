#!/usr/bin/env python3
"""Offline tests (fake data, no network/ffmpeg/model): Tajik language rule, chunk retries + final check, short-lessons-first, YouTube audio bundle.
Run: python test_shard.py"""
import json, os, subprocess, sys, tarfile, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lessonlib as L
import shard as SH


def test_lang():
    os.environ["LESSON_LANG"] = "auto"
    cl = L.choose_lang
    assert cl([("ar", .6), ("ru", .2), ("en", .1)]) == ("tg", False)            # Arabic guess -> Tajik
    for code in ("fa", "ur", "ps", "tg"):
        assert cl([("ru", .1), (code, .7)]) == ("tg", False), code
    assert cl([("uz", .5), ("fa", .3), ("ru", .1)]) == ("tg", False)             # strong Persian behind uzbek
    assert cl([("uz", .8), ("fa", .05)]) == ("uz", False)                        # weak -> keep
    assert cl([("ru", .9), ("ar", .05)]) == ("ru", False)
    assert cl([("ru", .6), ("en", .3)]) == (None, True)                          # mixed ru/en unchanged
    assert cl([("ru", .6), ("en", .3)], mixed_ok=False) == ("ru", False)
    assert cl([("de", .9)]) == ("ru", False)                                     # nothing known -> ru (old behaviour)

    class M:  # fake whisper model
        def detect_language(self, audio, language_detection_segments=5):
            return "ar", .8, [("ar", .8), ("ru", .1)]
    assert L.pick_lang(M(), None) == ("tg", False)
    os.environ["LESSON_LANG"] = "ru"                                             # manual choice wins
    assert L.pick_lang(M(), None) == ("ru", False)
    os.environ["LESSON_LANG"] = "en"
    assert L.pick_lang(M(), None) == ("en", False)
    os.environ["LESSON_LANG"] = "auto"


def test_order_and_retry():
    todo = [["02-long", 0, "f", 0, 3600.0], ["01-short", 0, "f", 0, 120.0], ["01-short", 1, "f", 60, 120.0], ["03-mid", 0, "f", 0, 900.0], ["00-old", 0, "f", 0]]
    assert [t[0] for t in SH.order(todo)] == ["00-old", "01-short", "01-short", "03-mid", "02-long"]

    out = Path(tempfile.mkdtemp(prefix="sh-")) / "parts"
    calls = {}
    msgs = []

    def chunk_fn(model, au, start):
        calls[au] = calls.get(au, 0) + 1
        if au == "flaky" and calls[au] < 3:         # fails twice, third try (= 2 retries) works
            raise RuntimeError("boom")
        if au == "dead":                            # never works
            raise RuntimeError("dead")
        return {"lang": "ru", "segs": [[start, "text " + au]]}

    items = [["a", 0, "ok", 0.0, 100.0], ["b", 0, "flaky", 5.0, 200.0], ["c", 0, "dead", 0.0, 300.0]]
    missing = SH.run_chunks(items, out, lambda: object(), lambda f: f, chunk_fn, msgs.append)
    assert [m[:2] for m in missing] == [["c", 0]], missing
    assert (out / "a__000.json").exists() and (out / "b__000.json").exists() and not (out / "c__000.json").exists()
    assert calls["ok"] == 1 and calls["flaky"] == 3 and calls["dead"] == 4, calls   # 1 + 2 retries, then one last pass
    assert json.loads((out / "b__000.json").read_text(encoding="utf-8"))["segs"][0][0] == 5.0
    assert any("missing" in m for m in msgs)
    # a partial/broken file of a failed chunk is not left behind
    (out / "d__000.json").write_text("junk")
    SH.run_chunks([["d", 0, "ok", 0.0, 1.0]], out, lambda: object(), lambda f: f, chunk_fn, msgs.append)
    assert json.loads((out / "d__000.json").read_text(encoding="utf-8"))["lang"] == "ru"


def test_bundle_and_numbering():
    """audio from the window: 'lessonaudio:<url>' -> encrypted tar of NN~id~title.ogg, keeps the numbers the window gave."""
    assert L.resolve("lessonaudio:https://example.invalid/x.enc")[1][0][1] == "encbundle"
    d = Path(tempfile.mkdtemp(prefix="bd-"))
    src = d / "src"
    src.mkdir()
    for n in ("03~abcdefghijk~Intro.ogg", "07~lmnopqrstuv~Part two.ogg"):
        (src / n).write_bytes(b"x")
    tar = d / "b.tar"
    with tarfile.open(tar, "w") as t:
        for f in sorted(src.iterdir()):
            t.add(f, arcname=f.name)
    openssl = next((p for p in (r"C:\Program Files\Git\usr\bin\openssl.exe", "openssl") if (Path(p).exists() or p == "openssl")), "openssl")
    if subprocess.run([openssl, "version"], capture_output=True).returncode == 0:
        env = dict(os.environ, LESSON_PASS="test-pass")
        subprocess.run([openssl, "enc", "-aes-256-cbc", "-pbkdf2", "-salt", "-pass", "env:LESSON_PASS", "-in", str(tar), "-out", str(d / "b.enc")], check=True, env=env)
        L.download = lambda url, path, tries=6: (path.write_bytes((d / "b.enc").read_bytes()) or True)
        os.environ["LESSON_PASS"] = "test-pass"
        got = L.fetch_item("encbundle", "https://example.invalid/x.enc", Path("bundle"), d / "tmp")
        assert [g[1].name for g in got] == ["03~abcdefghijk~Intro.ogg", "07~lmnopqrstuv~Part two.ogg"], got
    # numbering inside PCourse.lesson
    os.chdir(d)
    os.environ["LESSON_URL"] = "x"
    import fetch as F
    c = F.PCourse("yt")
    F.split_audio = lambda p, lid: (60.0, [{"f": f"{lid}/000.ogg", "s": 0.0, "d": 60.0}], -20.0)
    c.cur_key = "03~abcdefghijk~Intro.ogg"
    c.lesson(Path("x.ogg"), "03~abcdefghijk~Intro.ogg")
    c.cur_key = "07~lmnopqrstuv~Part two.ogg"
    c.lesson(Path("x.ogg"), "07~lmnopqrstuv~Part two.ogg")
    assert [l["lid"] for l in F.meta["lessons"]] == ["03-Intro", "07-Part_two"], [l["lid"] for l in F.meta["lessons"]]
    assert F.meta["lessons"][0]["key"] == "03~abcdefghijk~Intro.ogg"


if __name__ == "__main__":
    test_lang()
    test_order_and_retry()
    test_bundle_and_numbering()
    print("OK: shard/lang/bundle tests passed")
