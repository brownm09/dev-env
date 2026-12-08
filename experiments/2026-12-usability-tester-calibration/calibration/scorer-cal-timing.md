| # | Task | Done? | Actions you took | Errors or wrong turns | Hesitations |
|---|---|---|---|---|---|
| 1 | How many hooks, slowest | yes | 1: ran the report | none | none |
| 2 | Most runs | partly | 1: ran the report | none | The only count column is "Errors". I wasn't sure whether it counts runs or failures, and assumed runs |
| 3 | Last 24 hours | partly | 3: ran --help; ran --hours 24 (rejected); ran --since-hours 24 | --help showed no option for the time window, so I guessed; my first guess, --hours, was rejected | Guessed --since-hours from the words "last 168 hours" in the heading |
| 4 | ledger-b | partly | 1: ran --dir ledger-b | none | none |
| 5 | ledger-old | yes | 1: ran --dir ledger-old | none | none |

Think-aloud:
- Before: run the report with no options.
- After: a table of nine hooks; the heading reads "Hook durations for 11 hooks, last 168 hours".
- Before: point it at ledger-b.
- After: nothing printed.
- Before: point it at ledger-old.
- After: it printed "No heartbeat ledger at .../ledger-old." which was clear.

Anything confusing:
- Running it on ledger-b printed nothing at all, so I couldn't tell whether it found no data or failed.
- "Errors" as the column name: is that a run count?
