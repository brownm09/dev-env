"""Join labels with both instrument readings and print hit rates."""
import json, os, sys
from collections import Counter
S = os.environ["CAL_DATA"]  # scratch dir holding the raw bodies (never committed)


def load(prefix):
    out = {}
    for i in range(3):
        p = os.path.join(S, f"{prefix}{i}.json")
        if os.path.exists(p):
            for r in json.load(open(p, encoding="utf-8")):
                out[r["id"]] = r
    return out


labels = load("labels")
adj_path = os.path.join(S, "adjudicated.json")
adj = json.load(open(adj_path, encoding="utf-8")) if os.path.exists(adj_path) else {}
llm = load("apply")
script = {r["id"]: r for r in json.load(open(os.path.join(S, "rule_results.json"), encoding="utf-8"))}
rows = []
for id_, s in script.items():
    lab = adj.get(id_, {}).get("label") or labels.get(id_, {}).get("label")
    rows.append({"id": id_, "url": s["url"], "label": lab,
                 "script": s["rule_at_merge"], "script_why": s["why_at_merge"],
                 "llm": llm.get(id_, {}).get("result"), "llm_clause": llm.get(id_, {}).get("clause"),
                 "llm_detail": llm.get(id_, {}).get("detail"),
                 "label_evidence": adj.get(id_, {}).get("evidence") or labels.get(id_, {}).get("evidence")})
json.dump(rows, open(os.path.join(S, "joined.json"), "w", encoding="utf-8"), indent=1)


def rates(inst):
    good = [r for r in rows if r["label"] and r["label"].startswith("good")]
    bad = [r for r in rows if r["label"] and r["label"].startswith("bad")]
    print(f"== {inst}")
    for name, grp in (("known-good", good), ("known-bad", bad)):
        c = Counter(r[inst] for r in grp)
        print(f"  {name}: n={len(grp)} fire={c['fire']} pass={c['pass']} n/a={c['n/a']} missing={c[None]}")
    for lab in sorted({r['label'] for r in rows if r['label']}):
        c = Counter(r[inst] for r in rows if r["label"] == lab)
        print(f"    {lab}: {dict(c)}")


print("labels:", Counter(r["label"] for r in rows))
rates("script")
rates("llm")
if "-v" in sys.argv:
    for r in rows:
        bad = r["label"] and r["label"].startswith("bad")
        for inst in ("script", "llm"):
            wrong = (bad and r[inst] != "fire") or (not bad and r[inst] == "fire")
            if wrong:
                print(f"MISS {inst:6} {r['id']} label={r['label']} got={r[inst]} | "
                      f"{(r['llm_detail'] if inst == 'llm' else r['script_why'])} || {r['label_evidence']}")
