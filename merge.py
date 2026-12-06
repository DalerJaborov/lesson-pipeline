#!/usr/bin/env python3
"""Stage 3 (merge): chunks -> one clean transcript per lesson + course index."""
import json
from collections import Counter
from pathlib import Path

import lessonlib as L


def main():
    meta = json.load(open("meta.json", encoding="utf-8"))
    course = L.Course(meta["course"] or "course")
    course.other, course.links = meta["other"], meta["links"]
    for rec in meta["lessons"]:
        lid = rec["lid"]
        if rec["done"]:
            course.rows.append((*rec["row"], rec["frames"], "-"))
            continue
        segs, langs, dbs = [], Counter(), []
        for p in sorted(Path("parts").glob(f"{lid}__*.json")):
            d = json.loads(p.read_text(encoding="utf-8"))
            segs += [(t, x) for t, x in d["segs"]]
            if d["lang"]:
                langs[d["lang"]] += 1
            if d.get("db") is not None:
                dbs.append(d["db"])
        missing = len(rec["chunks"]) - len(list(Path("parts").glob(f"{lid}__*.json")))
        segs.sort(key=lambda a: a[0])
        top = langs.most_common(2)
        lang = "?" if not top else (top[0][0] if len(top) == 1 or top[1][1] < 0.25 * sum(langs.values()) else "+".join(sorted(a for a, _ in top)))
        segs = L.clean(segs, course.links, lid)
        L.write_transcript(course.dir / lid, rec["name"], lang, rec["dur"], segs)
        note = "-"
        if not segs:
            avg = (sum(dbs) / len(dbs)) if dbs else rec.get("db")
            if avg is None or avg < -50:
                note = "no audio (silent video) - see frames and screen_text.txt"
            else:
                note = f"audio present ({avg:.0f} dB) but no speech found (music/noise?) - see frames"
            if rec.get("ocr"):
                note += f"; screen text from {rec['ocr']} frames"
            (course.dir / lid / "transcript.txt").write_text(f"# {rec['name']} ({lang}, {L.mmss(rec['dur'])})\n\n({note})\n", encoding="utf-8")
        if missing:
            L.log(f"WARNING {lid}: {missing} chunk(s) missing")
            course.other.append(f"{lid}: {missing} audio chunk(s) were not transcribed")
        course.rows.append((lid, L.mmss(rec["dur"]), lang, sum(len(x.split()) for _, x in segs), rec["frames"], note))
    course.finish()
    L.log("merged", len(course.rows), "lesson(s)")


if __name__ == "__main__":
    main()
