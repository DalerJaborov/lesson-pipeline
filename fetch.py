#!/usr/bin/env python3
"""Stage 1 (fetch): link -> files -> audio cut into ~5 min chunks at silences + screen frames.
Writes: out/ (frames, extras), meta.json, audio/ (chunks + shards.json). Prints the shard matrix for stage 2.
Env: LESSON_URL, LESSON_FRAMES"""
import json, math, os, re, shutil, subprocess, sys, time
from pathlib import Path

import lessonlib as L

CHUNK = 300  # seconds
TARGET = int(os.environ.get("LESSON_SHARD_MIN", "8")) * 60  # audio per runner
MAXK = 18
AUDIO = Path("audio")
meta = {"course": None, "lessons": [], "other": [], "links": [], "items": {}, "skipped": {"items": 0, "lessons": 0}}
SKIP = {"items": {}, "lessons": set()}  # filled in main() from the encrypted list the window sends (already finished lessons)


def split_audio(p, lid):
    wav = L.WORK / f"{lid}.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(p), "-vn", "-ac", "1", "-ar", "16000", str(wav)], check=True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(wav)],
                               capture_output=True, text=True).stdout.strip() or 0)
    r = subprocess.run(["ffmpeg", "-nostdin", "-i", str(wav), "-af", "silencedetect=noise=-35dB:d=0.4,volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    mids = [(a + b) / 2 for a, b in zip(starts, ends)]
    mv = re.search(r"mean_volume: (-?[\d.]+) dB", r.stderr)
    mean_db = float(mv[1]) if mv else None
    bounds = [0.0]
    t = CHUNK
    while t < dur - 60:
        near = [m for m in mids if abs(m - t) <= 40 and m > bounds[-1] + 60]
        bounds.append(min(near, key=lambda m: abs(m - t)) if near else float(t))
        t = bounds[-1] + CHUNK
    bounds.append(dur)
    chunks = []
    (AUDIO / lid).mkdir(parents=True, exist_ok=True)
    for i in range(len(bounds) - 1):
        s, e = bounds[i], bounds[i + 1]
        f = f"{lid}/{i:03d}.ogg"
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{s:.2f}", "-t", f"{e - s:.2f}", "-i", str(wav),
                        "-c:a", "libopus", "-b:a", "32k", "-ac", "1", "-ar", "16000", str(AUDIO / f)], check=True)
        chunks.append({"f": f, "s": round(s, 2), "d": round(e - s, 2)})
    wav.unlink(missing_ok=True)
    return dur, chunks, mean_db


class PCourse(L.Course):
    def lesson(self, p, label, subs=None):
        m = re.match(r"^(\d{1,3})~(?:[\w-]{11}~)?", Path(label).name)  # audio sent by the window ("NN~videoid~title.ogg"): keep ITS number
        if m:
            self.n = int(m[1]) - 1
            label = str(Path(label).parent / Path(label).name[m.end():])
        self.n += 1
        key = getattr(self, "cur_key", None) or str(label)
        if L.hkey(key) in SKIP["lessons"]:  # finished earlier: no download of audio, no cutting, no frames; keeps its number
            meta["skipped"]["lessons"] += 1
            L.log(f"#{self.n:02d} ready earlier, skipped")
            return
        name = L.safe(Path(label).stem)
        lid = f"{self.n:02d}-{name}"
        d = self.dir / lid
        rec = {"lid": lid, "name": name, "key": key, "item": getattr(self, "cur_item", ""), "dur": 0.0, "chunks": [], "frames": 0, "done": False}
        t0 = time.time()
        if subs:
            segs = L.clean(subs, self.links, lid)
            dur = subs[-1][0]
            L.write_transcript(d, name, "subs", dur, segs)
            rec.update(done=True, dur=dur, row=[lid, L.mmss(dur), "subs", sum(len(x.split()) for _, x in segs)])
            L.log("using ready subtitles:", name)
        else:
            dur, chunks, mean_db = split_audio(p, lid)
            rec.update(dur=dur, chunks=chunks, db=mean_db)
            L.log(f"{lid}: {L.mmss(dur)} -> {len(chunks)} chunks")
        if L.FRAMES and p.suffix.lower() in L.VIDEO:
            rec["frames"] = L.frames(p, d)
            if rec["frames"] and (rec.get("db") is None or rec["db"] < -45):  # (almost) silent screencast: read the screen as text
                try:
                    rec["ocr"] = L.ocr_frames(d)
                except Exception as e:
                    L.log("ocr failed", repr(e))
        meta["lessons"].append(rec)
        L.log(f"prepared {lid} in {int(time.time() - t0)}s")


def main():
    url = os.environ["LESSON_URL"].strip()
    L.OUT.mkdir(exist_ok=True)
    AUDIO.mkdir(exist_ok=True)
    L.log("link ->", re.sub(r"\?.*", "", url)[:80])
    name, items = L.resolve(url)
    course = PCourse(name or "course")
    meta["course"] = name or "course"
    items.sort(key=lambda it: (Path(it[0]).suffix.lower() not in L.DOCS, L.natkey(it[0])))
    L.log(f"{len(items)} item(s) in '{course.dir.name}'")
    SKIP.update(L.load_skip())
    is_doc = lambda rel: Path(rel).suffix.lower() in L.DOCS
    pending = [it for it in items if not is_doc(it[0]) and L.hkey(Path(it[0]).as_posix()) not in SKIP["items"]]
    L.log(f"already done earlier: {len(SKIP['items'])} item(s), {len(SKIP['lessons'])} lesson(s); to process: {len(pending)} item(s)")
    for n, (rel, kind, ref) in enumerate(items, 1):
        ikey = Path(rel).as_posix()
        if L.hkey(ikey) in SKIP["items"] and not (is_doc(rel) and pending):  # whole item finished earlier: do not even download it
            # (documents are still fetched when something is left to do: archive passwords live in them)
            course.n += SKIP["items"][L.hkey(ikey)]
            meta["skipped"]["items"] += 1
            meta["skipped"]["lessons"] += SKIP["items"][L.hkey(ikey)]
            L.log(f"[{n}/{len(items)}] ready earlier, skipped")
            continue
        if is_doc(rel) and not pending:  # documents are only needed (archive passwords) when something is still to be processed
            L.log(f"[{n}/{len(items)}] nothing new, document skipped")
            continue
        tmp = L.WORK / f"i{n}"
        o0, l0, bad = len(course.other), len(course.links), False
        course.cur_item = ikey
        try:
            L.log(f"[{n}/{len(items)}] {rel}")
            got = L.fetch_item(kind, ref, Path(rel), tmp)
            bad = not got  # nothing came out of the download
            for p, label, subs in got:
                if subs is not None:
                    course.cur_key = f"{ikey}/{label}"
                    course.lesson(p, str(label), subs)
                    p.unlink(missing_ok=True)
                else:
                    course.handle(p, Path(label), tmp)
        except Exception as e:
            L.log("FAILED", rel, repr(e))
            course.other.append(f"{rel}  (error: {e!r})"[:300])
            bad = True
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        new_other = course.other[o0:]
        bad = bad or any(re.search(r"\((error:|archive not opened|not a playable)", x) for x in new_other)
        meta["items"][ikey] = {"bad": bad, "other": new_other, "links": course.links[l0:]}
        if kind == "url":
            L.pause(2, 6)
    meta["other"], meta["links"] = course.other, course.links
    # balance chunks across runners
    flat = [(l["lid"], i, c["f"], c["s"], c["d"], l["dur"]) for l in meta["lessons"] for i, c in enumerate(l["chunks"])]
    total = sum(x[4] for x in flat)
    k = max(1, min(MAXK, math.ceil(total / TARGET)))
    loads, shards = [0.0] * k, [[] for _ in range(k)]
    for lid, i, f, s, d, ldur in sorted(flat, key=lambda x: -x[4]):
        j = loads.index(min(loads))
        shards[j].append([lid, i, f, s, round(ldur, 1)])  # 5th field: lesson length, shard.py does short lessons first
        loads[j] += d
    (AUDIO / "shards.json").write_text(json.dumps({"shards": shards}), encoding="utf-8")
    Path("meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    L.log(f"audio total {L.mmss(total)} in {len(flat)} chunks -> {k} runner(s)")
    gho = os.environ.get("GITHUB_OUTPUT")
    if gho:
        with open(gho, "a") as f:
            f.write("matrix=" + json.dumps({"shard": list(range(k))}) + "\n")


if __name__ == "__main__":
    main()
