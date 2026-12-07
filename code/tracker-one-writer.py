#!/usr/bin/env python3
"""One writer on the live tracker.

Sources:
  scripts/tracker-api.py — lock, job-and-address match, before-value check
  scripts/day-sync-check.py — tracker lock and end-of-day lock posted to the map worker

Sanitized for publication:
  no tenant id, drive id, workbook id, sign-in account, token cache, or host.
  The private script reads those from the environment and keeps the token cache
  in a mode-600 file. This excerpt is the rule, not the Graph client.

Row moves take the lock. Small cell edits may overlap. Every edit re-finds the
row by job number (column B) and service address (column C) immediately before
writing. A cell that still holds a formula is left alone. The value in the cell
must still equal the expected "before" value, or the write is skipped.
"""

import os
import re
import sys
from pathlib import Path


def norm_job(v):
    """A job number compares equal as an int, a whole-number float, or a numeric string."""
    if isinstance(v, bool):
        return str(v).upper()
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = re.sub(r"\s+", " ", str("" if v is None else v)).strip().upper().replace(",", "")
    if re.fullmatch(r"\d+\.0+", s):
        return s.split(".", 1)[0]
    try:
        f = float(s)
        if f.is_integer():
            return str(int(f))
    except (ValueError, OverflowError):
        pass
    return s


def norm_addr(v):
    return re.sub(r"\s+", " ", str("" if v is None else v)).strip().upper()


def addr_matches(cell, query):
    """Case-insensitive exact, prefix, or contains match on the service address."""
    c, q = norm_addr(cell), norm_addr(query)
    if not q or not c:
        return False
    return c == q or c.startswith(q) or q in c


def match_rows(scan, job, addr):
    """scan is (first_row_number, rows_of_[job, address])."""
    first, bc = scan
    want = norm_job(job)
    return [
        first + i
        for i, row in enumerate(bc)
        if norm_job(row[0] if row else None) == want
        and addr_matches(row[1] if row and len(row) > 1 else None, addr)
    ]


def find_row(scan, job, addr):
    """Re-find immediately before a write. Missing or ambiguous means do not write."""
    hits = match_rows(scan, job, addr)
    if not hits:
        return None, "not found"
    if len(hits) > 1:
        return None, "ambiguous rows"
    return hits[0], "ok"


class WriterLock:
    """Exclusive file lock. The private path comes from PPI_TRACKER_LOCK.

    A second writer exits and waits for Tracker clear. The map worker has a
    second lock (see lock_body) so a row move and a map-day move cannot run
    together.
    """

    def __enter__(self):
        raw = os.environ.get("PPI_TRACKER_LOCK", "").strip()
        if not raw:
            sys.exit("PPI_TRACKER_LOCK is not set")
        path = Path(raw)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.f = path.open("w")
        try:
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("another writer holds the lock; wait for Tracker clear")
        return self

    def __exit__(self, *a):
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def parse_cells(specs):
    """Each spec is COL=NEW:EXPECTED_BEFORE. An empty EXPECTED_BEFORE means the cell must be blank."""
    out = []
    for s in specs:
        col, rest = s.split("=", 1)
        new, _, before = rest.partition(":")
        out.append((col.strip().upper(), new, before))
    return out


def classify_write(current_value, formula, before, allow_formula=False):
    """Copied from the set command in tracker-api.py.

    Returns skip-formula, skip-before, or write. The private command then
    patches that one cell and reads it back. Dry-run is the default; a real
    write requires an explicit apply flag.
    """
    if isinstance(formula, str) and formula.startswith("=") and not allow_formula:
        return "skip-formula"
    if norm_addr(current_value) != norm_addr(before):
        return "skip-before"
    return "write"


def lock_body(trackerlock=None, eodlock=None, by="Routes", minutes=0):
    """JSON body for the map worker's day-sync lock. Copied from day-sync-check.py.

    trackerlock: any bot row move. eodlock: the end-of-day move.
    The private script POSTs this with a bearer token from the environment.
    The host and the token are not in this file.
    on/off strings match the CLI: "on" takes the lock, "off" releases it.
    """
    body = {}
    if eodlock:
        body["eodlock"] = {"on": eodlock == "on", "by": by, "minutes": minutes or 150}
    if trackerlock:
        body["trackerlock"] = {"on": trackerlock == "on", "by": by, "minutes": minutes or 30}
    return body


if __name__ == "__main__":
    print("sample only: tracker one-writer rules, no Graph client")
