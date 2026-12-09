"""File the loose downloads sitting in Email_Downloads\\new into the broker trees.

The browser/portal saves everything flat with its own naming. This script puts
each file where the rest of the tooling expects it, refuses to overwrite, and
drops exact duplicates (same SHA-256 already on disk).

    python scripts/import_new_downloads.py            # dry run
    python scripts/import_new_downloads.py --apply    # move the files
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import zipfile
from datetime import date
from pathlib import Path

import pdfplumber

BASE = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads")
NEW = BASE / "new"
DHAN = BASE / "Dhan_Yashima_1108852293"
FIVEPAISA = BASE / "5paisa_HUF_52598262"

AS_ON = re.compile(r"Holding Statement As On (\d{4}-\d{2}-\d{2})", re.I)
PERIOD = re.compile(r"(\d{2}-\d{2}-\d{4})_(\d{2}-\d{2}-\d{4})")


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fy_folder(d: date) -> str:
    return f"FY{d.year}-{str(d.year + 1)[-2:]}" if d.month >= 4 else f"FY{d.year - 1}-{str(d.year)[-2:]}"


def period_end(name: str) -> date | None:
    m = PERIOD.search(name)
    if not m:
        return None
    try:
        return date(int(m.group(2)[-4:]), int(m.group(2)[3:5]), int(m.group(2)[:2]))
    except ValueError:
        return None


def holding_as_on(path: Path) -> date | None:
    try:
        with pdfplumber.open(path, password="AAHHH2655H") as pdf:
            text = "\n".join((p.extract_text() or "") for p in pdf.pages[:1])
    except Exception:
        try:
            with pdfplumber.open(path) as pdf:
                text = "\n".join((p.extract_text() or "") for p in pdf.pages[:1])
        except Exception:
            return None
    m = AS_ON.search(text)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.group(1).split("-"))
    return date(y, mo, d)


def target(path: Path) -> tuple[str, Path] | None:
    name = path.name
    low = name.lower()

    if low.startswith("dhan_") and low.endswith(".csv"):
        clean = re.sub(r" \(\d+\)(?=\.csv$)", "", name, flags=re.I)
        kind = "Funds_Summary" if "funds_summary" in low else (
            "Global_Transactions" if "globaltrans" in low else (
                "Dividend" if "dividend" in low else (
                    "DP_Charges" if "dpcharges" in low else None)))
        if not kind:
            return None
        return f"dhan {kind}", DHAN / "Portal_Exports" / kind / clean

    if "transaction_52598262" in low or "bookedpnl_52598262" in low:
        sub = "PnL" if "bookedpnl" in low else "Transactions"
        return f"5paisa {sub}", FIVEPAISA / sub / name

    if low.startswith("csvtaxreport_") and low.endswith(".zip"):
        end = period_end(name)
        return "5paisa tax report", FIVEPAISA / "Tax_Reports" / (fy_folder(end) if end else "FY2026-27") / name

    if low.startswith("holding_52598262") and low.endswith(".pdf"):
        as_on = holding_as_on(path)
        stem = f"Holding_{as_on.isoformat()}.pdf" if as_on else name
        return f"5paisa holdings (as on {as_on})", FIVEPAISA / "Holdings" / stem

    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not NEW.exists():
        print(f"No staging folder at {NEW}")
        return 1

    files = sorted(f for f in NEW.iterdir() if f.is_file())
    if not files:
        print("Nothing to import.")
        return 0

    existing = {}
    for root in (DHAN, FIVEPAISA):
        for f in root.rglob("*"):
            if f.is_file():
                existing.setdefault(sha(f), f)

    moved, duplicates, unknown = [], [], []
    for f in files:
        dest_row = target(f)
        if not dest_row:
            unknown.append(f.name)
            continue
        label, dest = dest_row
        digest = sha(f)
        if digest in existing:
            duplicates.append((f.name, existing[digest]))
            continue
        existing[digest] = dest  # so a second copy in this batch is caught too

        if dest.exists():
            print(f"  ! exists with different content: {dest.relative_to(BASE)}")
            dest = dest.with_name(f"{dest.stem}_v2{dest.suffix}")
        moved.append((label, f, dest, digest))

    for label, src, dest, _ in moved:
        print(f"[{label}]\n  {src.name}\n    -> {dest.relative_to(BASE)}")
    for src_name, hit in duplicates:
        print(f"[duplicate] {src_name}\n    same as {hit.relative_to(BASE)}")
    for name in unknown:
        print(f"[no rule] {name}")

    if not args.apply:
        print(f"\nDRY RUN: {len(moved)} to move, {len(duplicates)} duplicates, {len(unknown)} unknown.")
        return 0

    for _, src, dest, digest in moved:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        existing[digest] = dest
        if dest.suffix.lower() == ".zip":
            extract = dest.parent / dest.stem
            extract.mkdir(exist_ok=True)
            with zipfile.ZipFile(dest) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    (extract / Path(info.filename).name).write_bytes(zf.read(info))
            print(f"  extracted -> {extract.relative_to(BASE)}")
    for src_name, _ in duplicates:
        (NEW / src_name).unlink()

    print(f"\nDONE: moved {len(moved)}, removed {len(duplicates)} duplicate(s), ignored {len(unknown)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
