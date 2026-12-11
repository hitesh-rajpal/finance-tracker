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

DHAN_PASSWORD = "HVXPR6879F"
NOTE_DATE = re.compile(r"Contract Date\s*:\s*(\d{2})-(\d{2})-(\d{4})")
SOA_PERIOD = re.compile(
    r"Statement of Accounts?\s*-\s*Funds for the period\s*"
    r"(\d{2}/\d{2}/\d{4})\s*To\s*(\d{2}/\d{2}/\d{4})", re.I)
LEDGER_PERIOD = re.compile(
    r"Trading ledger\)?\s*from\s*(\d{4}-\d{2}-\d{2})\s*To\s*(\d{4}-\d{2}-\d{2})",
    re.I | re.S)
CONTRACT_DIRS = {"Contract_Notes"}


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


def pdf_text(path: Path, pages: int = 2) -> str:
    for pwd in (DHAN_PASSWORD, ""):
        try:
            with pdfplumber.open(path, password=pwd) as pdf:
                return "\n".join((p.extract_text() or "") for p in pdf.pages[:pages])
        except Exception:
            continue
    return ""


def dhan_pdf_target(path: Path) -> tuple[str, Path] | None:
    """Name a Dhan statement saved from the website by what is printed inside it."""
    text = pdf_text(path)
    if not text:
        return None

    m = NOTE_DATE.search(text)
    if m and "CONTRACT NOTE" in text.upper():
        d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        return ("dhan contract note",
                DHAN / "Contract_Notes" / fy_folder(d) / f"ContractNote_{d.isoformat()}.pdf")

    m = SOA_PERIOD.search(text.replace("\n", " "))
    if m:
        start, end = (date(int(v[-4:]), int(v[3:5]), int(v[:2])) for v in m.groups())
        return ("dhan funds SOA",
                DHAN / "Funds_Statements" / fy_folder(end) / f"Funds_SOA_{start.isoformat()}_to_{end.isoformat()}.pdf")

    m = LEDGER_PERIOD.search(text.replace("\n", " "))
    if m:
        end = date.fromisoformat(m.group(2))
        return ("dhan monthly ledger",
                DHAN / "Ledger" / f"Monthly_Ledger_{end.isoformat()}.pdf")
    return None


def target(path: Path) -> tuple[str, Path] | None:
    name = path.name
    low = name.lower()

    # Dhan positions CSV from browser download
    if low.startswith("positions_") and low.endswith(".csv"):
        return "dhan positions csv", DHAN / "Position_MTM" / name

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

    if low.endswith(".pdf"):
        return dhan_pdf_target(path)

    return None


def parse_dhan_positions_csv(path: Path) -> list[dict]:
    """Parse Dhan positions CSV and convert to position MTM format."""
    import pandas as pd
    try:
        df = pd.read_csv(path)
    except Exception as e:
        print(f"  Failed to read CSV: {e}")
        return []

    # Normalize column names
    df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]

    # Expected columns (Dhan web export format)
    # symbol, qty, avg_price, current_price, pnl, product_type, exchange, etc.
    col_map = {
        "symbol": ["symbol", "scrip", "instrument"],
        "qty": ["qty", "quantity", "net_qty", "net_quantity"],
        "avg_price": ["avg_price", "average_price", "buy_avg_price", "avg_buy_price"],
        "current_price": ["current_price", "ltp", "last_price", "market_price"],
        "side": ["side", "position_type", "type"],  # LONG/SHORT
        "product": ["product", "product_type", "segment"],
        "exchange": ["exchange", "exch"],
    }

    def find_col(possible: list[str]) -> str | None:
        for c in possible:
            if c in df.columns:
                return c
        return None

    cols = {k: find_col(v) for k, v in col_map.items()}
    if not cols["symbol"] or not cols["qty"]:
        print(f"  CSV missing required columns. Found: {list(df.columns)}")
        return []

    out = []
    for _, row in df.iterrows():
        symbol = str(row[cols["symbol"]]).strip()
        if not symbol or symbol.lower() == "nan":
            continue
        try:
            qty = float(row[cols["qty"]])
        except (ValueError, TypeError):
            continue
        if qty == 0:
            continue

        # Determine side
        side = "LONG"
        if cols["side"] and pd.notna(row[cols["side"]]):
            side_val = str(row[cols["side"]]).strip().upper()
            if side_val in ("SHORT", "SELL", "S"):
                side = "SHORT"

        # Get prices
        avg_price = 0.0
        if cols["avg_price"] and pd.notna(row[cols["avg_price"]]):
            try:
                avg_price = float(row[cols["avg_price"]])
            except (ValueError, TypeError):
                pass

        current_price = 0.0
        if cols["current_price"] and pd.notna(row[cols["current_price"]]):
            try:
                current_price = float(row[cols["current_price"]])
            except (ValueError, TypeError):
                pass

        # Lot size heuristic
        lot_size = 75
        if "BANKNIFTY" in symbol.upper():
            lot_size = 25
        elif "FINNIFTY" in symbol.upper():
            lot_size = 40
        elif "NIFTY" in symbol.upper() and ("CE" in symbol.upper() or "PE" in symbol.upper()):
            lot_size = 75
        # Stock options vary, default 75

        out.append({
            "trade_date": date.today().isoformat(),
            "contract": symbol,
            "side": side,
            "qty": abs(qty),
            "avg_price": avg_price,
            "close_price": current_price,
            "lot_size": lot_size,
            "exchange": str(row[cols["exchange"]]).strip().upper() if cols["exchange"] and pd.notna(row[cols["exchange"]]) else "NSE",
            "notes": f"Imported from {path.name}",
        })
    return out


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
    conflicts: list[tuple[str, Path]] = []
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

        if dest.exists() and dest.parent.name in CONTRACT_DIRS:
            # A "ContractNote_<date>_v2.pdf" would be picked up by the P&L builder
            # as a second note for the same day, so never mint one: keep the
            # original and flag it.
            conflicts.append((f.name, dest))
            continue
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
    for src_name, dest in conflicts:
        print(f"[conflict] {src_name}\n    {dest.relative_to(BASE)} already exists with different content")

    if not args.apply:
        print(f"\nDRY RUN: {len(moved)} to move, {len(duplicates)} duplicates, "
              f"{len(unknown)} unknown, {len(conflicts)} conflicts.")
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

        # If it's a Dhan positions CSV, parse and save to Position_MTM store
        if "positions" in dest.name.lower() and dest.suffix.lower() == ".csv":
            print(f"  parsing positions CSV...")
            positions = parse_dhan_positions_csv(dest)
            if positions:
                from dhan_position_mtm import PositionMTM
                mtm = PositionMTM()
                for pos in positions:
                    mtm.add_from_dict(pos)
                print(f"  saved {len(positions)} positions to MTM store")
            else:
                print(f"  no valid positions found in CSV")
    for src_name, _ in duplicates:
        (NEW / src_name).unlink()

    print(f"\nDONE: moved {len(moved)}, removed {len(duplicates)} duplicate(s), "
          f"ignored {len(unknown)} unknown, {len(conflicts)} conflict(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
