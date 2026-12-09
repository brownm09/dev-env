#!/usr/bin/env python3
"""Running "Nth-plus consecutive tracked compose day" count for dev-env#1119 (dev-env#1438).

Purpose: A git-tracked counter file in the engineering-journal repo is the source of truth for the
ordinal /journal-compose Step 6.7 writes into README bullets, so a Step 10.5 recovery reads the
number back instead of re-deriving it from prior prose.

File format (``dev-env-1119-count.txt``)::

    base <N>
    YYYY-MM-DD

``base`` is the number of compose days counted before the first date. Each following line is one
compose day that confirmed an occurrence, sorted. No comments: any other line is an error.

The count for a date is ``base`` plus its position among the dates. It depends only on the file's
content, so after a draft branch is rebuilt on a fresh ``origin/main`` (take main's file, then run
``record`` again) the number is right with no hand counting, and ``record`` is idempotent.

    journal-1119-count.py record <file> <YYYY-MM-DD> [--base N]   add the date, print the count
    journal-1119-count.py show   <file> <YYYY-MM-DD>              read a recorded date's count

Prints ``COUNT=<n>`` and ``ORDINAL=<twenty-eighth-plus>``. Exit 0 ok, 1 usage or file error.
"""
import datetime
import os
import sys

_ONES = ["", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth",
         "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth",
         "seventeenth", "eighteenth", "nineteenth"]
_TENS = {2: "twenty", 3: "thirty", 4: "forty", 5: "fifty", 6: "sixty", 7: "seventy", 8: "eighty",
         9: "ninety"}
_TENS_ORD = {2: "twentieth", 3: "thirtieth", 4: "fortieth", 5: "fiftieth", 6: "sixtieth",
             7: "seventieth", 8: "eightieth", 9: "ninetieth"}


def ordinal_word(n):
    """1 -> 'first', 28 -> 'twenty-eighth' (1..99)."""
    if not 1 <= n <= 99:
        raise ValueError("count out of range 1..99: %d" % n)
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS_ORD[tens] if ones == 0 else "%s-%s" % (_TENS[tens], _ONES[ones])


def parse(text):
    """Return (base, sorted date list); ValueError on any malformed line."""
    base, dates = None, []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("base "):
            base = int(line[5:])
        else:
            dates.append(datetime.date.fromisoformat(line).isoformat())
    if base is None or base < 0:
        raise ValueError("missing or negative 'base N' line")
    return base, sorted(set(dates))


def render(base, dates):
    return "base %d\n%s" % (base, "".join(d + "\n" for d in dates))


def count_for(base, dates, date):
    return base + dates.index(date) + 1


def main(argv):
    args = list(argv[1:])
    base_arg = None
    if "--base" in args:
        i = args.index("--base")
        try:
            base_arg = int(args[i + 1])
        except (IndexError, ValueError):
            print("--base needs an integer", file=sys.stderr)
            return 1
        del args[i:i + 2]
    if len(args) != 3 or args[0] not in ("record", "show"):
        print(__doc__, file=sys.stderr)
        return 1
    cmd, path, date = args
    try:
        date = datetime.date.fromisoformat(date).isoformat()
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                base, dates = parse(fh.read())
        elif cmd == "record" and base_arg is not None:
            base, dates = base_arg, []
        else:
            print("no counter file %s (record needs --base N to create it)" % path, file=sys.stderr)
            return 1
        if cmd == "record" and date not in dates:
            dates = sorted(dates + [date])
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(render(base, dates))
        if date not in dates:
            print("%s is not recorded in %s" % (date, path), file=sys.stderr)
            return 1
        n = count_for(base, dates, date)
        print("COUNT=%d" % n)
        print("ORDINAL=%s-plus" % ordinal_word(n))
    except (ValueError, OSError) as exc:
        print("journal-1119-count: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
