import json, os
from rule import apply
S = os.environ["CAL_DATA"]  # scratch dir holding the raw bodies (never committed)
cands = json.load(open(os.path.join(S, "candidates.json"), encoding="utf-8"))
cache = json.load(open(os.path.join(S, "issue_cache.json"), encoding="utf-8"))


def at_merge(merged):
    def f(key):
        v = cache.get(key)
        if not v or "error" in v:
            return None
        return v["closedAt"] is None or v["closedAt"] > merged
    return f


def now(key):
    v = cache.get(key)
    if not v or "error" in v:
        return None
    return v["state"] == "open"


out = []
for c in cands:
    r1, why1 = apply(c["body"], c["repo"], at_merge(c["mergedAt"]))
    r2, why2 = apply(c["body"], c["repo"], now)
    out.append({"id": f"{c['repo']}#{c['number']}", "url": c["url"], "counts": c["counts"],
                "rule_at_merge": r1, "why_at_merge": why1, "rule_now": r2, "why_now": why2})
json.dump(out, open(os.path.join(S, "rule_results.json"), "w", encoding="utf-8"), indent=1)
from collections import Counter
print(Counter(o["rule_at_merge"] for o in out), Counter(o["rule_now"] for o in out))
