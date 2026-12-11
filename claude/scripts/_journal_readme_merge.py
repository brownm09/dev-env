"""Resolve a README the journal-compose replay could not 3-way-merge (dev-env#1598).

Purpose: journal-compose-replay.sh calls this for README.md and sessions/<project>/README.md when
`git merge-file` conflicts, and it resolves only the collision shapes every compose now produces.

Since engineering-journal#370 the READMEs have a bounded shape (engineering-journal CLAUDE.md,
"README update rule: replace, never stack"), so a compose that lands after another one collides
in the same predictable places:

- a folder README's Entries table, where both sides append a row after the same last row;
- a folder README's one dated day paragraph and its "Where to start next session" line, which
  both sides replace;
- the root README's `**Recent (YYYY-MM-DD):**` / `**Open:**` / `**Next:**` bullets for one
  project, and the `<!-- start-here -->` block, which both sides replace.

Each of those regions is cut out of all three versions and replaced by a placeholder line, and
everything left (the skeleton) goes through `git merge-file`. A skeleton conflict means some other
part of the file changed on both sides: that is not a known shape, so the file is refused. Then
each region is resolved: a region only one side changed takes that side; Entries rows are the
union, each row the draft added inserted after the last of main's rows dated on or before it; a
one-day block both sides replaced keeps the side with the later date, and equal or missing dates
refuse. Anything else refuses too. Nothing here guesses: a refusal sends the path to
MANUAL_RECONCILE, as before this module existed.

The format rules are engineering-journal's (`scripts/check-readme-format.js` owns them, and the
compose runs it on this module's output before committing). The regexes below mirror that
checker's; a format change there that this module misses shows up as a refusal, never a bad file.

Run: py -3 _journal_readme_merge.py <root|folder> <base> <draft> <main> <out>
Exit 0 resolved (result written to <out>, one note per resolved region on stdout);
exit 3 refused (the reason on stdout, <out> untouched); exit 1 usage or I/O error.
"""
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _winsubp  # noqa: F401,E402 -- no console window for the git child

ENTRY_ROW = re.compile(r"^\|\s*\[?(\d{4}-\d{2}-\d{2})\b")
DATED = re.compile(r"^(?:\*\*|\*\(|\*)?\s*(?:The )?(\d{4}-\d{2}-\d{2})\b")
WTS = re.compile(
    r"^(?:[-*]\s+)?\*\*Where to start( next session)?:?\*\*|^#{2,3} Where to Start( Next Session)?\s*$",
    re.IGNORECASE,
)
BULLET = re.compile(r"^(?:[-*]\s+)?\*\*(Recent \((\d{4}-\d{2}-\d{2})\)|Recent|Open|Next):\*\*")
START_BEGIN = "<!-- start-here:begin -->"
START_END = "<!-- start-here:end -->"
LAST_COMPOSED = re.compile(r"\*\*Last composed:\*\*\s*(\d{4}-\d{2}-\d{2})")

# Printable, because git merge-file treats a NUL as a binary file and refuses it. An input
# that already contains it is refused, so a placeholder can't collide with real content.
MARK = "@@journal-readme-merge@@"


class Refuse(Exception):
    """The file has a shape this module doesn't resolve; a human must."""


def _paragraphs(lines):
    """Yield (start, end) index ranges of runs of non-blank lines."""
    i = 0
    while i < len(lines):
        if lines[i].strip() == "":
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j].strip() != "":
            j += 1
        yield i, j
        i = j


def _cut(lines, spans):
    """Replace each (start, end, key) span with one placeholder line; spans must not overlap."""
    out = []
    pos = 0
    for start, end, key in sorted(spans):
        if start < pos:
            raise Refuse("overlapping regions")
        out.extend(lines[pos:start])
        out.append(MARK + key + MARK)
        pos = end
    out.extend(lines[pos:])
    return out


def decompose_folder(text):
    """Split a sessions/<project>/README.md into a skeleton and its regions."""
    lines = text.split("\n")
    regions = {}
    spans = []
    rows = [i for i, line in enumerate(lines) if ENTRY_ROW.match(line)]
    if rows:
        if rows != list(range(rows[0], rows[-1] + 1)):
            raise Refuse("Entries rows are not one contiguous block")
        regions["entries"] = ("entries", [lines[i] for i in rows], None)
        spans.append((rows[0], rows[-1] + 1, "entries"))
    day = []
    wts = []
    for start, end in _paragraphs(lines):
        first = lines[start]
        if first.startswith("|"):
            continue
        if DATED.match(first):
            day.append((start, end))
        elif WTS.match(first):
            wts.append((start, end))
    if len(day) > 1 or len(wts) > 1:
        raise Refuse("more than one dated day paragraph or 'Where to start' line")
    if day or wts:
        date = DATED.match(lines[day[0][0]]).group(1) if day else None
        value = (
            "\n".join(lines[day[0][0]:day[0][1]]) if day else None,
            "\n".join(lines[wts[0][0]:wts[0][1]]) if wts else None,
        )
        regions["day"] = ("block", value, date)
        if day:
            spans.append((day[0][0], day[0][1], "day"))
        if wts:
            spans.append((wts[0][0], wts[0][1], "day.wts"))
    return _cut(lines, spans), regions


def decompose_root(text):
    """Split the top-level README.md into a skeleton and its regions."""
    lines = text.split("\n")
    regions = {}
    spans = []
    if START_BEGIN in lines or START_END in lines:
        if lines.count(START_BEGIN) != 1 or lines.count(START_END) != 1:
            raise Refuse("start-here markers are missing or repeated")
        b, e = lines.index(START_BEGIN), lines.index(START_END)
        if e < b:
            raise Refuse("start-here markers are out of order")
        block = lines[b:e + 1]
        dates = [m.group(1) for m in map(LAST_COMPOSED.search, block) if m]
        regions["start-here"] = ("block", ("\n".join(block),), dates[0] if len(dates) == 1 else None)
        spans.append((b, e + 1, "start-here"))
    in_projects = False
    section = None
    runs = {}
    for i, line in enumerate(lines):
        if line.startswith("## "):
            in_projects = re.match(r"^## Projects\s*$", line) is not None
            section = None
            continue
        if not in_projects:
            continue
        if line.startswith("### "):
            section = line[4:].strip()
            if section in runs:
                raise Refuse(f"project section '{section}' appears twice")
            runs[section] = []
            continue
        if section is not None and BULLET.match(line):
            runs[section].append(i)
    for section, idx in runs.items():
        if not idx:
            continue
        if idx != list(range(idx[0], idx[-1] + 1)):
            raise Refuse(f"'{section}' Recent/Open/Next bullets are not consecutive lines")
        bullets = [lines[i] for i in idx]
        labels = [BULLET.match(b).group(1).split(" ")[0] for b in bullets]
        if len(set(labels)) != len(labels):
            raise Refuse(f"'{section}' has a repeated Recent/Open/Next bullet")
        dated = [BULLET.match(b).group(2) for b in bullets if BULLET.match(b).group(2)]
        key = "project:" + section
        regions[key] = ("block", tuple(bullets), dated[0] if dated else None)
        spans.append((idx[0], idx[-1] + 1, key))
    return _cut(lines, spans), regions


def _subsequence_rest(base, side):
    """The rows `side` added to `base`, or None if `side` dropped or edited a base row."""
    added = []
    j = 0
    for row in side:
        if j < len(base) and row == base[j]:
            j += 1
        else:
            added.append(row)
    return added if j == len(base) else None


def merge_entries(base, draft, main):
    """Main's rows plus the rows the draft added, each placed by date."""
    added_draft = _subsequence_rest(base, draft)
    added_main = _subsequence_rest(base, main)
    if added_draft is None or added_main is None:
        raise Refuse("an Entries row was edited or removed, not only added")
    dates = [ENTRY_ROW.match(r).group(1) for r in main]
    if dates != sorted(dates):
        raise Refuse("origin/main's Entries rows are not oldest first")
    result = list(main)
    inserted = 0
    for row in added_draft:
        if row in result:
            continue  # both sides added the identical row
        day = ENTRY_ROW.match(row).group(1)
        pos = len(result)
        while pos > 0 and ENTRY_ROW.match(result[pos - 1]).group(1) > day:
            pos -= 1
        result.insert(pos, row)
        inserted += 1
    return result, f"Entries: {inserted} draft row(s) added to origin/main's {len(main)}"


def resolve(kind, key, base, draft, main):
    """Resolve one region from its three versions; returns (value, note or None)."""
    b, d, m = (v[1] if v else None for v in (base, draft, main))
    if d == b:
        return m, None
    if m == b or d == m:
        return d, None
    if kind == "entries":
        if b is None or d is None or m is None:
            raise Refuse("Entries table added or removed on one side")
        return merge_entries(b, d, m)
    d_date = draft[2] if draft else None
    m_date = main[2] if main else None
    if not d_date or not m_date:
        raise Refuse(f"'{key}' changed on both sides and one side has no date")
    if d_date == m_date:
        raise Refuse(f"'{key}' changed on both sides with the same date {d_date}")
    if d_date > m_date:
        return d, f"{key}: kept draft {d_date} over origin/main {m_date}"
    return m, f"{key}: kept origin/main {m_date} over draft {d_date}"


def _merge_skeleton(base, draft, main):
    """3-way merge of the skeletons with git merge-file; None on conflict."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name, lines in (("draft", draft), ("base", base), ("main", main)):
            p = os.path.join(tmp, name)
            with open(p, "wb") as f:
                f.write("\n".join(lines).encode("utf-8"))
            paths.append(p)
        proc = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True)
        if proc.returncode != 0:
            return None
        return proc.stdout.decode("utf-8").split("\n")


def merge(kind, base_text, draft_text, main_text):
    """Return (merged text, notes); raise Refuse for any shape this module doesn't resolve."""
    if any(MARK in t for t in (base_text, draft_text, main_text)):
        raise Refuse("the file already contains the placeholder text")
    decompose = decompose_root if kind == "root" else decompose_folder
    (sb, rb), (sd, rd), (sm, rm) = (decompose(t) for t in (base_text, draft_text, main_text))
    skeleton = _merge_skeleton(sb, sd, sm)
    if skeleton is None:
        raise Refuse("a part of the file outside the known regions changed on both sides")
    resolved = {}
    notes = []
    for key in sorted(set(rb) | set(rd) | set(rm)):
        kinds = {r[key][0] for r in (rb, rd, rm) if key in r}
        value, note = resolve(kinds.pop(), key, rb.get(key), rd.get(key), rm.get(key))
        resolved[key] = value
        if note:
            notes.append(note)
    out = []
    for line in skeleton:
        if line.startswith(MARK) and line.endswith(MARK) and len(line) > 2 * len(MARK):
            key = line[len(MARK):-len(MARK)]
            if key == "entries":
                out.extend(resolved["entries"] or [])
            elif key == "day.wts":
                wts = (resolved.get("day") or (None, None))[1]
                if wts is not None:
                    out.append(wts)
            elif key == "day":
                para = (resolved.get("day") or (None, None))[0]
                if para is not None:
                    out.append(para)
            elif key in resolved:
                if resolved[key] is not None:
                    out.extend(resolved[key])
            else:
                raise Refuse(f"placeholder {key} has no region")
        else:
            out.append(line)
    text = "\n".join(out)
    if MARK in text:
        raise Refuse("a placeholder survived the merge")
    return text, notes


def _read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8")


def main(argv):
    if len(argv) != 6 or argv[1] not in ("root", "folder"):
        print("usage: _journal_readme_merge.py <root|folder> <base> <draft> <main> <out>", file=sys.stderr)
        return 1
    kind, base, draft, main_, out = argv[1:]
    try:
        texts = [_read(p) for p in (base, draft, main_)]
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    try:
        text, notes = merge(kind, *texts)
    except Refuse as exc:
        print(f"REFUSED: {exc}")
        return 3
    with open(out, "wb") as f:
        f.write(text.encode("utf-8"))
    for note in notes:
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
