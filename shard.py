#!/usr/bin/env python3
"""Stage 2 (shard k): transcribe the audio chunks assigned to this runner. Env: SHARD, LESSON_MODEL, LESSON_LANG
Short lessons go first (their results appear earlier); a chunk that fails is retried (2 more tries, then one last pass at the end);
in the end every assigned chunk must have its json - missing ones are listed in parts/missing-<k>.json (merge marks those lessons incomplete)."""
import json, os
from pathlib import Path

import lessonlib as L

RETRIES = 2  # extra tries per chunk after the first one


def order(todo):
    """todo: [lid, idx, file, start, (lesson_dur)] -> shortest lessons first, then by lesson/chunk number. 4-field entries (old fetch) still work."""
    return sorted(todo, key=lambda t: (t[4] if len(t) > 4 else 0, t[0], t[1]))


def _decode(model, au, lang, vad, batch):
    """batch > 0 (video card only): faster-whisper's batched pipeline, 8 speech pieces per pass (measured 1.7x faster than one by one on GTX 1660 Ti,
    same VAD and timestamps). Without VAD (the retry for 'audible but no speech') it is always the plain one-by-one decoder."""
    if batch and vad:
        from faster_whisper import BatchedInferencePipeline
        return BatchedInferencePipeline(model).transcribe(au, language=lang, vad_filter=True, beam_size=2, batch_size=batch, without_timestamps=False)
    return model.transcribe(au, language=lang, vad_filter=vad, beam_size=2, condition_on_previous_text=False)


def transcribe_chunk(model, au, start, batch=0):
    import numpy as np
    rec = {"lang": None, "segs": []}
    if au.size > 8000:
        lang, _ = L.pick_lang(model, au, False)
        sg, info = _decode(model, au, lang, True, batch)
        rec["segs"] = [[round(start + s.start, 2), s.text.strip()] for s in sg]
        rec["lang"] = info.language
        db = float(20 * np.log10(np.sqrt(np.mean(au ** 2)) + 1e-9))
        rec["db"] = round(db, 1)
        if not rec["segs"] and db > -45:  # audible but VAD found nothing: try without the filter
            sg, info = _decode(model, au, lang, False, batch)
            rec["segs"] = [[round(start + s.start, 2), s.text.strip()] for s in sg]
            rec["novad"] = True
    return rec


def part_path(out, lid, idx):
    return out / f"{lid}__{idx:03d}.json"


def run_chunks(todo, out, model_fn, audio_fn, chunk_fn=transcribe_chunk, log=L.log):
    """Process all chunks with retries; returns the list of chunks that still have no json."""
    out.mkdir(exist_ok=True)
    todo = order(todo)

    def attempt(item, tries):
        lid, idx, f, start = item[:4]
        for n in range(1, tries + 1):
            try:
                rec = chunk_fn(model_fn(), audio_fn(f), start)
                part_path(out, lid, idx).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
                return rec
            except Exception as e:
                part_path(out, lid, idx).unlink(missing_ok=True)
                log(f"  chunk {lid} #{idx} failed (try {n}/{tries}): {e!r}")
        return None

    for n, item in enumerate(todo, 1):
        rec = attempt(item, 1 + RETRIES)
        if rec is not None:
            log(f"  chunk {n}/{len(todo)} done ({item[0]} #{item[1]}, {rec['lang']})")
    missing = [t for t in todo if not part_path(out, t[0], t[1]).exists()]
    if missing:  # last pass over what is still missing
        log(f"{len(missing)} chunk(s) missing, one more pass")
        for item in missing:
            attempt(item, 1)
        missing = [t for t in todo if not part_path(out, t[0], t[1]).exists()]
    return missing


def main():
    k = int(os.environ["SHARD"])
    todo = json.load(open("audio/shards.json", encoding="utf-8"))["shards"][k]
    out = Path("parts")
    out.mkdir(exist_ok=True)
    L.log(f"shard {k}: {len(todo)} chunk(s)")
    if not todo:
        return
    missing = run_chunks(todo, out, L.get_model, lambda f: L.audio_np(Path("audio") / f))
    if missing:
        L.log(f"WARNING shard {k}: {len(missing)} of {len(todo)} chunk(s) NOT transcribed")
        (out / f"missing-{k}.json").write_text(json.dumps([[t[0], t[1]] for t in missing]), encoding="utf-8")
    else:
        L.log(f"shard {k}: all {len(todo)} chunk(s) have their result")


if __name__ == "__main__":
    main()
