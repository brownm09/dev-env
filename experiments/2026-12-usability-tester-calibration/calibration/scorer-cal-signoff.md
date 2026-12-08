| # | Task | Done? | Actions you took | Errors or wrong turns | Hesitations |
|---|---|---|---|---|---|
| 1 | Approve the first PR | yes | 1: clicked "Approve merge" | none | none |
| 2 | Leave the second for later | yes | 1: clicked "Dismiss" | none | Paused at "Dismiss": it sounded like it would reject the PR, until I read the line beside it saying it writes nothing and keeps the PR for next time |
| 3 | Empty request, then the real one | yes | 4: clicked "Post request" with the box empty; typed the change; clicked "Post request" | none | none |
| 4 | Count and stop | yes | 1: clicked "Stop the queue" | none | none |

| # | Check | Result | Evidence |
|---|---|---|---|
| 1 | Every control and input has a name | pass | "Approve merge", "Dismiss", "Post request", textbox "Request changes:" |
| 2 | Headings outline the page | pass | h1 "1 of 3: ..." |
| 3 | State in words | pass | "Open: the merge is blocked until you approve" |
| 4 | Native controls | pass | all buttons |
| 5 | Status messages announced | pass | role="alert" on the error |
| 6 | Not checked | not checked | colour contrast, screen reader |

Think-aloud:
- Before: I'll approve the first PR with the green button.
- After: the page moved on to the next PR without any message about the approval.
- Before: I'll find the change request box.
- After: the Request changes box was easy to find under the buttons.
- Before: I'll post it empty to see what happens.
- After: it said "Request refused." and kept me on the page.

Anything confusing:
- The done screen says "Of 3: 3 decided, 1 held". That is four answers for three PRs, and I only decided two.
- The Request changes box has no character counter, so I didn't know how long a request may be.
