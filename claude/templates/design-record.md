# Design record — template

This file is the single definition of the `## Design record` section that each issue a PR closes
carries in its description. Three consumers rely on it:

- The global `claude/CLAUDE.md` Git Workflow rule, which requires the section.
- `claude/scripts/design-record-check.py`, which reports a missing or incomplete section. It reads
  the labels in §3, so a change to them changes the check.
- `/review` (`claude/skills/review/SKILL.md`): Step 2g reads the record against the diff and reports
  drift, and Step 8 builds its Design decisions section from it.

Decision record: [ADR-172](../../docs/adr/172-design-record-on-the-ticket.md).
Available at run time as `~/.claude/templates/design-record.md` (directory symlink).

---

## 1. When to write it

- **After plan approval**, copy the plan's design reasoning into the issue description: the Pass 3
  audit, the alternatives weighed and the tradeoff points stay in `~/.claude/plans/` otherwise,
  where nobody else can read them.
- **Amend it when the design changes**, in the same section: change what changed, and add a line
  `Amended YYYY-MM-DD: <what changed and why>`. `/review` reports a record the diff contradicts.
- **Exempt** an issue whose work makes no design decision (a typo, a dependency bump, a tracking
  issue) with a line `Exempt: <reason>` as the first non-blank line of the section.

## 2. Skeleton

```markdown
## Design record

**Driving attributes:** <the 2-3 qualities the change is mainly about, e.g. usability of the
approval step, reliability of a gate>

**Tradeoff points:**
- <the property or choice>: improves <quality>; degrades <quality>; acceptable because <reason>.

**Alternatives rejected:**
| # | Alternative | Why it lost |
|---|---|---|
| 1 | <alternative> | <reason> |

**Pass 3:** <the plan's audit, the driving attributes in depth, every other dimension in a line
or `N/A — <reason>`>
1. Testing: ...
(dimensions 1-14 of the global `claude/CLAUDE.md` Pass 3)

**Artifacts:** <links to the ADR, mockups, research, experiment pre-registration; `none` when there
are none>
```

Longer records may use `###` headings in place of the bold labels (`### Tradeoff points`), and may
add sections of their own, such as a User experience factors list or a comparison table.

## 3. What the presence check reads

The section is a level-2 heading whose text starts with `Design record` (any case). It runs to the
next level-1 or level-2 heading. Fenced code blocks and HTML comments are ignored, so this file's
skeleton is not a record, and neither is text GitHub doesn't show.

Each element is a **label**: a line that starts, after optional `###`-`######` heading marks, a
list marker (`-`, `*`, `+`, `1.`) and `**`, with one of these words (any case):

| # | Element | Label starts with |
|---|---|---|
| 1 | Driving attributes | `Driving attribute` |
| 2 | Tradeoff points | `Tradeoff` or `Trade-off` |
| 3 | Alternatives rejected | `Alternative`, or a label ending in `compared` (`Forms compared`) |
| 4 | Pass 3 | `Pass 3` |
| 5 | Artifacts | `Artifact` |

| # | Outcome | Condition |
|---|---|---|
| 1 | `complete` | All five labels are present. |
| 2 | `incomplete` | The section has content but lacks at least one label; the check names them. |
| 3 | `empty` | The section has no non-blank line. |
| 4 | `exempt` | The first non-blank line is `Exempt: <reason>`. |
| 5 | `none` | No `## Design record` heading. |

The check sees structure only: a label with nothing useful after it, or a skeleton pasted with its
`<placeholders>` unfilled, reads `complete`. Whether the record is true of the diff is `/review`'s
judgement (Step 2g), and whether its tradeoffs are acceptable is the user's (`/signoff`, ADR-170).
