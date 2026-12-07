"""Regression: lesson ids with [brackets] (e.g. '09-[tag]_Intro') must match their chunk files in merge.py."""
import glob, inspect, json, tempfile
from pathlib import Path
import merge

src = inspect.getsource(merge)
assert 'glob.escape(lid)' in src and 'glob(f"{lid}' not in src, "merge.py must escape lesson ids in glob"
d = Path(tempfile.mkdtemp())
lid = "09-[sliwbl]_01-Overview"
(d / f"{lid}__000.json").write_text(json.dumps({"segs": [], "lang": "en"}), encoding="utf-8")
assert len(list(d.glob(f"{lid}__*.json"))) == 0, "unescaped pattern would miss the file (the bug)"
assert len(list(d.glob(f"{glob.escape(lid)}__*.json"))) == 1
print("OK: bracket lesson ids test passed")
