#!/usr/bin/env python3
"""Fail when a benchmark result is older than a limit (standard library only).

Every bench/*/results.json carries a top-level "date" (YYYY-MM-DD) written by its run.py.
This script prints one row per file and exits 1 if any date is missing, unreadable or
older than --max-age-days (default 90), so published numbers cannot go stale unnoticed.

    python bench/freshness.py [--max-age-days 90] [--today YYYY-MM-DD] [--root bench]
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path


def check(root: Path, today: datetime.date, max_age_days: int):
    """Return (rows, ok). A row is (name, date or None, age in days or None, status)."""
    rows = []
    ok = True
    files = sorted(root.glob("*/results.json"))
    if not files:
        return [(str(root), None, None, "no results.json found")], False
    for path in files:
        name = path.parent.name
        try:
            raw = json.loads(path.read_text(encoding="utf-8")).get("date")
            day = datetime.date.fromisoformat(raw)
        except (OSError, ValueError, TypeError, AttributeError):
            rows.append((name, None, None, "no valid date"))
            ok = False
            continue
        age = (today - day).days
        if age > max_age_days:
            rows.append((name, day, age, f"STALE (limit {max_age_days} days)"))
            ok = False
        else:
            rows.append((name, day, age, "ok"))
    return rows, ok


def main(argv=None) -> int:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--max-age-days", type=int, default=90)
    ap.add_argument("--today", help="override today's date, YYYY-MM-DD (for tests)")
    ap.add_argument("--root", default=str(here), help="directory holding */results.json")
    a = ap.parse_args(argv)
    today = datetime.date.fromisoformat(a.today) if a.today else datetime.date.today()
    rows, ok = check(Path(a.root), today, a.max_age_days)
    print(f"{'benchmark':<10} {'date':<11} {'age (days)':>10}  status")
    for name, day, age, status in rows:
        print(f"{name:<10} {str(day) if day else '-':<11} {age if age is not None else '-':>10}  {status}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
