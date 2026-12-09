#!/usr/bin/env python3
"""One link -> clean lesson texts (+ screen frames). Runs on a GitHub runner, keeps nothing but ./out.

Env: LESSON_URL, LESSON_IDX, LESSON_MODEL (turbo|small|medium|large), LESSON_LANG (auto|ru|en|tg...), LESSON_FRAMES (true|false)
Output: out/<course>/<NN-lesson>/{transcript.txt, frames/}, out/<course>/_course.md, out/<course>/_extras/ (docs, links, other files)
Each file is processed one by one (download -> text -> frames -> delete) so the 14 GB runner disk is never a problem.
"""
import hashlib, tempfile, json, os, random, re, shutil, subprocess, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request
from pathlib import Path

OUT, WORK = Path("out"), Path("work")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
MEDIA = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".m4a", ".mp3", ".wav", ".flac", ".ogg", ".opus", ".aac"}
VIDEO = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
ARCH = {".zip", ".rar", ".7z"}
DOCS = {".docx", ".txt", ".md", ".pdf", ".csv", ".pptx", ".xlsx", ".png", ".jpg", ".jpeg"}
MODELS = {"turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "large": "Systran/faster-whisper-large-v3",
          "medium": "Systran/faster-whisper-medium", "small": "Systran/faster-whisper-small"}
LANGS = ["ru", "en", "tg", "uz", "fa", "tr", "ar", "ur", "ps"]
FRAMES = os.environ.get("LESSON_FRAMES", "true").lower() == "true"
MAX_FRAMES = 400
FRAME_W = 1280   # frames are only read by people/Claude: 1280 px wide and JPEG q3 (was 1920 / q2) cut the result size by roughly a half
FRAME_Q = 3
SKIP_WORDS = {"password", "пароль", "пароля", "архив", "архиву", "для", "архива", "парол", "pass"}


def log(*a):
    print(*a, flush=True)


def run(cmd, **kw):
    log("$", re.sub(r" -p\S+", " -p***", " ".join(str(c) for c in cmd))[:180])
    return subprocess.run(cmd, **kw)


def safe(s):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(s)).strip("_.")[:80] or "x"


def natkey(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(s))]


def mmss(t):
    t = int(t)
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def pause(a=2.0, b=6.0):
    time.sleep(random.uniform(a, b))


# ---------------------------------------------------------------- resume: what the window says is already done
def hkey(s):
    """Short stable fingerprint of an item/lesson key (the window computes the same). Names never travel in the clear."""
    return hashlib.sha256(unicodedata.normalize("NFC", str(s)).encode("utf-8")).hexdigest()[:10]


def load_skip(path=None):
    """-> {"items": {hash: lessons_count}, "lessons": {hash}} from the decrypted file (LESSON_SKIP_FILE); empty if none."""
    path = path or os.environ.get("LESSON_SKIP_FILE", "")
    out = {"items": {}, "lessons": set()}
    if path and Path(path).is_file():
        try:
            d = json.loads(Path(path).read_text(encoding="utf-8"))
            out["items"] = {str(k): int(v) for k, v in d.get("items", {}).items()}
            out["lessons"] = set(map(str, d.get("lessons", [])))
        except Exception as e:
            log("skip list unreadable, processing everything:", repr(e))
    return out


# ---------------------------------------------------------------- polite downloading (anti-block)
class LinkClosed(RuntimeError):
    """The link is dead for good (404/403/410/401 or a page without the expected data): retrying only wastes the runner time."""


LINK_CLOSED = "ссылка закрыта, удалена или с паролем"
CLOSED_CODES = {"401", "403", "404", "410"}


def get_text(url, tries=6):
    for n in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            return urllib.request.urlopen(req, timeout=60).read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if str(e.code) in CLOSED_CODES:
                raise LinkClosed(LINK_CLOSED) from None
            wait = min(300, 20 * 2 ** n) + random.uniform(0, 10)
            log(f"page request failed (http {e.code}); retry in {wait:.0f}s")
            time.sleep(wait)
        except Exception as e:
            wait = min(300, 20 * 2 ** n) + random.uniform(0, 10)
            log(f"page request failed ({e!r}); retry in {wait:.0f}s")
            time.sleep(wait)
    raise RuntimeError("cannot fetch page " + url)


CURL_GUARD = ["--connect-timeout", "30", "--speed-limit", "10000", "--speed-time", "120"]  # a stalled transfer (< 10 KB/s for 2 min) is cut and retried


def download(url, path, tries=6):
    """True if saved. 404/403/410/401 -> LinkClosed at once (no retries); timeouts, 429, 5xx and network errors are retried with a growing pause."""
    path.parent.mkdir(parents=True, exist_ok=True)
    for n in range(tries):
        r = subprocess.run(["curl", "-L", "-sS", *CURL_GUARD, "-A", UA, "-o", str(path), "-w", "%{http_code}", url],
                           capture_output=True, text=True)
        code = r.stdout.strip()
        if code == "200" and path.exists() and path.stat().st_size > 0:
            return True
        path.unlink(missing_ok=True)
        if code in CLOSED_CODES:
            raise LinkClosed(LINK_CLOSED)
        wait = min(300, 30 * 2 ** n) + random.uniform(0, 15)
        log(f"download http={code or r.stderr.strip()[:80]}; retry in {wait:.0f}s")
        time.sleep(wait)
    return False


# ---------------------------------------------------------------- sources: each returns (course_name, [(relpath, kind, ref)])
def mailru_list(weblink, rel=Path(), depth=0):
    url = "https://cloud.mail.ru/public/" + urllib.parse.quote(weblink, safe="/")
    page = get_text(url)
    m = re.search(r'"weblink_get":\{"count":"\d+","url":"([^"]+)"', page)
    if not m:  # deleted / private / password page: no download base in the markup
        raise LinkClosed(LINK_CLOSED)
    base = m[1]
    k = page.find('"kind":"folder","type":"folder","public"')
    name, items = None, []
    if k >= 0:
        m = re.search(r'"public":\{"type":"folder","name":"((?:[^"\\]|\\.)*)"', page[k:k + 600])
        name = json.loads('"' + m[1] + '"') if m else None
        i = page.find('"list":[', k)
        if i < 0:
            raise LinkClosed(LINK_CLOSED)
        try:
            lst, _ = json.JSONDecoder().raw_decode(page[i + 7:])
        except ValueError:
            raise LinkClosed(LINK_CLOSED) from None
        for it in lst:
            if it.get("kind") == "folder" and depth < 6:
                pause(1, 3)
                items += mailru_list(it["weblink"], rel / safe(it["name"]), depth + 1)[1]
            elif it.get("kind") != "folder":
                items.append((rel / it["name"].replace("/", "_"), "url", base + "/" + urllib.parse.quote(it["weblink"])))
    else:  # one public file
        items = [(Path(weblink.rsplit("/", 1)[-1]), "url", base + "/" + urllib.parse.quote(weblink))]
    return name, items


def yandex_list(key, path=None, rel=Path(), depth=0):
    api = "https://cloud-api.yandex.net/v1/disk/public/resources?limit=1000&public_key=" + urllib.parse.quote(key, safe="")
    if path:
        api += "&path=" + urllib.parse.quote(path, safe="")
    d = json.loads(get_text(api))
    if d.get("type") == "file":
        return d.get("name"), [(Path(d["name"]), "url", d["file"])]
    items = []
    for it in d.get("_embedded", {}).get("items", []):
        if it["type"] == "dir" and depth < 6:
            items += yandex_list(key, it["path"], rel / safe(it["name"]), depth + 1)[1]
        elif it["type"] == "file":
            items.append((rel / it["name"].replace("/", "_"), "url", it["file"]))
    return d.get("name"), items


def resolve(url):
    if "cloud.mail.ru" in url:
        if "/public/" not in url:
            raise LinkClosed(LINK_CLOSED)
        w = urllib.parse.unquote(url.split("/public/", 1)[1].split("?")[0].rstrip("/"))
        return mailru_list(w)
    if re.search(r"(disk\.yandex\.\w+|yadi\.sk)", url):
        return yandex_list(url)
    if url.startswith("lessonaudio:"):  # audio the owner's PC downloaded itself (YouTube is blocked on GitHub): encrypted bundle in a release asset
        return "yt", [(Path("bundle"), "encbundle", url[len("lessonaudio:"):])]
    if "drive.google.com" in url or "docs.google.com" in url:
        return None, [(Path("gdrive"), "gdown", url)]
    return None, [(Path("video"), "ytdlp", url)]


# ---------------------------------------------------------------- helpers: media check, archives, passwords
def is_media(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    return r.returncode == 0 and r.stdout.strip() not in ("", "N/A")


def has_audio(p):
    """True / False = the file has / has no audio track; None = ffprobe could not read it at all (broken file)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return None
    return "audio" in r.stdout


def media_duration(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


# multi-volume archives: name.part1.rar / name.part01.rar, name.7z.001, name.zip.001, name.z01 (+ name.zip), name.r00 (+ name.rar)
VOL_PATTERNS = [
    ("part", re.compile(r"^(?P<b>.+?)(?P<t>\.part0*(?P<i>\d+)\.rar)$", re.I)),
    ("num", re.compile(r"^(?P<b>.+?)(?P<t>\.(?:7z|zip|rar)\.(?P<i>\d{3}))$", re.I)),
    ("z", re.compile(r"^(?P<b>.+?)(?P<t>\.z(?P<i>\d{2}))$", re.I)),
    ("r", re.compile(r"^(?P<b>.+?)(?P<t>\.r(?P<i>\d{2}))$", re.I)),
]
VOL_MAIN = {"z": re.compile(r"^(?P<b>.+?)(?P<t>\.zip)$", re.I), "r": re.compile(r"^(?P<b>.+?)(?P<t>\.rar)$", re.I)}  # the last / first file of such sets


def vol_part(name):
    """-> (kind, base, tail, index) for a numbered volume file name, else None."""
    for kind, rx in VOL_PATTERNS:
        m = rx.match(name)
        if m:
            return kind, m["b"], m["t"], int(m["i"])
    return None


def group_volumes(items):
    """items [(rel, kind, ref)] -> [(members, entry)]: every multi-volume archive becomes ONE group (members in the order of the list,
    entry = index of the file 7-Zip must be pointed at: part1 / .001 / the .zip next to .z01 / the .rar next to .r00); a normal item is ([item], None).
    The group sits where its first member was."""
    info, sets = {}, {}
    for pos, (rel, kind, _) in enumerate(items):
        rel = Path(rel)
        if kind != "url":
            continue
        v = vol_part(rel.name)
        if v:
            k, b, t, i = v
            gk = (str(rel.parent).lower(), k, (b + t[:-4] if k == "num" else b).lower())  # "num": .zip.001 and .7z.001 of one base are two sets
            info[pos] = (gk, i, t, b)
            sets.setdefault(gk, set()).add(pos)
    for pos, (rel, kind, _) in enumerate(items):  # the lone .zip / .rar that belongs to a .z01 / .r00 set
        rel = Path(rel)
        if kind != "url" or pos in info:
            continue
        for k, rx in VOL_MAIN.items():
            m = rx.match(rel.name)
            gk = (str(rel.parent).lower(), k, m["b"].lower()) if m else None
            if gk in sets:
                info[pos] = (gk, 10 ** 6 if k == "z" else -1, m["t"], m["b"])
                sets[gk].add(pos)
                break
    out, done = [], set()
    for pos, it in enumerate(items):
        if pos in done:
            continue
        if pos not in info:
            out.append(([it], None))
            continue
        gk = info[pos][0]
        members = sorted(sets[gk], key=lambda q: (info[q][1], q)) if gk[1] in ("part", "num") else sorted(sets[gk])
        done |= set(members)
        order = sorted(members, key=lambda q: (info[q][1], q))
        out.append(([items[q] for q in order], 0 if gk[1] in ("part", "num", "r") else len(order) - 1))
    return out


def vol_local_name(rel):
    """short ASCII local name that keeps the volume suffix 7-Zip looks for: v<hash of base>.part1.rar, v<hash>.7z.001 ..."""
    name = Path(rel).name
    v = vol_part(name)
    if v:
        return "v" + hkey(v[1].lower()) + v[2]
    for rx in VOL_MAIN.values():
        m = rx.match(name)
        if m:
            return "v" + hkey(m["b"].lower()) + m["t"]
    return safe(name)


def pdf_text(p):
    """PDF -> text: pdftotext, then pypdf, then OCR of the pages (password may be a picture)."""
    try:
        r = subprocess.run(["pdftotext", "-layout", str(p), "-"], capture_output=True, text=True, timeout=120)
        if r.returncode == 0 and len(r.stdout.strip()) > 3:
            return r.stdout
    except Exception:
        pass
    try:
        import pypdf
        t = chr(10).join((pg.extract_text() or "") for pg in pypdf.PdfReader(str(p)).pages[:10])
        if len(t.strip()) > 3:
            return t
    except Exception:
        pass
    try:
        td = Path(tempfile.mkdtemp(prefix="pdfocr-"))
        subprocess.run(["pdftoppm", "-r", "150", "-l", "3", "-png", str(p), str(td / "pg")], capture_output=True, timeout=120)
        t = ""
        for img in sorted(td.glob("pg*.png")):
            t += subprocess.run(["tesseract", str(img), "-", "-l", "rus+eng"], capture_output=True, text=True, timeout=120).stdout + chr(10)
        shutil.rmtree(td, ignore_errors=True)
        return t
    except Exception:
        return ""


def doc_words(p):
    try:
        t = ""
        if p.suffix.lower() == ".docx":
            import zipfile
            t = re.sub(r"<[^>]+>", " ", zipfile.ZipFile(p).read("word/document.xml").decode("utf-8", "ignore"))
        elif p.suffix.lower() in {".txt", ".md", ".csv"}:
            t = p.read_text(encoding="utf-8", errors="ignore")
        elif p.suffix.lower() == ".pdf":
            t = pdf_text(p)
        words = [w for w in re.split(r"[\s:;,\"'«»()=]+", t) if len(w) >= 3 and w.lower() not in SKIP_WORDS]
        # words right after "пароль/password" first (most likely the real password), no duplicates
        hint = []
        for m in re.finditer(r"(?:парол[ьяю]?|password|pass)\s*[:\-–—=]?\s*(\S+)", t, re.I):
            w0 = m.group(1).strip(".,;:!?)\"'«»")
            if len(w0) >= 3 and w0.lower() not in SKIP_WORDS:
                hint.append(w0)
        out, seen = [], set()
        for w in hint + words:
            if w and w not in seen:
                seen.add(w)
                out.append(w)
        return out
    except Exception:
        return []


def unpack(arc, dest, passwords):
    sz = shutil.which("7zz") or shutil.which("7z")
    if not sz:
        return False
    ex = dest / ("x_" + safe(arc.stem))
    if run([sz, "x", "-y", "-p", f"-o{ex}", str(arc)], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0:
        return ex
    for pw in passwords[:120]:
        shutil.rmtree(ex, ignore_errors=True)
        if run([sz, "x", "-y", f"-p{pw}", f"-o{ex}", str(arc)], capture_output=True).returncode == 0:
            log("archive opened with a password found in a neighbouring document:", arc.name)
            return ex
    shutil.rmtree(ex, ignore_errors=True)
    return False


# ---------------------------------------------------------------- text cleaning (no filler, links go to a separate file)
BAD = re.compile(r"(продолжение следует|субтитры\s+(сделал|делал|создавал|подготовил|предоставил)|редактор субтитров|корректор|"
                 r"спасибо за просмотр|подписывайтесь|ставьте лайк|thanks for watching|thank you for watching|subtitles? by|"
                 r"amara\.org|transcribed by|dimatorzok|подписывайтесь на канал|до новых встреч)", re.I)
URL = re.compile(r"(https?://\S+|www\.\S+)", re.I)


def clean(segs, links, tag):
    out, last = [], None
    for t, x in segs:
        for u in URL.findall(x):
            links.append(f"{tag}\t[{mmss(t)}]\t{u}")
        x = URL.sub("", x).strip()
        if not x or (len(x) < 90 and BAD.search(x)):
            continue
        key = re.sub(r"\W+", "", x.lower())
        if key == last:
            continue
        last = key
        out.append((t, x))
    return out


def write_transcript(d, name, lang, dur, segs):
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "transcript.txt", "w", encoding="utf-8") as f:
        f.write(f"# {name} ({lang}, {mmss(dur)})\n")
        if not segs:
            f.write("\n(no speech detected - see frames)\n")
        mark = -60
        for t, text in segs:
            if t - mark >= 60:
                f.write(f"\n[{mmss(t)}]\n")
                mark = t
            f.write(text + " ")
        f.write("\n")


# ---------------------------------------------------------------- transcription
_model = {"m": None}


def add_cuda_dll_dirs():
    """Windows: cuBLAS/cuDNN come as pip wheels (nvidia-cublas-cu12, nvidia-cudnn-cu12) -> put their bin folders on the DLL path."""
    try:
        import nvidia
    except ImportError:
        return
    for base in list(nvidia.__path__):
        for sub in os.listdir(base):
            b = os.path.join(base, sub, "bin")
            if os.path.isdir(b):
                if hasattr(os, "add_dll_directory"):
                    os.add_dll_directory(b)
                os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")


def model_ref():
    """Hugging Face id, or a local folder LESSON_MODELS_DIR/<name> if the owner's PC has the model already (no download)."""
    name = os.environ.get("LESSON_MODEL", "turbo")
    local = os.environ.get("LESSON_MODELS_DIR", "")
    if local and (Path(local) / name / "model.bin").is_file():
        return str(Path(local) / name)
    return MODELS.get(name, name)


def get_model():
    """LESSON_DEVICE=cuda -> the owner's graphics card (int8_float16: measured best on GTX 1660 Ti; plain float16 is 3x slower there); default = CPU int8 (GitHub)."""
    if _model["m"] is None:
        from faster_whisper import WhisperModel
        mid = model_ref()
        log("loading model", mid)
        if os.environ.get("LESSON_DEVICE", "cpu") == "cuda":
            add_cuda_dll_dirs()
            _model["m"] = WhisperModel(mid, device="cuda", compute_type="int8_float16")
        else:
            _model["m"] = WhisperModel(mid, device="cpu", compute_type="int8", cpu_threads=os.cpu_count())
    return _model["m"]


def audio_np(path):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         check=True, stdout=subprocess.PIPE).stdout
    return np.frombuffer(raw, dtype=np.float32)


TAJIKISH = {"ar", "fa", "ur", "ps", "tg"}  # Whisper hears Tajik as Arabic/Persian/Urdu/Pashto -> treat as Tajik (output in Cyrillic)


def choose_lang(probs, mixed_ok=True):
    """probs: [(lang, prob)] from Whisper language detection -> (language or None, mixed ru/en).
    Arabic/Persian/Urdu/Pashto/Tajik as the top guess (or a strong 2nd guess behind a non-ru/en language) = Tajik ('tg')."""
    top = sorted((p for p in probs if p[0] in LANGS), key=lambda p: -p[1])
    if not top:
        return "ru", False
    if top[0][0] in TAJIKISH:
        return "tg", False
    if len(top) > 1 and top[0][0] not in ("ru", "en") and top[1][0] in TAJIKISH and top[1][1] >= 0.15:
        return "tg", False
    if mixed_ok and len(top) > 1 and top[1][1] >= 0.2 and {top[0][0], top[1][0]} == {"ru", "en"}:
        return None, True  # mixed Russian/English lesson: detect per chunk
    return top[0][0], False


def pick_lang(model, audio, mixed_ok=True):
    forced = os.environ.get("LESSON_LANG", "auto").strip().lower()
    if forced not in ("", "auto"):
        return forced, False  # a language chosen by hand always wins
    try:
        _, _, probs = model.detect_language(audio, language_detection_segments=5)
        log("language guess:", [(a, round(b, 2)) for a, b in sorted((p for p in probs if p[0] in LANGS), key=lambda p: -p[1])[:3]])
        return choose_lang(probs, mixed_ok)
    except Exception as e:
        log("language detection failed, using ru:", repr(e))
        return "ru", False


def transcribe(path):
    model = get_model()
    au = audio_np(path)
    lang, mixed = pick_lang(model, au)
    kw = {"multilingual": True} if mixed else {}
    sg, info = model.transcribe(au, language=lang, vad_filter=True, beam_size=2, condition_on_previous_text=False, **kw)
    segs = []
    for s in sg:
        segs.append((s.start, s.text.strip()))
        if len(segs) % 100 == 0:
            log(f"  {mmss(s.end)} / {mmss(info.duration)}")
    return segs, ("ru+en" if mixed else info.language), info.duration


def frames(video, d):
    fd = d / "frames"
    fd.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["ffmpeg", "-nostdin", "-skip_frame", "nokey", "-i", str(video), "-vf",
                        f"select='gt(scene,0.2)+isnan(prev_selected_t)+gte(t-prev_selected_t,30)',scale='min({FRAME_W},iw)':-2,showinfo", "-fps_mode", "vfr", "-q:v", str(FRAME_Q),
                        str(fd / "f%05d.jpg")], capture_output=True, text=True)
    times = [float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stderr)]
    for i, f in enumerate(sorted(fd.glob("f*.jpg"))):
        t = times[i] if i < len(times) else 0
        f.rename(fd / f"{int(t // 60):03d}m{int(t % 60):02d}s_{i:04d}.jpg")
    files = sorted(fd.glob("*.jpg"))
    if len(files) > MAX_FRAMES:
        keep = set(files[:: len(files) // MAX_FRAMES + 1])
        for f in files:
            if f not in keep:
                f.unlink()
    n = len(list(fd.glob("*.jpg")))
    log("frames:", n)
    return n


# ---------------------------------------------------------------- one file
class Course:
    def __init__(self, name):
        self.dir = OUT / safe(name)
        self.extras = self.dir / "_extras"
        self.rows, self.links, self.other, self.passwords, self.n = [], [], [], [], 0

    def extra_doc(self, p, rel):
        if p.stat().st_size <= 20_000_000:
            dst = self.extras / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
        self.passwords += doc_words(p)

    def lesson(self, p, label, subs=None):
        self.n += 1
        name = safe(Path(label).stem)
        d = self.dir / f"{self.n:02d}-{name}"
        t0 = time.time()
        if subs:
            segs, lang, dur = subs, "subs", subs[-1][0]
            log("using ready subtitles:", name)
        else:
            segs, lang, dur = transcribe(p)
        segs = clean(segs, self.links, f"{self.n:02d}-{name}")
        write_transcript(d, name, lang, dur, segs)
        nf = frames(p, d) if FRAMES and p.suffix.lower() in VIDEO else 0
        words = sum(len(x.split()) for _, x in segs)
        self.rows.append((f"{self.n:02d}-{name}", mmss(dur), lang, words, nf, int(time.time() - t0)))
        log(f"done {name}: {mmss(dur)} audio, {words} words, {nf} frames, {int(time.time() - t0)}s")

    def handle(self, p, rel, tmp, depth=0, volumes=()):
        """volumes: the other volume files of a multi-volume archive; they are deleted as soon as it is unpacked (disk)."""
        self.cur_key = Path(rel).as_posix()  # stable id of the lesson inside the course (used by resume)
        suf = p.suffix.lower()
        if suf in ARCH and depth < 3 or (depth == 0 and volumes):
            ex = unpack(p, tmp, self.passwords)
            log("archive", p.name, "->", "unpacked" if ex else "NOT unpacked")
            if ex:
                for v in volumes:
                    Path(v).unlink(missing_ok=True)
                p.unlink(missing_ok=True)
            if not ex:
                self.other.append(f"{rel}  (archive not opened)")
                return
            files = sorted((x for x in ex.rglob("*") if x.is_file()), key=lambda x: natkey(x.relative_to(ex)))
            useful = [x for x in files if x.suffix.lower() in MEDIA or x.suffix.lower() in ARCH]
            if not useful:  # code / data archive: just list it, do not copy hundreds of files
                names = [str(x.relative_to(ex)) for x in files]
                self.other.append(f"{rel}: archive without lessons, {len(names)} files, e.g. " + ", ".join(names[:6]))
                return
            for x in files:
                if x.suffix.lower() in MEDIA or x.suffix.lower() in ARCH or x.suffix.lower() in {".docx", ".txt", ".md", ".pdf", ".pptx"}:
                    sub = Path(rel).with_suffix("") / x.relative_to(ex)
                    try:  # one bad file must not drop the rest of the archive
                        self.handle(x, sub, tmp, depth + 1)
                    except LinkClosed:
                        raise
                    except Exception as e:
                        log("file failed:", type(e).__name__)
                        self.other.append(f"{sub}  (error: {type(e).__name__})")
        elif suf in MEDIA:
            if is_media(p):
                self.lesson(p, rel.name if isinstance(rel, Path) else rel)
            else:
                self.other.append(f"{rel}  (not a playable media file)")
        elif suf in DOCS:
            self.extra_doc(p, rel)
        else:
            self.other.append(str(rel))
        if p.exists():
            p.unlink(missing_ok=True)

    def finish(self):
        self.extras.mkdir(parents=True, exist_ok=True)
        if self.links:
            (self.extras / "links.txt").write_text("\n".join(self.links) + "\n", encoding="utf-8")
        if self.other:
            (self.extras / "other_files.txt").write_text("\n".join(self.other) + "\n", encoding="utf-8")
        if not any(self.extras.iterdir()):
            self.extras.rmdir()
        with open(self.dir / "_course.md", "w", encoding="utf-8") as f:
            f.write(f"# {self.dir.name}\n\n| lesson | length | lang | words | frames | note |\n|---|---|---|---|---|---|\n")
            for r in self.rows:
                f.write("| " + " | ".join(str(x) for x in r) + " |\n")


def fetch_item(kind, ref, rel, tmp):
    """-> list of (local path, label, subs or None)"""
    tmp.mkdir(parents=True, exist_ok=True)
    if kind == "url":
        p = tmp / (safe(rel.stem) + rel.suffix.lower())
        return [(p, rel, None)] if download(ref, p) else []
    if kind == "encbundle":
        import tarfile
        enc = tmp / "bundle.enc"
        if ref.startswith("file:"):  # the owner's PC runs the whole pipeline itself (video card): bundle is a local file, nothing is uploaded
            shutil.copy(urllib.request.url2pathname(urllib.parse.urlparse(ref).path), enc)
        elif not download(ref, enc):
            return []
        tar = tmp / "bundle.tar"
        r = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-pass", "env:LESSON_PASS", "-in", str(enc), "-out", str(tar)])
        enc.unlink(missing_ok=True)
        if r.returncode != 0:
            raise RuntimeError("bundle did not decrypt")
        fd = tmp / "files"
        with tarfile.open(tar) as t:
            t.extractall(fd, filter="data")
        tar.unlink(missing_ok=True)
        return [(x, Path(x.name), None) for x in sorted((x for x in fd.iterdir() if x.is_file()), key=natkey)]
    if kind == "gdown":
        run(["gdown", "--folder", ref, "-O", str(tmp)] if "/folders/" in ref else ["gdown", "--fuzzy", ref, "-O", str(tmp) + "/"])
        return [(x, x.relative_to(tmp), None) for x in sorted(tmp.rglob("*"), key=natkey) if x.is_file()]
    # yt-dlp: ready subtitles first, then media
    sd = tmp / "subs"
    sd.mkdir(exist_ok=True)
    run(["yt-dlp", "--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", "ru.*,ru,en.*,en,tg",
         "--sub-format", "vtt", "--restrict-filenames", "-o", str(sd / "%(title).80s"), ref])
    subs = []
    for v in sorted(sd.glob("*.vtt")):
        t, last, lines = 0, "", []
        for ln in v.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"(\d+):(\d+):(\d+)\.\d+ -->", ln)
            if m:
                t = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
                continue
            ln = re.sub(r"<[^>]+>", "", ln).strip()
            if ln and not ln.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")) and ln != last:
                lines.append((t, ln))
                last = ln
        if lines:
            subs.append(lines)
    md = tmp / "media"
    fmt = "bv*[height<=1080]+ba/b[height<=1080]/b" if FRAMES else "ba/b"
    run(["yt-dlp", "--yes-playlist", "-f", fmt, "--restrict-filenames", "-o",
         str(md / "%(playlist_index|)s%(playlist_index& - |)s%(title).80s.%(ext)s"), ref])
    files = sorted((x for x in md.rglob("*") if x.suffix.lower() in MEDIA), key=natkey)
    return [(x, x.name, subs[0] if len(files) == 1 and subs else None) for x in files]


def fetch_volumes(group, entry, tmp):
    """download ALL volumes of one archive into one folder under names 7-Zip can chain -> (path of the first volume, all paths).
    Raises if any volume is missing: the caller marks the whole archive as failed."""
    tmp.mkdir(parents=True, exist_ok=True)
    paths = []
    for k, (rel, kind, ref) in enumerate(group):
        if kind != "url":
            raise RuntimeError("volume is not a plain file link")
        dest = tmp / vol_local_name(rel)
        if not download(ref, dest):
            raise RuntimeError("a volume could not be downloaded")
        paths.append(dest)
        if k < len(group) - 1:
            pause(1, 3)
    return paths[entry], paths


def ocr_frames(d):
    """Text from screen frames (rus+eng) -> screen_text.txt; used for lessons without speech."""
    from concurrent.futures import ThreadPoolExecutor
    files = sorted((d / "frames").glob("*.jpg"))

    def one(f):
        r = subprocess.run(["tesseract", str(f), "stdout", "-l", "rus+eng", "--psm", "6"], capture_output=True, text=True)
        return f, re.sub(r"\n{2,}", "\n", r.stdout).strip()

    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(one, files))
    last, out = "", []
    for f, t in res:
        key = re.sub(r"\W+", "", t.lower())
        if len(key) < 15 or key == last:
            continue
        last = key
        m = re.match(r"(\d+)m(\d+)s", f.name)
        out.append(f"[{int(m[1])}:{int(m[2]):02d}]\n{t}\n" if m else t)
    if out:
        (d / "screen_text.txt").write_text("\n".join(out), encoding="utf-8")
    log("ocr frames with text:", len(out))
    return len(out)
