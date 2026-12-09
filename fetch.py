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


# Speed model for the split with the owner's video card (measured 07.12.2026, 10 min of Russian speech, large-v3-turbo):
# GTX 1660 Ti, int8_float16 + batched = 3.2 s per audio minute; the same model on 4 CPU threads = 33 s per audio minute (a GitHub shard is about the same or slower).
CPU_SEC_PER_MIN = 33.0   # one GitHub shard
GPU_SEC_PER_MIN = 3.5    # the card, a little pessimistic
GH_SETUP = 180.0         # runner start + pip + model load on GitHub, seconds
PC_SETUP = 40.0          # download of the audio bundle + model load on the PC
MIN_GAIN = 0.85          # the card is used only if the estimate says the run gets at least 15% shorter


def shard_count(sec):
    return max(1, min(MAXK, math.ceil(sec / TARGET)))


def lpt(items, k):
    """longest chunk first onto the least loaded runner -> (shards, loads); items: (lid, i, file, start, dur, lesson_dur)"""
    loads, shards = [0.0] * k, [[] for _ in range(k)]
    for x in sorted(items, key=lambda x: (-x[4], x[0], x[1])):
        j = loads.index(min(loads))
        shards[j].append(x)
        loads[j] += x[4]
    return shards, loads


def est_github(items):
    """seconds until the slowest GitHub shard is done (real chunk distribution, not an average: 28 chunks on 18 runners still means 2 chunks on one)"""
    if not items:
        return 0.0
    _, loads = lpt(items, shard_count(sum(x[4] for x in items)))
    return GH_SETUP + max(loads) / 60 * CPU_SEC_PER_MIN


def est_pc(items):
    return PC_SETUP + sum(x[4] for x in items) / 60 * GPU_SEC_PER_MIN if items else 0.0


def take_share(flat, share):
    """-> (card chunks, github chunks): the longest chunks go to the card until `share` seconds are filled"""
    pc, rest, got = [], [], 0.0
    for x in sorted(flat, key=lambda x: (-x[4], x[0], x[1])):
        if got + x[4] <= share + 1e-6 or not pc:
            pc.append(x)
            got += x[4]
        else:
            rest.append(x)
    return pc, rest


def split_pc(flat, mode):
    """flat: [(lid, i, file, start, dur, lesson_dur)] -> (chunks for the owner's PC, chunks for GitHub).
    mode: off (default) | all (everything on the card, no GitHub shards) | auto (split so that both sides finish together; only if it pays off)."""
    mode = (mode or "off").strip().lower()
    if mode == "off" or not flat:
        return [], list(flat)
    if mode == "all":
        return list(flat), []
    total = sum(x[4] for x in flat)
    base = est_github(flat)
    plans = {}
    for pct in range(5, 101, 5):
        pc, rest = take_share(flat, total * pct / 100)
        plans[pct] = (max(est_pc(pc), est_github(rest)), pc, rest)
    best = min(t for t, _, _ in plans.values())
    if best > base * MIN_GAIN:
        return [], list(flat)
    pct = min(p for p, (t, _, _) in plans.items() if t <= best * 1.03 and t <= base * MIN_GAIN)  # smallest share within 3% of the best estimate (less reliance on the PC)
    return plans[pct][1], plans[pct][2]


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
        m = re.match(r"^(\d{1,3})~(?:[\w-]+~)?", Path(label).name)  # audio sent by the window ("NN~videoid~title.ogg"): keep ITS number (YouTube ids are 11 chars, Vimeo ids are digits: any length)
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
            au = L.has_audio(p)
            if au is None:  # ffprobe cannot read it: a broken file, only this lesson is lost
                rec["bad"] = "file is damaged or unreadable"
                L.log(f"{lid}: unreadable file")
            elif au is False:  # no audio track at all: a silent screencast, frames + screen text only (merge.py writes the "no audio" note)
                rec.update(dur=L.media_duration(p), db=None)
                L.log(f"{lid}: no audio track, frames only")
            else:
                try:
                    dur, chunks, mean_db = split_audio(p, lid)
                    rec.update(dur=dur, chunks=chunks, db=mean_db)
                    L.log(f"{lid}: {L.mmss(dur)} -> {len(chunks)} chunks")
                except Exception as e:  # ffmpeg failed on this file: mark the lesson, go on with the others
                    shutil.rmtree(AUDIO / lid, ignore_errors=True)
                    (L.WORK / f"{lid}.wav").unlink(missing_ok=True)
                    rec["bad"] = "audio could not be extracted"
                    L.log(f"{lid}: audio extraction failed ({type(e).__name__})")
        if L.FRAMES and p.suffix.lower() in L.VIDEO and not rec.get("bad"):
            try:
                rec["frames"] = L.frames(p, d)
            except Exception as e:
                L.log("frames failed", type(e).__name__)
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
    units = L.group_volumes(items)  # a multi-volume archive (.part1.rar, .7z.001, .z01 ...) is ONE unit: all volumes are fetched together
    for n, (grp, entry) in enumerate(units, 1):
        rel, kind, ref = grp[entry or 0]
        ikey = Path(rel).as_posix()
        ikeys = [Path(r).as_posix() for r, _, _ in grp]
        if all(L.hkey(k) in SKIP["items"] for k in ikeys) and not (is_doc(rel) and pending):  # whole item finished earlier: do not even download it
            # (documents are still fetched when something is left to do: archive passwords live in them)
            cnt = sum(SKIP["items"][L.hkey(k)] for k in ikeys)
            course.n += cnt
            meta["skipped"]["items"] += len(grp)
            meta["skipped"]["lessons"] += cnt
            L.log(f"[{n}/{len(units)}] ready earlier, skipped")
            continue
        if is_doc(rel) and not pending:  # documents are only needed (archive passwords) when something is still to be processed
            L.log(f"[{n}/{len(units)}] nothing new, document skipped")
            continue
        tmp = L.WORK / f"i{n}"
        o0, l0, bad = len(course.other), len(course.links), False
        course.cur_item = ikey
        try:
            L.log(f"[{n}/{len(units)}] {rel}" + (f" (+{len(grp) - 1} more volume(s))" if len(grp) > 1 else ""))
            if entry is not None:
                first, vols = L.fetch_volumes(grp, entry, tmp)
                course.handle(first, Path(rel), tmp, volumes=[v for v in vols if v != first])
            else:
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
            L.log("FAILED", type(e).__name__)
            course.other.append(f"{rel}  (error: {e if isinstance(e, L.LinkClosed) else type(e).__name__})"[:300])
            bad = True
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        new_other = course.other[o0:]
        bad = bad or any(re.search(r"\((error:|archive not opened|not a playable)", x) for x in new_other)
        for k in ikeys:  # every volume is an item of its own for the window's resume list; the notes live on the entry volume
            meta["items"][k] = {"bad": bad, "other": new_other if k == ikey else [], "links": course.links[l0:] if k == ikey else []}
        if kind == "url":
            L.pause(2, 6)
    meta["other"], meta["links"] = course.other, course.links
    # balance chunks across runners (and, when the owner switched it on, his video card)
    flat = [(l["lid"], i, c["f"], c["s"], c["d"], l["dur"]) for l in meta["lessons"] for i, c in enumerate(l["chunks"])]
    total = sum(x[4] for x in flat)
    pc_items, rest = split_pc(flat, os.environ.get("LESSON_PC", "off"))
    gh_total = sum(x[4] for x in rest)
    k = max(1, min(MAXK, math.ceil(gh_total / TARGET))) if (rest or not pc_items) else 0
    shards = [[[lid, i, f, s, round(ldur, 1)] for lid, i, f, s, d, ldur in sh] for sh in lpt(rest, k)[0]]  # 5th field: lesson length, shard.py does short lessons first
    pc = [[lid, i, f, s, round(ldur, 1)] for lid, i, f, s, d, ldur in pc_items]
    (AUDIO / "shards.json").write_text(json.dumps({"shards": shards, "pc": pc}), encoding="utf-8")
    Path("meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    L.log(f"audio total {L.mmss(total)} in {len(flat)} chunks -> {k} runner(s)" + (f" + owner's video card: {len(pc)} chunk(s), {L.mmss(total - gh_total)}" if pc else ""))
    gho = os.environ.get("GITHUB_OUTPUT")
    if gho:
        with open(gho, "a") as f:
            f.write("matrix=" + json.dumps({"shard": list(range(max(k, 1)))}) + "\n")  # a matrix may not be empty; the shard job is skipped when k == 0
            f.write(f"k={k}\npc={'true' if pc else 'false'}\n")


if __name__ == "__main__":
    main()
