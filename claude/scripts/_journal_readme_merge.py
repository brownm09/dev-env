"""Resolve a README the journal-compose replay could not 3-way-merge (dev-env#1598).

Purpose: journal-compose-replay.sh calls this for README.md and sessions/<project>/README.md when
`git merge-file` conflicts, and it resolves only the collision shapes every compose now produces.

Since engineering-journal#370 the READMEs have a bounded shape (engineering-journal CLAUDE.md,
"README update rule: replace, never stack"), so a compose that lands after another one collides
in the same predictable places:

- a folder README's Entries table, where both sides append a row after the same last row;
- a folder README's day block, which both sides replace: the one dated day paragraph and the
  rest of its section (the "Where to start next session" line with it), plus a heading-form
  "Where to Start" section directly after it;
- the root README's `**Recent (YYYY-MM-DD):**` / `**Open:**` / `**Next:**` bullets for one
  project, and the `<!-- start-here -->` block, which both sides replace.

Each of those regions is cut out of all three versions and replaced by a placeholder line, and
everything left (the skeleton) goes through `git merge-file`. A skeleton conflict means some other
part of the file changed on both sides: that is not a known shape, so the file is refused. Then
each region is resolved: a region only one side changed takes that side; Entries rows are the
union, each row the draft added inserted after the last of main's rows dated on or before it,
unless both sides added a different row for the same day or journal file (the day composed
twice), which refuses; a one-day block both sides replaced keeps the side with the later date,
and equal or missing dates refuse, as does other text in the day's section that only the losing
side changed. Text before the day block in its section refuses too. Anything else refuses too. Nothing here guesses: a refusal sends the path to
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
    r"^(?:[-*]\s+)?\*\*Where to start( next session)?:?\*\*|^#{1,6} Where to Start( Next Session)?\s*$",
    re.IGNORECASE,
)
# A real Markdown heading; a wrapped line that merely starts with `#1177` is not one.
HEADING = re.compile(r"^#{1,6}\s")
BULLET = re.compile(r"^(?:[-*]\s+)?\*\*(Recent \((\d{4}-\d{2}-\d{2})\)|Recent|Open|Next):\*\*")
# Any other bold-labelled field line in a project section (`**Repo:**`, `**Journal:**`).
FIELD = re.compile(r"^(?:[-*]\s+)?\*\*[^*\n]+:\*\*")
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
        regions["entries"] = (tuple(lines[i] for i in rows), None)
        spans.append((rows[0], rows[-1] + 1, "entries"))
    paragraphs = [(s, e) for s, e in _paragraphs(lines) if not lines[s].startswith("|")]
    day = [s for s, _ in paragraphs if DATED.match(lines[s])]
    wts_at = [i for i, line in enumerate(lines) if WTS.match(line)]
    if len(day) > 1 or len(wts_at) > 1:
        raise Refuse("more than one dated day paragraph or 'Where to start' line")
    # The day block is ONE region running to the end of its section (the next heading or
    # table), so every paragraph a compose writes there moves with the side whose date wins;
    # text left in the skeleton would merge line by line beside the other side's block
    # (dev-env#1598 review). A heading-form "Where to start" section directly after it joins it.
    span = None
    if day:
        _require_section_start(lines, day[0], "dated day paragraph")
        span = (day[0], _section_end(lines, day[0]))
    if wts_at:
        w = wts_at[0]
        if span and span[0] < w < span[1]:
            pass  # paragraph form, inside the day's section
        elif span and HEADING.match(lines[w]) and w >= span[1] \
                and not any(lines[i].strip() for i in range(span[1], w)):
            span = (span[0], _section_end(lines, w))
        elif not span:
            if not HEADING.match(lines[w]):
                _require_section_start(lines, w, "'Where to start' line")
            span = (w, _section_end(lines, w))
        else:
            raise Refuse("'Where to start' is not in or directly after the dated day's section")
    if span:
        date = DATED.match(lines[day[0]]).group(1) if day else None
        regions["day"] = (tuple(lines[span[0]:span[1]]), date)
        spans.append((span[0], span[1], "day"))
    return _cut(lines, spans), regions


def _section_end(lines, start):
    """End of the block starting at `start`: the next heading or table line, less blank lines."""
    end = start + 1
    while end < len(lines) and not (HEADING.match(lines[end]) or lines[end].startswith("|")):
        end += 1
    while end > start + 1 and lines[end - 1].strip() == "":
        end -= 1
    return end


def _require_section_start(lines, start, what):
    """Refuse when text sits between the block at `start` and its section's heading."""
    i = start - 1
    while i >= 0 and not HEADING.match(lines[i]):
        if lines[i].strip():
            raise Refuse(f"text before the {what} in its section")
        i -= 1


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
        regions["start-here"] = (tuple(block), dates[0] if len(dates) == 1 else None)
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
        after = lines[idx[-1] + 1] if idx[-1] + 1 < len(lines) else ""
        if after.strip() and not FIELD.match(after):
            # A continuation line or sub-item would stay in the skeleton and could be kept
            # from the other side than the bullets it belongs to.
            raise Refuse(f"'{section}' Recent/Open/Next bullets continue onto another line")
        bullets = [lines[i] for i in idx]
        labels = [BULLET.match(b).group(1).split(" ")[0] for b in bullets]
        if len(set(labels)) != len(labels):
            raise Refuse(f"'{section}' has a repeated Recent/Open/Next bullet")
        dated = [BULLET.match(b).group(2) for b in bullets if BULLET.match(b).group(2)]
        key = "project:" + section
        regions[key] = (tuple(bullets), dated[0] if dated else None)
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


def _row_key(row):
    """(date, linked journal file or None) of an Entries row."""
    link = re.search(r"\]\(([^)]+)\)", row)
    return ENTRY_ROW.match(row).group(1), link.group(1) if link else None


def merge_entries(base, draft, main):
    """Main's rows plus the rows the draft added, each placed by date."""
    added_draft = _subsequence_rest(base, draft)
    added_main = _subsequence_rest(base, main)
    if added_draft is None or added_main is None:
        raise Refuse("an Entries row was edited or removed, not only added")
    dates = [ENTRY_ROW.match(r).group(1) for r in main]
    if dates != sorted(dates):
        raise Refuse("origin/main's Entries rows are not oldest first")
    for row in added_draft:
        for other in added_main:
            if row != other and (_row_key(row)[0] == _row_key(other)[0]
                                 or _row_key(row)[1] and _row_key(row)[1] == _row_key(other)[1]):
                # Two composes of the same day: keeping both rows would list it twice.
                raise Refuse(f"both sides added a different Entries row for {_row_key(row)[0]}")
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


DROPPED_MAX = 300  # characters of dropped text a note quotes; a PR-body line stays readable


def _dropped(lines, side):
    """The discarded block as one line, so the compose PR body shows what was dropped."""
    text = " / ".join(line.strip() for line in lines if line.strip())
    if len(text) > DROPPED_MAX:
        # The draft branch is deleted after the replay, so point at a commit that survives.
        where = ("the pre-compose draft tip the PR body names" if side == "the draft"
                 else "the origin/main commit the compose branch starts from")
        text = text[:DROPPED_MAX] + f"... (cut; the full block is in {where})"
    return text


def _day_extras(lines):
    """A day region's paragraphs other than the dated one and its 'Where to start'."""
    lines = list(lines)
    extras = []
    body = False
    for s, e in _paragraphs(lines):
        if body:
            body = False  # heading form: its one body paragraph is the "Where to start" text
            continue
        if HEADING.match(lines[s]) and WTS.match(lines[s]):
            body = True
            continue
        if not (DATED.match(lines[s]) or WTS.match(lines[s])):
            extras.append(tuple(lines[s:e]))
    # The fixed progress-history pointer may sit in another paragraph with no blank line.
    extras.append(tuple(line for line in lines if "progress-history.md" in line))
    return extras


def resolve(key, base, draft, main):
    """Resolve one region from its three (lines, date) versions; returns (lines, note or None)."""
    b, d, m = (v[0] if v else None for v in (base, draft, main))
    if d == b:
        return m, None
    if m == b or d == m:
        return d, None
    if key == "entries":
        if b is None or d is None or m is None:
            raise Refuse("Entries table added or removed on one side")
        return merge_entries(b, d, m)
    d_date = draft[1] if draft else None
    m_date = main[1] if main else None
    if not d_date or not m_date:
        raise Refuse(f"'{key}' changed on both sides and one side has no date")
    if d_date == m_date:
        raise Refuse(f"'{key}' changed on both sides with the same date {d_date}")
    if key == "day":
        # The section's other text (the progress-history pointer, an extra paragraph) isn't
        # dated: a change to it on the losing side would vanish behind the winner's copy.
        loser, winner, name = (m, d, "origin/main") if d_date > m_date else (d, m, "the draft")
        if _day_extras(loser) not in (_day_extras(b or ()), _day_extras(winner)):
            raise Refuse(f"'day': {name} changed text in the day's section besides its dated "
                         "paragraph and 'Where to start', and it would be dropped")
    if d_date > m_date:
        return d, (f"{key}: kept draft {d_date} over origin/main {m_date}; "
                   f"dropped: {_dropped(m, 'origin/main')}")
    return m, f"{key}: kept origin/main {m_date} over draft {d_date}; dropped: {_dropped(d, 'the draft')}"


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
        # merge-file exits with the conflict count (capped at 127), or negative (255 here) on
        # an error, which must not be reported as a conflict.
        if 1 <= proc.returncode <= 127:
            return None
        if proc.returncode != 0:
            raise RuntimeError(f"git merge-file failed ({proc.returncode}): "
                               f"{proc.stderr.decode('utf-8', 'replace').strip()}")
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
        value, note = resolve(key, rb.get(key), rd.get(key), rm.get(key))
        resolved[key] = value
        if note:
            notes.append(note)
    # Each region must land in exactly one placeholder. When base lacks a region and both
    # sides add it at different lines, merge-file keeps both placeholders (the region would
    # be written twice); when the side that wins a region's date had it and the skeleton
    # dropped its placeholder, it would be lost. Either is a shape this module doesn't know.
    keys = [line[len(MARK):-len(MARK)] for line in skeleton
            if line.startswith(MARK) and line.endswith(MARK)]
    for key in set(keys) | {k for k, v in resolved.items() if v is not None}:
        if keys.count(key) != (resolved.get(key) is not None):
            raise Refuse(f"'{key}' would be written {keys.count(key)} times, not once")
    out = []
    for line in skeleton:
        if line.startswith(MARK) and line.endswith(MARK):
            out.extend(resolved[line[len(MARK):-len(MARK)]])
        else:
            out.append(line)
    return "\n".join(out), notes


def _read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8")


def main(argv):
    # The replay reads these lines through a pipe: UTF-8 and LF on every platform, never the
    # cp1252 console default or a CRLF that would land inside a README_NOTE line.
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stderr.reconfigure(encoding="utf-8", newline="\n")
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
    except (OSError, RuntimeError) as exc:  # git missing or merge-file failing: not a refusal
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    with open(out, "wb") as f:
        f.write(text.encode("utf-8"))
    for note in notes:
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
