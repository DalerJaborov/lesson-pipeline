#!/usr/bin/env python3
"""Stage 2 (shard k): transcribe the audio chunks assigned to this runner. Env: SHARD, LESSON_MODEL, LESSON_LANG"""
import json, os
from pathlib import Path

import numpy as np

import lessonlib as L


def main():
    k = int(os.environ["SHARD"])
    todo = json.load(open("audio/shards.json", encoding="utf-8"))["shards"][k]
    out = Path("parts")
    out.mkdir(exist_ok=True)
    L.log(f"shard {k}: {len(todo)} chunk(s)")
    if not todo:
        return
    model = L.get_model()
    for n, (lid, idx, f, start) in enumerate(sorted(todo), 1):
        au = L.audio_np(Path("audio") / f)
        rec = {"lang": None, "segs": []}
        if au.size > 8000:
            lang, _ = L.pick_lang(model, au, False)
            sg, info = model.transcribe(au, language=lang, vad_filter=True, beam_size=2, condition_on_previous_text=False)
            rec["segs"] = [[round(start + s.start, 2), s.text.strip()] for s in sg]
            rec["lang"] = info.language
            db = float(20 * np.log10(np.sqrt(np.mean(au ** 2)) + 1e-9))
            rec["db"] = round(db, 1)
            if not rec["segs"] and db > -45:  # audible but VAD found nothing: try without the filter
                sg, info = model.transcribe(au, language=lang, vad_filter=False, beam_size=2, condition_on_previous_text=False)
                rec["segs"] = [[round(start + s.start, 2), s.text.strip()] for s in sg]
                rec["novad"] = True
        (out / f"{lid}__{idx:03d}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        L.log(f"  chunk {n}/{len(todo)} done ({lid} #{idx}, {rec['lang']})")


if __name__ == "__main__":
    main()
