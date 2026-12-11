#!/usr/bin/env python3
"""Calibrate journal-compose-meta.py verify's report-only checks (dev-env#1574, ADR-144).

Reads composed journals (``sessions/<project>/YYYY-MM-DD-<slug>.md``) from an engineering-journal
ref and runs the helper's own functions on them:

* TOC anchors: every journal with a TOC, grouped by month.
* Token provenance: each journal whose date this machine's ``token-sessions.jsonl`` covers (its
  first logged session's date onward), counting journals whose Token Usage names every logged session
  of that project and date (``ok``), misses some (``missing``), or has none logged (``no-rows``).

engineering-journal is private and dev-env is public, so this prints counts only; ``-v`` adds the
journal paths and anchors for a local look.

    py -3 experiments/2026-12-journal-verify-calibration/calibrate.py [--ref origin/main] [--since YYYY-MM-DD] [-v]
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import urllib.parse
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "..", "claude", "scripts")
sys.path.insert(0, SCRIPTS)
_spec = importlib.util.spec_from_file_location("jcm", os.path.join(SCRIPTS, "journal-compose-meta.py"))
jcm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jcm)

JOURNAL_RE = re.compile(r"sessions/([^/]+)/(\d{4}-\d{2}-\d{2})-[^/]+\.md")


def blobs(repo, ref, paths):
    """``{path: text}`` through one ``git cat-file --batch`` (a non-UTF-8 byte decodes as U+FFFD)."""
    proc = subprocess.run(
        ["git", "-C", repo, "cat-file", "--batch"],
        input="".join(f"{ref}:{p}\n" for p in paths).encode("utf-8"),
        capture_output=True,
        check=True,
    )
    out, pos, texts = proc.stdout, 0, {}
    for path in paths:
        header_end = out.index(b"\n", pos)
        size = int(out[pos:header_end].split()[2])
        body = out[header_end + 1 : header_end + 1 + size]
        pos = header_end + 1 + size + 1
        texts[path] = body.decode("utf-8", errors="replace").lstrip(chr(0xFEFF)).replace("\r\n", "\n").replace("\r", "\n")
    return texts


def github_anchors(path, ref_sha):
    """The heading anchors GitHub itself renders for ``path`` (the ground truth for heading_slug)."""
    proc = subprocess.run(
        ["gh", "api", f"repos/brownm09/engineering-journal/contents/{path}?ref={ref_sha}",
         "-H", "Accept: application/vnd.github.html"],
        capture_output=True, check=False,
    )
    if proc.returncode != 0:   # a rate limit or network error costs one journal, not the run
        return None, None
    html = proc.stdout.decode("utf-8", errors="replace")
    headings = set(re.findall(r'<a id="user-content-([^"]+)" class="anchor"', html))
    return headings, set(re.findall(r'(?:id|name)="user-content-([^"]+)"', html))


def render_check(args, journals, texts):
    """Compare heading_anchors and broken_toc_anchors with GitHub's rendering, on every flagged journal
    and every ``--render``-th unflagged one."""
    sha = subprocess.run(["git", "-C", args.repo, "rev-parse", args.ref], capture_output=True, check=True).stdout.decode().strip()
    counts = Counter()
    unflagged = 0
    for path in journals:
        text = texts[path]
        if not jcm.has_toc(text):
            continue
        broken = jcm.broken_toc_anchors(text)
        if not broken:
            unflagged += 1
            if unflagged % args.render:
                continue
        kind = "flagged" if broken else "unflagged"
        truth, every_id = github_anchors(path, sha)
        if truth is None:
            counts[f"{kind}-render-error"] += 1
            continue
        ours = jcm.heading_anchors(text) - {a for line in jcm.unfenced_lines(text) for a in jcm._HTML_ANCHOR_RE.findall(line)}
        toc = [m.group(1) for m in map(jcm._TOC_ENTRY_RE.match, jcm.unfenced_lines(text)) if m]
        truly_broken = [a for a in toc if urllib.parse.unquote(a) not in every_id and urllib.parse.unquote(a).lower() not in every_id]
        counts[f"{kind}-journals"] += 1
        counts[f"{kind}-slugs-differ"] += ours != truth
        counts[f"{kind}-verdict-agrees"] += sorted(broken) == sorted(truly_broken)
        if args.v and (ours != truth or sorted(broken) != sorted(truly_broken)):
            print(f"RENDER {path}: ours-only={sorted(ours - truth)[:3]} github-only={sorted(truth - ours)[:3]} "
                  f"flagged={broken[:3]} github-broken={truly_broken[:3]}")
    print("Render check vs GitHub: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default="C:/Users/brown/Git/engineering-journal")
    parser.add_argument("--ref", default="origin/main")
    parser.add_argument("--since", default="0000-00-00")
    parser.add_argument("--log", default=jcm.DEFAULT_TOKEN_LOG)
    parser.add_argument("--render", type=int, default=0,
                        help="compare with GitHub's rendering: every flagged journal and every Nth unflagged one")
    parser.add_argument("-v", action="store_true")
    args = parser.parse_args()

    names = subprocess.run(
        ["git", "-C", args.repo, "ls-tree", "-r", args.ref, "--name-only"], capture_output=True, check=True
    ).stdout.decode("utf-8").splitlines()
    journals = sorted(n for n in names if JOURNAL_RE.fullmatch(n) and JOURNAL_RE.fullmatch(n).group(2) >= args.since)
    texts = blobs(args.repo, args.ref, journals)

    logged = []
    with open(args.log, encoding="utf-8-sig", errors="replace") as handle:
        for row in handle:
            try:
                session = json.loads(row)
            except (ValueError, RecursionError):
                continue
            if isinstance(session, dict):
                logged.append(str(session.get("first_turn_ts") or "")[:10])
    log_start = min((d for d in logged if d), default="9999")

    toc = Counter()
    provenance = Counter()
    for path in journals:
        project, date = JOURNAL_RE.fullmatch(path).groups()
        text = texts[path]
        if jcm.has_toc(text):
            broken = jcm.broken_toc_anchors(text)
            toc[(date[:7], "with-toc")] += 1
            if broken:
                toc[(date[:7], "flagged")] += 1
                if args.v:
                    print(f"TOC {path}: {broken}")
        if project != "meta" and date >= log_start:
            expected = jcm.project_session_ids(args.log, date, project)
            if not expected:
                provenance["no-rows"] += 1
                continue
            uncited = expected - jcm.cited_session_ids(text)
            provenance["missing" if uncited else "ok"] += 1
            if args.v and uncited:
                print(f"PROVENANCE {path}: {len(uncited)}/{len(expected)} uncited")
            provenance["placeholder"] += bool(jcm.unquoted_placeholders(text))

    if args.render:
        render_check(args, journals, texts)

    months = sorted({m for m, _ in toc})
    total = sum(toc[(m, "with-toc")] for m in months)
    flagged = sum(toc[(m, "flagged")] for m in months)
    print(f"TOC anchors ({args.ref}, {len(journals)} journals from {args.since}): {flagged}/{total} with a TOC flagged")
    for month in months:
        print(f"  {month}: {toc[(month, 'flagged')]}/{toc[(month, 'with-toc')]}")
    print(f"Token provenance (log from {log_start}): " + ", ".join(f"{k}={v}" for k, v in sorted(provenance.items())))


if __name__ == "__main__":
    main()
