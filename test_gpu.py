#!/usr/bin/env python3
"""Offline tests (fake data, no GPU/network/model) for the owner's-video-card share: split planning, gpu_shard worker rules (batches, out-of-memory,
missing chunks), batched decoding switch, local bundle path. Run: python test_gpu.py"""
import json, sys, tempfile, types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fetch as F
import gpu_shard as GS
import lessonlib as L
import shard as SH


def chunks(n, d=300.0, per_lesson=2):
    return [(f"{i // per_lesson + 1:02d}-les", i % per_lesson, f"f{i}.ogg", (i % per_lesson) * d, d, d * per_lesson) for i in range(n)]


def test_split():
    flat = chunks(8)
    assert F.split_pc(flat, "off") == ([], flat) and F.split_pc(flat, "") == ([], flat)          # default: nothing changes
    assert F.split_pc(flat, "all") == (flat, [])
    assert F.split_pc([], "auto") == ([], [])
    # 40 min of audio: the card alone is clearly faster than runner start-up + CPU -> everything on the card
    pc, rest = F.split_pc(flat, "auto")
    assert len(pc) == 8 and rest == [], (len(pc), len(rest))
    # 3 hours = 36 chunks on 18 runners (2 each): taking a few chunks away does not shorten the slowest runner, the card alone is slower -> not used
    big = chunks(36)
    pc, rest = F.split_pc(big, "auto")
    assert sorted(pc + rest) == sorted(big)
    assert not pc or max(F.est_pc(pc), F.est_github(rest)) <= F.est_github(big) * F.MIN_GAIN + 1e-6           # whatever it picks must really pay off
    # 5 hours: the card is a real helper (about 40% of the audio)
    five = chunks(60)
    pc, rest = F.split_pc(five, "auto")
    share = sum(x[4] for x in pc) / sum(x[4] for x in five)
    assert 0.25 <= share <= 0.5, share
    assert max(F.est_pc(pc), F.est_github(rest)) <= F.est_github(five) * F.MIN_GAIN + 1e-6
    # 20 hours: the card is a bonus server (~a third), not the main force
    huge = chunks(240)
    pc, rest = F.split_pc(huge, "auto")
    share = sum(x[4] for x in pc) / sum(x[4] for x in huge)
    assert 0.2 <= share <= 0.45, share
    # a tiny job: the card is only worth it if the estimate says so, and never more than all
    one = chunks(1)
    pc, rest = F.split_pc(one, "auto")
    assert len(pc) + len(rest) == 1
    # every chunk is in exactly one list (no loss, no duplicates)
    for n in (1, 2, 5, 17, 36, 100):
        c = chunks(n, per_lesson=3)
        a, b = F.split_pc(c, "auto")
        assert sorted(a + b) == sorted(c), n


def test_speed_model_matches_measurement():
    # measured 07.12.2026: card 3.2 s/min (modelled 3.5), 4 CPU threads 33 s/min -> one card = about 9-10 CPU servers
    assert 8 <= F.CPU_SEC_PER_MIN / F.GPU_SEC_PER_MIN <= 11
    assert F.est_pc(chunks(2)) < F.est_github(chunks(2))      # 10 min: card first
    assert F.est_github(chunks(240)) < F.est_pc(chunks(240))  # 20 h: 18 servers beat the single card
    # the granularity trap: 36 chunks on 18 runners = 2 each; taking 8 chunks away still leaves 2 on one runner -> no gain, the planner must see it
    c36 = chunks(36)
    assert F.est_github(F.take_share(c36, 8 * 300)[1]) == F.est_github(c36)
    pc, rest = F.split_pc(c36, "auto")
    assert not pc or F.est_github(rest) < F.est_github(c36), "a share that does not shorten the slowest runner must not be used"


def test_batches():
    assert GS.pick_batches("cuda") == [8, 4, 0] and GS.pick_batches("cpu") == [0]
    import os
    os.environ["LESSON_BATCH"] = "0"
    assert GS.pick_batches("cuda") == [0]
    os.environ["LESSON_BATCH"] = "16"
    assert GS.pick_batches("cuda") == [16, 8, 0]
    del os.environ["LESSON_BATCH"]


def test_worker():
    work = Path(tempfile.mkdtemp(prefix="gpu-"))
    (work / "audio").mkdir()
    todo = [["01-a", 0, "a0", 0.0, 100.0], ["01-a", 1, "a1", 60.0, 100.0], ["02-b", 0, "b0", 0.0, 400.0], ["03-dead", 0, "d0", 0.0, 500.0]]
    (work / "audio" / "shards.json").write_text(json.dumps({"shards": [], "pc": todo}), encoding="utf-8")
    seen, said, logs = [], [], []

    def chunk_fn(model, au, start, batch):
        seen.append((au, batch))
        if au == "d0":
            raise RuntimeError("something else broke")
        if batch == 8:                                     # the owner's video editor holds the memory: 8 does not fit, 4 does
            raise RuntimeError("CUDA failed with error out of memory")
        return {"lang": "ru", "segs": [[start, "text " + au]], "db": -20.0}

    code = GS.run(work, model_fn=lambda: object(), audio_fn=lambda f: f, chunk_fn=chunk_fn, log=logs.append, say=said.append)
    assert code == 1                                       # one chunk could not be done
    parts = sorted(p.name for p in (work / "parts").glob("*.json"))
    assert parts == ["01-a__000.json", "01-a__001.json", "02-b__000.json", "missing-pc.json"], parts
    assert json.loads((work / "parts" / "missing-pc.json").read_text()) == [["03-dead", 0]]
    assert any(b == 4 for _, b in seen) and not any(b == 8 for a, b in seen if a == "b0" and seen.index((a, b)) > 3), seen   # moved down once, stays down
    assert [s for s in said if s.startswith("PROGRESS")][-1] == "PROGRESS 3 4"
    assert said[0] == "DEVICE cuda"
    # short lessons first (shard.order), result json is in the same format merge.py reads
    d = json.loads((work / "parts" / "01-a__001.json").read_text(encoding="utf-8"))
    assert d["segs"][0][0] == 60.0 and d["lang"] == "ru"

    # nothing reserved for the card -> exit code 2, no parts
    w2 = Path(tempfile.mkdtemp(prefix="gpu-"))
    (w2 / "audio").mkdir()
    (w2 / "audio" / "shards.json").write_text(json.dumps({"shards": [[]], "pc": []}), encoding="utf-8")
    assert GS.run(w2, model_fn=lambda: object(), audio_fn=lambda f: f, chunk_fn=chunk_fn, log=lambda m: None, say=lambda m: None) == 2
    # old fetch (no "pc" key at all) is fine too
    (w2 / "audio" / "shards.json").write_text(json.dumps({"shards": [[]]}), encoding="utf-8")
    assert GS.run(w2, model_fn=lambda: object(), audio_fn=lambda f: f, chunk_fn=chunk_fn, log=lambda m: None, say=lambda m: None) == 2


def test_decode_switch():
    """batch=0 -> the same plain decoder as before (GitHub); batch>0 + VAD -> BatchedInferencePipeline with timestamps; no-VAD retry is never batched."""
    calls = []

    class Seg:
        def __init__(self, s, t):
            self.start, self.text = s, t

    class Info:
        language, duration = "ru", 1.0

    class Model:
        def transcribe(self, au, **kw):
            calls.append(("plain", kw))
            return [], Info()

        def detect_language(self, audio, language_detection_segments=5):
            return "ru", 1.0, [("ru", 1.0)]

    class Batched:
        def __init__(self, m):
            self.m = m

        def transcribe(self, au, **kw):
            calls.append(("batched", kw))
            return [Seg(1.0, " hi ")], Info()

    fake = types.ModuleType("faster_whisper")
    fake.BatchedInferencePipeline = Batched
    old = sys.modules.get("faster_whisper")
    sys.modules["faster_whisper"] = fake
    try:
        import numpy as np
        au = (np.random.RandomState(0).randn(16000 * 3) * 0.1).astype("float32")
        rec = SH.transcribe_chunk(Model(), au, 100.0)                       # GitHub path
        assert [c[0] for c in calls] == ["plain", "plain"] and calls[0][1]["vad_filter"] is True and calls[1][1]["vad_filter"] is False, calls
        calls.clear()
        rec = SH.transcribe_chunk(Model(), au, 100.0, 8)                    # card path
        assert calls[0][0] == "batched" and calls[0][1]["batch_size"] == 8 and calls[0][1]["without_timestamps"] is False and len(calls) == 1
        assert rec["segs"] == [[101.0, "hi"]] and rec["lang"] == "ru"
        calls.clear()

        class Empty(Batched):
            def transcribe(self, au, **kw):
                calls.append(("batched", kw))
                return [], Info()
        fake.BatchedInferencePipeline = Empty
        SH.transcribe_chunk(Model(), au, 0.0, 8)                            # audible but nothing found: retry is the plain decoder without VAD
        assert [c[0] for c in calls] == ["batched", "plain"] and calls[1][1]["vad_filter"] is False, calls
    finally:
        if old is not None:
            sys.modules["faster_whisper"] = old
        else:
            del sys.modules["faster_whisper"]


def test_local_bundle_ref():
    import urllib.parse, urllib.request
    p = Path(tempfile.mkdtemp(prefix="gpu-")) / "папка с пробелом" / "audio.enc"
    p.parent.mkdir()
    p.write_bytes(b"x")
    ref = p.resolve().as_uri()
    assert ref.startswith("file:") and Path(urllib.request.url2pathname(urllib.parse.urlparse(ref).path)) == p.resolve()
    url = "lessonaudio:" + ref
    name, items = L.resolve(url)
    assert items == [(Path("bundle"), "encbundle", ref)]


def test_model_ref():
    import os
    d = Path(tempfile.mkdtemp(prefix="models-"))
    (d / "turbo").mkdir()
    (d / "turbo" / "model.bin").write_bytes(b"x")
    os.environ["LESSON_MODEL"] = "turbo"
    os.environ["LESSON_MODELS_DIR"] = str(d)
    assert L.model_ref() == str(d / "turbo")                 # local copy wins (no download)
    os.environ["LESSON_MODEL"] = "large"
    assert L.model_ref() == L.MODELS["large"]                # not on disk -> Hugging Face id
    del os.environ["LESSON_MODELS_DIR"]
    os.environ["LESSON_MODEL"] = "turbo"
    assert L.model_ref() == L.MODELS["turbo"]                # GitHub runner: unchanged


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("OK: video card share tests passed")
