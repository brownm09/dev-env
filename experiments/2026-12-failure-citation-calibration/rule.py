"""Mechanical reading of /review Step 2e item 7 (dev-env SKILL.md at b6a64f7)."""
import re

# One summary = "Tests:" followed by a comma list of "<N> <word>" (any order: the
# PR template's "N passed, N skipped, N failed" and Jest's "N failed, N passed, N total").
SUMMARY = re.compile(r"\bTests:\s*((?:\d+\s+[a-z]+\s*,?\s*)+)", re.I)
TESTS_LINE = re.compile(r"^.*\bTests:\s*\d+\s+[a-z]+.*$", re.I | re.M)
FAILED = re.compile(r"(\d+)\s+failed", re.I)
REF = re.compile(
    r"(?:https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+))"
    r"|(?:\b([\w.-]+/[\w.-]+)#(\d+))"
    r"|(?:(?<![\w/&])#(\d+))")
CLOSING = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*$", re.I)
LIST_LINE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def refs(text, own_repo, drop_closing=True):
    out = []
    for m in REF.finditer(text):
        if drop_closing and CLOSING.search(text[max(0, m.start() - 20):m.start()]):
            continue
        repo = m.group(1) or m.group(3) or own_repo
        num = m.group(2) or m.group(4) or m.group(5)
        out.append(f"{repo}#{num}")
    return out


def failed_counts(body):
    sums = [m.group(1) for m in SUMMARY.finditer(body)]
    return [int(FAILED.search(s).group(1)) if FAILED.search(s) else 0 for s in sums], sums


def apply(body, own_repo, is_open):
    """Return (result, reason). result in {'fire', 'pass', 'n/a'}.

    is_open(key) -> True/False/None (None = unresolvable).
    """
    counts, _ = failed_counts(body)
    if not any(c > 0 for c in counts):
        return "n/a", "no non-zero failed count"
    if counts[-1] == 0:
        return "pass", "skip: final Tests: line shows 0 failed (fixed in PR)"
    rs = refs(body, own_repo)
    if not rs:
        return "fire", "no issue reference outside closing keywords"
    for line in body.splitlines():
        if LIST_LINE.match(line) and re.search(r"fail", line, re.I) and not TESTS_LINE.match(line):
            if not refs(line, own_repo):
                return "fire", "failure line without reference: " + line.strip()[:120]
    closed = [k for k in dict.fromkeys(rs) if is_open(k) is False]
    if closed:
        return "fire", "closed reference(s): " + ", ".join(closed)
    return "pass", "references present and open"
