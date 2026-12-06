#!/usr/bin/env python3
"""Link(s) -> transcript.txt (+ screen frames). Runs on a GitHub runner; nothing is kept except ./out."""
import json, os, re, shutil, subprocess, sys, urllib.parse, urllib.request
from pathlib import Path

OUT, WORK = Path("out"), Path("work")
MEDIA = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4a", ".mp3", ".wav", ".flac", ".ogg", ".m4v"}
VIDEO = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
MODELS = {"turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "large": "Systran/faster-whisper-large-v3",
          "medium": "Systran/faster-whisper-medium", "small": "Systran/faster-whisper-small"}
FRAMES = os.environ.get("LESSON_FRAMES", "true").lower() == "true"


def run(cmd, **kw):
    print("$", " ".join(str(c) for c in cmd)[:200], flush=True)
    return subprocess.run(cmd, **kw)


def safe(s):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_")[:90] or "lesson"


def mmss(t):
    t = int(t)
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fetch_yandex(url, dest):
    api = "https://cloud-api.yandex.net/v1/disk/public/resources?limit=500&public_key=" + urllib.parse.quote(url, safe="")
    d = json.load(urllib.request.urlopen(api))
    items = [d] if d.get("type") == "file" else d.get("_embedded", {}).get("items", [])
    got = []
    for it in items:
        if it.get("type") == "file" and Path(it["name"]).suffix.lower() in MEDIA:
            p = dest / safe(it["name"])
            run(["curl", "-L", "-sS", "--fail", "-o", str(p), it["file"]], check=True)
            got.append(p)
    return got


ARCH = {".zip", ".rar", ".7z"}


def fetch_mailru(url, dest):
    """Public cloud.mail.ru link (file or folder) -> downloaded files in dest."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    page = urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "replace")
    base = re.search(r'"weblink_get":\{"count":"\d+","url":"([^"]+)"', page)[1]
    i = page.find('"list":[{"name"', page.find('"kind":"folder","type":"folder","public"'))
    items = [(m[1], m[2]) for m in re.finditer(r'\{"name":"([^"]+)","weblink":"([^"]+)","size":\d+', page[i:i + 20000])] if i >= 0 else []
    if not items:  # single public file
        m = re.search(r'"weblink":"([^"]+)"', page)
        if m: items = [(m[1].rsplit("/", 1)[-1], m[1])]
    got = []
    for name, wl in items:
        p = dest / safe(json.loads('"' + name + '"'))
        run(["curl", "-L", "-sS", "--fail", "-A", "Mozilla/5.0", "-o", str(p), base + "/" + urllib.parse.quote(json.loads('"' + wl + '"'))], check=True)
        got.append(p)
    return got


def doc_text(p):
    """Words from a small text/docx/pdf-less file, used as password candidates."""
    try:
        if p.suffix.lower() == ".docx":
            import zipfile
            x = zipfile.ZipFile(p).read("word/document.xml").decode("utf-8", "ignore")
            return re.sub(r"<[^>]+>", " ", x)
        if p.suffix.lower() in {".txt", ".md", ".csv"}:
            return p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        pass
    return ""


def expand_archives(files, dest):
    """Unpack archives; passwords are tried from words found in docs next to them (owner's own files)."""
    cands = []
    for f in files:
        for w in re.split(r"[\s:;,\"'«»()]+", doc_text(f)):
            if len(w) >= 3 and w.lower() not in {"password", "пароль", "пароля", "архив", "архиву", "для"} and w not in cands:
                cands.append(w)
    cands = cands[:60]
    sz = shutil.which("7zz") or shutil.which("7z")
    out = list(files)
    for f in files:
        if f.suffix.lower() not in ARCH or not sz:
            continue
        ex = dest / ("x_" + f.stem)
        ok = run([sz, "x", "-y", "-p", f"-o{ex}", str(f)], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0
        for pw in ([] if ok else cands):
            ex.mkdir(exist_ok=True)
            if run([sz, "x", "-y", f"-p{pw}", f"-o{ex}", str(f)], capture_output=True).returncode == 0:
                ok = True; print("archive opened with a password from a neighbouring document:", f.name); break
        print("archive", f.name, "->", "unpacked" if ok else "NOT unpacked")
        if ok:
            out += [p for p in ex.rglob("*") if p.is_file()]
    return out


def fetch(url, dest):
    """-> list of local media files (or [] with subs handled elsewhere)."""
    dest.mkdir(parents=True, exist_ok=True)
    if "cloud.mail.ru" in url:
        got = fetch_mailru(url, dest)
        return [p for p in expand_archives(got, dest) if p.suffix.lower() in MEDIA]
    if re.search(r"(disk\.yandex\.\w+|yadi\.sk)", url):
        return fetch_yandex(url, dest)
    if "drive.google.com" in url or "docs.google.com" in url:
        if "/folders/" in url:
            run(["gdown", "--folder", url, "-O", str(dest)])
        else:
            run(["gdown", "--fuzzy", url, "-O", str(dest) + "/"])
        return sorted(p for p in dest.rglob("*") if p.suffix.lower() in MEDIA)
    # yt-dlp (YouTube, Vimeo, Kinescope, ... and many direct links)
    outtpl = str(dest / "%(playlist_index|)s%(playlist_index& - |)s%(title).80s.%(ext)s")
    fmt = "bv*[height<=720]+ba/b[height<=720]/b" if FRAMES else "ba/b"
    r = run(["yt-dlp", "--yes-playlist", "-f", fmt, "--restrict-filenames", "-o", outtpl, url])
    files = sorted(p for p in dest.rglob("*") if p.suffix.lower() in MEDIA)
    if not files:  # last resort: plain file download
        name = safe(Path(urllib.parse.urlparse(url).path).name or "file") 
        p = dest / (name if Path(name).suffix else name + ".mp4")
        if run(["curl", "-L", "-sS", "--fail", "-o", str(p), url]).returncode == 0 and p.stat().st_size > 10000:
            files = [p]
    return files


def subs_first(url, dest):
    """Ready subtitles (yt-dlp) -> list of (name, text) or []."""
    run(["yt-dlp", "--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", "ru.*,ru,tg,en.*,en",
         "--sub-format", "vtt", "--restrict-filenames", "-o", str(dest / "%(title).80s"), url])
    res = []
    for v in sorted(dest.glob("*.vtt")):
        lines, last = [], ""
        t = 0
        for ln in v.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"(\d+):(\d+):(\d+)\.\d+ -->", ln)
            if m:
                t = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]); continue
            ln = re.sub(r"<[^>]+>", "", ln).strip()
            if ln and not ln.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")) and ln != last:
                lines.append((t, ln)); last = ln
        if lines:
            res.append((v.stem, lines))
    return res


def audio_np(path):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         check=True, stdout=subprocess.PIPE).stdout
    return np.frombuffer(raw, dtype=np.float32)


LANGS = ["ru", "tg", "en", "uz", "fa", "tr", "ar"]


def pick_lang(model, audio):
    forced = os.environ.get("LESSON_LANG", "auto").strip().lower()
    if forced and forced != "auto":
        return forced
    try:
        _, _, probs = model.detect_language(audio, language_detection_segments=5)
        best = max((p for p in probs if p[0] in LANGS), key=lambda p: p[1])
        print("language guess:", best, flush=True)
        return best[0]
    except Exception as e:
        print("language detect failed, using ru:", repr(e), flush=True)
        return "ru"


def write_transcript(d, name, segs):
    """segs: list of (start_sec, text). Timestamp every ~minute."""
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "transcript.txt", "w", encoding="utf-8") as f:
        f.write(f"# {name}\n\n")
        mark = -60
        for t, text in segs:
            if t - mark >= 60:
                f.write(f"\n[{mmss(t)}]\n"); mark = t
            f.write(text + " ")
        f.write("\n")


def frames(video, d):
    fd = d / "frames"; fd.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["ffmpeg", "-nostdin", "-i", str(video), "-vf",
                        "select='gt(scene,0.3)+isnan(prev_selected_t)',scale=1280:-2,showinfo", "-vsync", "vfr", "-q:v", "4",
                        str(fd / "f%05d.jpg")], capture_output=True, text=True)
    times = [float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stderr)]
    files = sorted(fd.glob("f*.jpg"))
    for i, f in enumerate(files):
        t = times[i] if i < len(times) else 0
        f.rename(fd / f"{int(t // 60):03d}m{int(t % 60):02d}s_{i:04d}.jpg")
    files = sorted(fd.glob("*.jpg"))
    if len(files) > 250:  # keep evenly spaced subset
        keep = set(files[:: len(files) // 250 + 1])
        for f in files:
            if f not in keep: f.unlink()
    print("frames:", len(list(fd.glob('*.jpg'))))


def main():
    urls = [u.strip() for u in os.environ["LESSON_URLS"].splitlines() if u.strip()]
    model_id = MODELS.get(os.environ.get("LESSON_MODEL", "turbo"), os.environ.get("LESSON_MODEL"))
    OUT.mkdir(exist_ok=True)
    model = None
    for ui, url in enumerate(urls, 1):
        w = WORK / f"u{ui}"
        try:
            files = fetch(url, w / "media")
            # 1) subtitles ready? (only for yt-dlp-supported sites, no heavy work)
            sub_dir = w / "subs"; sub_dir.mkdir(parents=True, exist_ok=True)
            subs = [] if re.search(r"(yandex|yadi\.sk|drive\.google|mail\.ru)", url) else subs_first(url, sub_dir)
            if not files:
                print("NO MEDIA for", url, file=sys.stderr); continue
            for fi, f in enumerate(files, 1):
              try:
                name = safe(f.stem)
                d = OUT / f"{ui:02d}-{fi:02d}-{name}"
                if subs and len(files) == 1:
                    write_transcript(d, name, subs[0][1]); print("used ready subtitles:", name)
                else:
                    if model is None:
                        from faster_whisper import WhisperModel
                        model = WhisperModel(model_id, device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
                    au = audio_np(f)
                    sg, info = model.transcribe(au, language=pick_lang(model, au), vad_filter=True, beam_size=1, condition_on_previous_text=False)
                    segs = []
                    for s in sg:
                        segs.append((s.start, s.text.strip()))
                        if len(segs) % 100 == 0: print(f"  {name}: {mmss(s.end)} / {mmss(info.duration)}", flush=True)
                    write_transcript(d, name, segs)
                    (d / "info.txt").write_text(f"lang={info.language} duration={mmss(info.duration)} model={model_id}\n")
                if FRAMES and f.suffix.lower() in VIDEO:
                    frames(f, d)
                f.unlink(missing_ok=True)  # no traces
              except Exception as e:
                print("FAILED file", f.name, repr(e), file=sys.stderr)
        except Exception as e:
            print("FAILED", url, repr(e), file=sys.stderr)
        finally:
            shutil.rmtree(w, ignore_errors=True)


if __name__ == "__main__":
    main()
