"""Check which broker documents are present vs missing, per account and folder.

Prints, for each folder, the newest dated file and every weekday in the window
that has no file. Run after a download to confirm nothing is still pending.

    python scripts/verify_broker_docs.py --since 2026-11-18
"""
from __future__ import annotations

import argparse
import re
from datetime import date, timedelta
from pathlib import Path

BASE = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads")
ACCOUNTS = {
    "Dhan (1108852293)": BASE / "Dhan_Yashima_1108852293",
    "5paisa HUF (52598262)": BASE / "5paisa_HUF_52598262",
}
DATE_PATTERNS = [
    re.compile(r"(20\d{2})-(\d{2})-(\d{2})"),
    re.compile(r"(20\d{2})(\d{2})(\d{2})"),
    re.compile(r"(\d{2})-(\d{2})-(20\d{2})"),
]


def file_date(name: str) -> date | None:
    """Latest date in a filename.

    Period exports carry two dates (from/to); the *to* date is the coverage
    date, so take the maximum rather than the first match.
    """
    found: list[date] = []
    for i, pat in enumerate(DATE_PATTERNS):
        for m in pat.finditer(name):
            groups = m.groups()
            try:
                if i == 2:
                    found.append(date(int(groups[2]), int(groups[1]), int(groups[0])))
                else:
                    found.append(date(int(groups[0]), int(groups[1]), int(groups[2])))
            except ValueError:
                continue
    return max(found) if found else None


def is_trading_day(d: date) -> bool:
    return d.weekday() < 5


def report(label: str, root: Path, since: date, until: date) -> list[str]:
    lines = [f"\n===== {label} ====="]
    if not root.exists():
        return lines + [f"  MISSING ROOT {root}"]

    for folder in sorted(p for p in root.rglob("*") if p.is_dir()):
        files = [f for f in folder.iterdir() if f.is_file()]
        if not files:
            continue
        dated = {}
        for f in files:
            d = file_date(f.name)
            if d:
                dated.setdefault(d, []).append(f.name)
        if not dated:
            lines.append(f"  {folder.relative_to(root)}: {len(files)} file(s), no dates in names")
            continue
        newest = max(dated)
        in_window = sorted(d for d in dated if since <= d <= until)
        gaps = [d for d in (since + timedelta(n) for n in range((until - since).days + 1))
                if is_trading_day(d) and d not in dated]
        lines.append(
            f"  {folder.relative_to(root)}: {len(files)} file(s), newest={newest}, "
            f"in-window={len(in_window)}, weekday-gaps={len(gaps)}"
        )
        if gaps and len(gaps) <= 12:
            lines.append(f"      gaps: {', '.join(d.isoformat() for d in gaps)}")
        elif gaps:
            lines.append(f"      gaps: {gaps[0]} ... {gaps[-1]} ({len(gaps)} days)")
    return lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-11-18")
    ap.add_argument("--until", default=date.today().isoformat())
    args = ap.parse_args()
    since = date.fromisoformat(args.since)
    until = date.fromisoformat(args.until)

    print(f"Window: {since} -> {until} (weekdays counted as expected)")
    for label, root in ACCOUNTS.items():
        for line in report(label, root, since, until):
            print(line)


if __name__ == "__main__":
    main()
