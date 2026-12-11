# journal-compose-meta.py verify: TOC-anchor and token-provenance calibration

Gate calibration ([ADR-144](../../docs/adr/144-gate-calibration-pass-3-dimension.md)) for the two
report-only checks added in [dev-env#1574](https://github.com/brownm09/dev-env/issues/1574). This
is a gate's calibration, not an experiment, so it has no tier or verdict. engineering-journal is
private, so only counts are committed here.

```bash
py -3 experiments/2026-12-journal-verify-calibration/calibrate.py --render 10
```

`--render N` also fetches GitHub's rendering of every flagged journal, and of every Nth unflagged
one, and compares the helper's verdicts with the anchors GitHub actually produced. `-v` prints paths
for a local look; don't commit that output.

## Results (engineering-journal `main`, 2026-12-11)

| # | Check | Corpus | Result |
|---|---|---|---|
| 1 | `TOC_ANCHORS` | 639 composed journals with a TOC (861 in all) | 84 flagged (13%), in every month 2026-04 to 2026-12 |
| 2 | `TOC_ANCHORS` against GitHub's rendering | the 84 flagged, plus 55 unflagged (every 10th) | 84/84 flagged really broken; 54/55 unflagged agree (the miss: a file with NUL bytes, which GitHub renders short) |
| 3 | `TOKEN_PROVENANCE` | 2026-10-01 dev-env and career-playbook, as first composed (engineering-journal #273 head) and as repaired (#274) | first composes `missing` (3/3 and 4/4 ids); repairs `ok` |
| 4 | `TOKEN_PROVENANCE` | the 172 project journals dated from 2026-10-20 (this machine's log start), against ANGSTROM-B's log | `missing` 87, `ok` 4, no logged rows 81; `TOKEN_PLACEHOLDER` non-zero on 14 |

Row 4's hits reflect a rule the Section 7a template did not state until this change, so the check
reports and does not fail. Rows 1 and 2 support failing on precision; why it still only reports is
in ADR-082's 2026-12-11 addendum.
