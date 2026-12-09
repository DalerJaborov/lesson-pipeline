#!/usr/bin/env python3
"""Offline tests for the robustness fixes (small synthetic data; real ffmpeg/ffprobe only where present, otherwise those parts are skipped):
silent / broken files do not abort the run, dead links fail fast, curl guards, multi-volume archive grouping, frame size, Vimeo ids, workflow disk hygiene.
Run: python test_robust.py"""
import importlib, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

os.environ["LESSON_FRAMES"] = "false"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lessonlib as L

HAS_FF = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def ff(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *args], check=True)


def fresh(prefix="rb-"):
    d = Path(tempfile.mkdtemp(prefix=prefix))
    os.chdir(d)
    return d


# ---------------------------------------------------------------- 3. silent / broken files do not abort the run
def run_fetch(files, split=None):
    """files: {relative name: path of a real file}; returns (meta, state, dir)"""
    d = fresh()
    os.environ["LESSON_URL"] = "https://example.invalid/x"
    os.environ.pop("GITHUB_OUTPUT", None)
    os.environ.pop("LESSON_SKIP_FILE", None)
    import fetch as F
    importlib.reload(F)
    items = [(Path(n), "url", n) for n in files]

    def fake_fetch_item(kind, ref, rel, tmp):
        tmp.mkdir(parents=True, exist_ok=True)
        p = tmp / (L.safe(rel.stem) + rel.suffix.lower())
        shutil.copy(files[ref], p)
        return [(p, rel, None)]

    L.resolve = lambda url: ("Fake Course", list(items))
    L.fetch_item = fake_fetch_item
    L.pause = lambda *a: None
    if split:
        real = F.split_audio
        F.split_audio = lambda p, lid: split(real, p, lid)
    F.main()
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    import merge
    importlib.reload(merge)
    merge.main()
    return meta, json.loads((d / "out" / "_state.json").read_text(encoding="utf-8")), d


def test_silent_and_broken():
    if not HAS_FF:
        print("skip: no ffmpeg")
        return
    src = fresh("rb-src-")
    ff("-f", "lavfi", "-i", "sine=frequency=300:duration=3", "-f", "lavfi", "-i", "testsrc=d=3:s=320x180:r=5", "-pix_fmt", "yuv420p", "-shortest", str(src / "sound.mp4"))
    ff("-f", "lavfi", "-i", "testsrc=d=3:s=320x180:r=5", "-pix_fmt", "yuv420p", str(src / "silent.mp4"))
    (src / "broken.mp4").write_bytes(os.urandom(5000))
    assert L.has_audio(src / "sound.mp4") is True and L.has_audio(src / "silent.mp4") is False and L.has_audio(src / "broken.mp4") is None
    assert abs(L.media_duration(src / "silent.mp4") - 3) < 0.6
    # the original failure mode: ffmpeg -vn on a file without audio exits with an error
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src / "silent.mp4"), "-vn", "-ac", "1", str(src / "x.wav")])
    assert r.returncode != 0

    def split(real, p, lid):  # one lesson fails inside ffmpeg, the others use the real function
        if "boom" in lid:
            raise subprocess.CalledProcessError(1, ["ffmpeg", str(p)])
        return real(p, lid)

    files = {}
    for n, base in (("a_sound.mp4", "sound.mp4"), ("b_silent.mp4", "silent.mp4"), ("c_broken.mp4", "broken.mp4"), ("d_boom.mp4", "sound.mp4"), ("e_sound.mp4", "sound.mp4")):
        shutil.copy(src / base, src / n)
        files[n] = src / n
    meta, st, d = run_fetch(files, split)
    recs = {l["lid"]: l for l in meta["lessons"]}
    # the corrupt file is not a lesson (handle() sees "not a playable media file" and the item is marked bad)
    assert sorted(recs) == ["01-a_sound", "02-b_silent", "03-d_boom", "04-e_sound"], sorted(recs)
    assert meta["items"]["c_broken.mp4"]["bad"] is True and meta["items"]["a_sound.mp4"]["bad"] is False
    assert recs["01-a_sound"]["chunks"] and recs["04-e_sound"]["chunks"], "later lessons must still be processed"
    assert recs["02-b_silent"]["chunks"] == [] and recs["02-b_silent"]["db"] is None and recs["02-b_silent"]["dur"] > 2
    assert recs["03-d_boom"].get("bad") and not (Path("audio") / "03-d_boom").exists()
    kinds = {l["lid"]: l["kind"] for l in st["lessons"]}
    assert kinds["02-b_silent"] == "silent" and kinds["03-d_boom"] == "bad", kinds
    assert kinds["01-a_sound"] in ("ok", "silent", "bad") and kinds["04-e_sound"] in ("ok", "silent", "bad"), kinds  # (no shard ran here, so chunks count as missing)
    rows = {l["lid"]: l["row"] for l in st["lessons"]}
    assert "no audio" in rows["02-b_silent"][5] and "could not be processed" in rows["03-d_boom"][5], rows
    assert list(Path("out").rglob("03-d_boom/transcript.txt")), "the failed lesson still gets a placeholder transcript"


# ---------------------------------------------------------------- 2. frames: 1280 px, q3
def test_frames_size():
    assert L.FRAME_W == 1280 and L.FRAME_Q == 3
    if not HAS_FF:
        print("skip: no ffmpeg")
        return
    d = fresh("rb-fr-")
    ff("-f", "lavfi", "-i", "testsrc=d=4:s=1920x1080:r=10", "-g", "5", "-pix_fmt", "yuv420p", str(d / "big.mp4"))
    ff("-f", "lavfi", "-i", "testsrc=d=3:s=640x360:r=10", "-g", "5", "-pix_fmt", "yuv420p", str(d / "small.mp4"))
    L.FRAMES = True

    def width(f):
        return int(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width", "-of", "csv=p=0", str(f)], capture_output=True, text=True).stdout.strip())

    n = L.frames(d / "big.mp4", d / "big")
    assert n >= 1 and all(width(f) == 1280 for f in (d / "big" / "frames").glob("*.jpg")), n
    n = L.frames(d / "small.mp4", d / "small")
    assert n >= 1 and all(width(f) == 640 for f in (d / "small" / "frames").glob("*.jpg")), "small video must not be upscaled"
    L.FRAMES = False


# ---------------------------------------------------------------- 4. downloads
class R:  # fake CompletedProcess
    def __init__(self, out="", err="", rc=0):
        self.stdout, self.stderr, self.returncode = out, err, rc


def test_download_rules():
    calls, sleeps = [], []
    real_run, real_sleep = L.subprocess.run, L.time.sleep
    L.time.sleep = lambda s: sleeps.append(s)
    d = Path(tempfile.mkdtemp(prefix="rb-dl-"))
    try:
        for code in ("404", "403", "410"):
            calls.clear()
            L.subprocess.run = lambda cmd, **kw: (calls.append(cmd), R(code))[1]
            try:
                L.download("http://x/y", d / "f.bin")
                raise AssertionError("must raise")
            except L.LinkClosed as e:
                assert "закрыта" in str(e) and "паролем" in str(e)
            assert len(calls) == 1 and not sleeps, (code, len(calls), sleeps)
        cmd = calls[0]
        for opt, val in (("--connect-timeout", "30"), ("--speed-limit", "10000"), ("--speed-time", "120")):
            assert cmd[cmd.index(opt) + 1] == val, cmd
        # 5xx / 429 / no connection: retried, then a plain False (the item is marked failed, not the whole run)
        for code in ("503", "429", "000"):
            calls.clear()
            L.subprocess.run = lambda cmd, **kw: (calls.append(cmd), R(code, "curl: (28) timeout"))[1]
            assert L.download("http://x/y", d / "f.bin", tries=3) is False and len(calls) == 3
        # success after a transient error
        seq = iter(["503", "200"])

        def flaky(cmd, **kw):
            c = next(seq)
            if c == "200":
                Path(cmd[cmd.index("-o") + 1]).write_bytes(b"data")
            return R(c)
        L.subprocess.run = flaky
        assert L.download("http://x/y", d / "ok.bin", tries=3) is True
    finally:
        L.subprocess.run, L.time.sleep = real_run, real_sleep


def test_page_errors():
    real = L.get_text
    try:
        # Mail.ru page without the fields (deleted / private / password): a clear error, not a TypeError
        base = '"weblink_get":{"count":"1","url":"https://c/x"}'
        for page in ("<html>no data here</html>", base + '"kind":"folder","type":"folder","public":{"type":"folder","name":"n"} no list here'):
            L.get_text = lambda url, tries=6, page=page: page
            try:
                L.mailru_list("abc/def")
                raise AssertionError("must raise")
            except L.LinkClosed as e:
                assert "закрыта" in str(e)
        L.get_text = real
        import urllib.error

        def http(code):
            def f(req, timeout=0):
                raise urllib.error.HTTPError("http://x", code, "err", {}, None)
            return f
        real_open, real_sleep = L.urllib.request.urlopen, L.time.sleep
        sl = []
        L.time.sleep = lambda s: sl.append(s)
        try:
            L.urllib.request.urlopen = http(404)
            try:
                L.get_text("http://x")
                raise AssertionError("must raise")
            except L.LinkClosed:
                assert not sl
            L.urllib.request.urlopen = http(503)
            try:
                L.get_text("http://x", tries=2)
                raise AssertionError("must raise")
            except RuntimeError as e:
                assert not isinstance(e, L.LinkClosed) and len(sl) == 2
        finally:
            L.urllib.request.urlopen, L.time.sleep = real_open, real_sleep
        try:
            L.resolve("https://cloud.mail.ru/weird")
            raise AssertionError("must raise")
        except L.LinkClosed:
            pass
    finally:
        L.get_text = real


# ---------------------------------------------------------------- 5. multi-volume archives
def names(groups):
    return [([Path(r).name for r, _, _ in m], e) for m, e in groups]


def test_volumes():
    it = lambda *n: [(Path("c") / x, "url", x) for x in n]
    g = names(L.group_volumes(it("Lesson.part1.rar", "Lesson.part2.rar", "Lesson.part3.rar", "readme.txt", "Other.mp4")))
    assert g == [(["Lesson.part1.rar", "Lesson.part2.rar", "Lesson.part3.rar"], 0), (["readme.txt"], None), (["Other.mp4"], None)], g
    # zero-padded, shuffled order, different case: the first volume is still the entry
    g = names(L.group_volumes(it("A.PART03.RAR", "A.part01.rar", "A.part02.rar")))
    assert g == [(["A.part01.rar", "A.PART03.RAR"][:1] + ["A.part02.rar", "A.PART03.RAR"], 0)], g
    g = names(L.group_volumes(it("V.7z.002", "V.7z.001", "V.7z.003")))
    assert g == [(["V.7z.001", "V.7z.002", "V.7z.003"], 0)], g
    g = names(L.group_volumes(it("V.zip.001", "V.zip.002", "V.7z.001")))
    assert g == [(["V.zip.001", "V.zip.002"], 0), (["V.7z.001"], 0)], g  # a .zip.00N set and a .7z.00N set with the same base stay separate
    # split zip: z01, z02 + the final .zip, which is the file to open; old rar: .rar + r00, r01
    g = names(L.group_volumes(it("S.z01", "S.z02", "S.zip", "Plain.zip", "R.rar", "R.r00", "R.r01")))
    assert g == [(["S.z01", "S.z02", "S.zip"], 2), (["Plain.zip"], None), (["R.rar", "R.r00", "R.r01"], 0)], g
    # same names in different folders are different archives; a lone .zip / .rar / .7z is a normal item
    its = [(Path("a/X.part1.rar"), "url", 1), (Path("b/X.part1.rar"), "url", 2), (Path("b/X.part2.rar"), "url", 3), (Path("one.7z"), "url", 4), (Path("one.rar"), "url", 5)]
    g = L.group_volumes(its)
    assert [len(m) for m, _ in g] == [1, 2, 1, 1] and g[0][1] == 0 and g[2][1] is None, [(len(m), e) for m, e in g]
    # not a url source -> never grouped
    assert L.group_volumes([(Path("video"), "ytdlp", "u")]) == [([(Path("video"), "ytdlp", "u")], None)]
    # local names keep the suffix 7-Zip chains on and are identical for every volume of a set
    a, b, c = (L.vol_local_name(Path(n)) for n in ("Урок 1.part1.rar", "Урок 1.part2.rar", "урок 1.PART3.rar"))
    assert a.endswith(".part1.rar") and b.endswith(".part2.rar") and a[:-len(".part1.rar")] == b[:-len(".part2.rar")] == c[:-len(".PART3.rar")], (a, b, c)
    assert L.vol_local_name(Path("S.z01"))[:-4] == L.vol_local_name(Path("S.zip"))[:-4] and L.vol_local_name(Path("R.rar"))[:-4] == L.vol_local_name(Path("R.r00"))[:-4]
    assert re.fullmatch(r"v[0-9a-f]{10}\.7z\.001", L.vol_local_name(Path("a b/Курс.7z.001")))

    # fetch_volumes: everything lands in ONE folder, the entry is the first volume
    d = Path(tempfile.mkdtemp(prefix="rb-vol-"))
    got = []
    real_dl, real_pause = L.download, L.pause
    L.download = lambda url, path, tries=6: (got.append(url), path.write_bytes(b"v"), True)[2]
    L.pause = lambda *a: None
    try:
        grp = [(Path("c/K.part2.rar"), "url", "u2"), (Path("c/K.part1.rar"), "url", "u1")]
        entry, all_ = L.fetch_volumes(grp, 1, d / "t")
        assert got == ["u2", "u1"] and entry.name.endswith(".part1.rar") and len(all_) == 2 and {p.parent for p in all_} == {d / "t"}
        L.download = lambda url, path, tries=6: False
        try:
            L.fetch_volumes(grp, 1, d / "t2")
            raise AssertionError("must raise")
        except RuntimeError:
            pass
    finally:
        L.download, L.pause = real_dl, real_pause


def test_volumes_real_7z():
    """real 7-Zip (if installed): a 3-volume .7z is fetched as a group, unpacked from the first volume, volumes are deleted."""
    sz = shutil.which("7zz") or shutil.which("7z")
    if not sz:
        print("skip: no 7z")
        return
    d = fresh("rb-7z-")
    src = d / "src"
    src.mkdir()
    (src / "lesson.txt").write_bytes(os.urandom(30000))
    srv = d / "srv"
    srv.mkdir()
    subprocess.run([sz, "a", "-v12k", "-mx0", str(srv / "Course.7z"), str(src / "lesson.txt")], check=True, capture_output=True)
    vols = sorted(p.name for p in srv.iterdir())
    assert len(vols) >= 3 and vols[0] == "Course.7z.001", vols
    items = [(Path(n), "url", str(srv / n)) for n in reversed(vols)]
    groups = L.group_volumes(items)
    assert len(groups) == 1 and groups[0][1] == 0
    real_dl, real_pause = L.download, L.pause
    L.download = lambda url, path, tries=6: (shutil.copy(url, path), True)[1]
    L.pause = lambda *a: None
    try:
        tmp = d / "work"
        grp, entry = groups[0]
        first, allv = L.fetch_volumes(grp, entry, tmp)
        course = L.Course("T")
        course.handle(first, Path(grp[entry][0]), tmp, volumes=[v for v in allv if v != first])
        assert not any(v.exists() for v in allv), "volumes must be deleted after unpacking"
        assert any("archive without lessons, 1 files" in x and "lesson.txt" in x for x in course.other), course.other  # unpacked from the first volume
    finally:
        L.download, L.pause = real_dl, real_pause


# ---------------------------------------------------------------- 6. Vimeo ids in the numbered label
def test_vimeo_label():
    d = fresh("rb-vm-")
    os.environ["LESSON_URL"] = "https://example.invalid/x"
    import fetch as F
    importlib.reload(F)
    keep = (L.is_media, L.has_audio)
    L.is_media = lambda p: True
    L.has_audio = lambda p: True
    F.split_audio = lambda p, lid: (60.0, [{"f": f"{lid}/000.ogg", "s": 0.0, "d": 60.0}], -20.0)
    c = F.PCourse("c")
    for label in ("07~123456789~Vimeo title.ogg", "03~dQw4w9WgXcQ~Tube title.ogg", "12~Plain title.ogg"):
        p = d / "x.ogg"
        p.write_bytes(b"x")
        c.lesson(p, label)
    L.is_media, L.has_audio = keep
    lids = [l["lid"] for l in F.meta["lessons"]]
    assert lids == ["07-Vimeo_title", "03-Tube_title", "12-Plain_title"], lids


# ---------------------------------------------------------------- 1. workflow: no big copies on disk, df, no names in the public log
def test_workflow():
    raw = (HERE / ".github" / "workflows" / "lesson.yml").read_text(encoding="utf-8")
    runs = re.findall(r"run: \|\r?\n((?:\s{10,}.*\r?\n)+)", raw) + re.findall(r"run: (.+)", raw)
    text = "\n".join(runs)
    for bad in ("result.tgz", "base.tgz", "audio.tgz", "part.tgz", "p.tgz"):
        assert bad not in text, f"{bad}: an extra copy of the data on disk"
    assert text.count("df -h . | tail -1") >= 5
    # every tar in a pipe: errors go to /dev/null (file names), pipefail so a broken tar still fails the step
    for m in re.finditer(r"^\s*(.*\btar \S+ -.*)$", text, re.M):
        line = m.group(1)
        if not line.startswith("#"):
            assert "2>/dev/null" in line, line
    assert text.count("set -o pipefail") >= 5
    for m in re.finditer(r"\| openssl enc -aes-256-cbc", text):
        pass
    assert "| openssl enc -aes-256-cbc -pbkdf2 -salt -pass env:LESSON_PASS -out result.enc" in text
    assert "| tar xzf" in text and "rm -f enc/base.enc" in text and 'rm -f "$f"' in text
    # the unpacking in the merge job must tolerate "no parts at all" (all lessons silent: the shard job is skipped)
    assert '[ -e "$f" ] || continue' in text
    try:
        import yaml
        doc = yaml.safe_load(raw)
        assert set(doc["jobs"]) == {"fetch", "shard", "merge"}
    except ImportError:
        pass
    bash = shutil.which("bash")
    if bash:
        for i, blk in enumerate(re.findall(r"run: \|\r?\n((?:\s{10,}.*\r?\n)+)", raw)):
            blk = re.sub(r"\$\{\{[^}]*\}\}", "X", blk.replace("\r\n", "\n"))
            r = subprocess.run([bash, "-n"], input=blk, text=True, capture_output=True)
            assert r.returncode == 0, (i, r.stderr)


if __name__ == "__main__":
    here = os.getcwd()
    for t in (test_frames_size, test_download_rules, test_page_errors, test_volumes, test_volumes_real_7z, test_vimeo_label, test_workflow, test_silent_and_broken):
        os.chdir(here)
        t()
        print("ok", t.__name__)
    print("OK: robustness tests passed")
