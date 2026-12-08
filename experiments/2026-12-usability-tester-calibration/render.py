#!/usr/bin/env python3
"""Fill the frozen prompts in prompts.md and write the result to a file. Fills placeholders only;
the prompt text is prompts.md's, verbatim.

    py -3 render.py tester  <ui> <url-or-dir> <out>
    py -3 render.py scorer  <ui> <report-file> <out>
    py -3 render.py checker <ui> <dir> <report-file> <out>

For `tester` with ui `hookmsg`, <url-or-dir> is the folder holding message.txt.
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from corpus import DEFECTS  # noqa: E402

REPO = HERE.parents[1].as_posix()
SECTIONS = {"tester": {"signoff": 1, "timing": 2, "hookmsg": 3}, "scorer": 4, "checker": 5}
UI_NAME = {
    "signoff": "a web page for signing off pull requests one after another, run on demo data",
    "timing": "a command-line report of how long each Claude Code hook takes",
    "hookmsg": "a message a Claude Code hook shows a session when it blocks the session's git command",
}


def block(n):
    text = (HERE / "prompts.md").read_text(encoding="utf-8")
    sec = re.search(rf"^## {n}\. .*?(?=^## |\Z)", text, re.S | re.M).group(0)
    return re.search(r"```text\n(.*?)\n```", sec, re.S).group(1)


def source(ui, d):
    if ui == "signoff":
        return (f"{d}/signoff_queue.py (the page) and {REPO}/claude/scripts/tests/test_signoff_queue.py "
                "(its demo fixture: demo(), DEMO_HTML, readout())")
    if ui == "timing":
        return (f"{d}/hook-timing-report.py, and the folders {d}/ledger and {d}/ledger-b "
                f"(and whether {d}/ledger-old exists)")
    return "the message text, given here:\n<<<\n" + Path(d, "message.txt").read_text(encoding="utf-8") + "\n>>>"


def main(argv):
    kind, ui = argv[0], argv[1]
    if kind == "tester":
        p = block(SECTIONS["tester"][ui])
        if ui == "hookmsg":
            p = p.replace("{message}", Path(argv[2], "message.txt").read_text(encoding="utf-8"))
        p = p.replace("{url}", argv[2]).replace("{dir}", argv[2])
        out = argv[3]
    elif kind == "scorer":
        cands = "\n".join(f"- {d['id']}: {d['problem']}" for d in DEFECTS if d["ui"] == ui)
        p = (block(SECTIONS["scorer"]).replace("{ui_name}", UI_NAME[ui]).replace("{candidates}", cands)
             .replace("{report}", Path(argv[2]).read_text(encoding="utf-8").strip()))
        out = argv[3]
    else:
        p = (block(SECTIONS["checker"]).replace("{ui_name}", UI_NAME[ui]).replace("{source}", source(ui, argv[2]))
             .replace("{report}", Path(argv[3]).read_text(encoding="utf-8").strip()))
        out = argv[4]
    Path(out).write_text(p + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
