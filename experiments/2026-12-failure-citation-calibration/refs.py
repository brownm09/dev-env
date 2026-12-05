"""Resolve every issue reference in the candidate bodies to state + closedAt (cache)."""
import json, os, re, subprocess
S = os.environ["CAL_DATA"]  # scratch dir holding the raw bodies (never committed)
REF = re.compile(r"(?:https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+))|(?:\b([\w.-]+/[\w.-]+)#(\d+))|(?:(?<![\w/&])#(\d+))")
cands = json.load(open(os.path.join(S, "candidates.json"), encoding="utf-8"))
cache_path = os.path.join(S, "issue_cache.json")
cache = json.load(open(cache_path, encoding="utf-8")) if os.path.exists(cache_path) else {}
want = set()
for c in cands:
    for m in REF.finditer(c["body"]):
        repo = m.group(1) or m.group(3) or c["repo"]
        num = m.group(2) or m.group(4) or m.group(5)
        want.add(f"{repo}#{num}")
print(len(want), "refs")
for key in sorted(want):
    if key in cache:
        continue
    repo, num = key.split("#")
    r = subprocess.run(["gh", "api", f"repos/{repo}/issues/{num}"], capture_output=True)
    if r.returncode != 0:
        cache[key] = {"error": r.stderr.decode("utf-8", "replace")[:200]}
    else:
        d = json.loads(r.stdout.decode("utf-8"))
        cache[key] = {"state": d["state"], "closedAt": d.get("closed_at"), "isPR": "pull_request" in d,
                      "title": d["title"]}
json.dump(cache, open(cache_path, "w", encoding="utf-8"), indent=1)
print("errors:", sum(1 for v in cache.values() if "error" in v))
