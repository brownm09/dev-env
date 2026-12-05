import json, re, sys, os
S = os.environ["CAL_DATA"]  # scratch dir holding the raw bodies (never committed)
TESTS = re.compile(r"Tests:\s*[^\n]*?(\d+)\s+failed", re.I)
out = []
for fn in ["brownm09_dev-env", "merickvaughn_lifting-logbook", "brownm09_career-playbook"]:
    with open(os.path.join(S, fn + ".json"), encoding="utf-8") as f:
        prs = json.load(f)
    for p in prs:
        body = p["body"] or ""
        lines = [m for m in TESTS.finditer(body)]
        counts = [int(m.group(1)) for m in lines]
        if any(c > 0 for c in counts):
            out.append({"repo": fn.replace("_", "/", 1), "number": p["number"], "url": p["url"],
                        "mergedAt": p["mergedAt"], "counts": counts, "body": body})
with open(os.path.join(S, "candidates.json"), "w", encoding="utf-8") as f:
    json.dump(out, f, indent=1)
from collections import Counter
print(len(out), Counter(o["repo"] for o in out))
