#!/usr/bin/env python3
"""The owner's PC as one more server: transcribe the audio chunks that fetch.py reserved for the video card ("pc" list of audio/shards.json).
Runs in the gpu-venv Python of the PC (faster-whisper + CUDA wheels), same rules as shard.py (VAD, retry without VAD, Tajik rule, retries, final check).
usage: python gpu_shard.py WORKDIR     (WORKDIR holds audio/ with the decrypted chunks; results go to WORKDIR/parts)
env: LESSON_MODEL, LESSON_LANG, LESSON_MODELS_DIR, LESSON_BATCH (default 8; 0 = one by one), LESSON_DEVICE (cuda | cpu = slow emergency path)
stdout: 'PROGRESS done total' lines (the window shows them), 'DEVICE cuda|cpu'. Exit 0 = every chunk has its json, 1 = some missing, 2 = nothing to do."""
import functools, json, os, sys
from pathlib import Path

import lessonlib as L
import shard as SH


def pick_batches(device):
    """VRAM is shared with the owner's other programs (video editor...): out of memory -> smaller batches -> one by one."""
    b = int(os.environ.get("LESSON_BATCH", "8"))
    if device != "cuda" or b <= 0:
        return [0]
    return sorted({b, max(b // 2, 1), 0}, reverse=True)


def load_model():
    """-> (model, device). A broken CUDA setup falls back to the CPU (slow, but nothing is lost)."""
    if os.environ.get("LESSON_DEVICE", "cuda") == "cuda":
        os.environ["LESSON_DEVICE"] = "cuda"
        try:
            m = L.get_model()
            return m, "cuda"
        except Exception as e:
            L.log("video card not usable, falling back to CPU:", repr(e)[:200])
            L._model["m"] = None
    os.environ["LESSON_DEVICE"] = "cpu"
    return L.get_model(), "cpu"


def run(work, model_fn=None, audio_fn=None, chunk_fn=None, log=L.log, say=print):
    work = Path(work)
    todo = json.loads((work / "audio" / "shards.json").read_text(encoding="utf-8")).get("pc", [])
    if not todo:
        return 2
    out = work / "parts"
    out.mkdir(exist_ok=True)
    device = "cuda"
    if model_fn is None:
        m, device = load_model()
        model_fn = lambda: m
    say(f"DEVICE {device}")
    batches = pick_batches(device)
    state = {"i": 0}

    def tr(model, au, start):  # one chunk: try the biggest batch first; a CUDA out-of-memory moves to a smaller one for the rest of the run
        while True:
            b = batches[state["i"]]
            try:
                return chunk_fn(model, au, start, b) if chunk_fn else SH.transcribe_chunk(model, au, start, b)
            except Exception as e:
                if state["i"] + 1 < len(batches) and ("out of memory" in str(e).lower() or "cuda" in str(e).lower()):
                    state["i"] += 1
                    log(f"  GPU error ({str(e)[:80]}); batch {batches[state['i'] - 1]} -> {batches[state['i']]}")
                    continue
                raise

    done = {"n": 0}

    def counting(msg):
        log(msg)
        if "done (" in msg:
            done["n"] += 1
            say(f"PROGRESS {done['n']} {len(todo)}")

    missing = SH.run_chunks(todo, out, model_fn, audio_fn or (lambda f: L.audio_np(work / "audio" / f)), tr, counting)
    if missing:
        (out / "missing-pc.json").write_text(json.dumps([[t[0], t[1]] for t in missing]), encoding="utf-8")
        log(f"WARNING video card: {len(missing)} of {len(todo)} chunk(s) NOT transcribed")
        return 1
    log(f"video card: all {len(todo)} chunk(s) have their result")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(line_buffering=True)
    sys.exit(run(sys.argv[1]))
