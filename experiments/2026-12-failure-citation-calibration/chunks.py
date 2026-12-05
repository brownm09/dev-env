"""Split candidates into labeling chunks, each with the issue states its bodies reference."""
import json, os
from refs_util import REF
S = os.environ["CAL_DATA"]  # scratch dir holding the raw bodies (never committed)
cands = json.load(open(os.path.join(S, "candidates.json"), encoding="utf-8"))
cache = json.load(open(os.path.join(S, "issue_cache.json"), encoding="utf-8"))
N = 3
for i in range(N):
    part = cands[i::N]
    items = []
    for c in part:
        keys = []
        for m in REF.finditer(c["body"]):
            repo = m.group(1) or m.group(3) or c["repo"]
            num = m.group(2) or m.group(4) or m.group(5)
            keys.append(f"{repo}#{num}")
        items.append({"id": f"{c['repo']}#{c['number']}", "mergedAt": c["mergedAt"], "body": c["body"],
                      "referenced": {k: cache.get(k) for k in dict.fromkeys(keys)}})
    json.dump(items, open(os.path.join(S, f"chunk{i}.json"), "w", encoding="utf-8"), indent=1)
    print(i, len(items))
