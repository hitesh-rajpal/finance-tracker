"""Day-wise Dhan contract-note summary: MTM P&L, levies, and RMS square-offs.

Dhan marks trades executed by its risk-management system with a '*' in the
trade-annexure Remark column (note 7 on every contract note). Those are the
auto square-offs.

    python scripts/dhan_daily_pnl.py --since 2026-10-01 --until 2026-11-30
    python scripts/dhan_daily_pnl.py --since 2026-10-01 --until 2026-11-30 --excel out.xlsx
"""
from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import pdfplumber

CN_DIR = Path(
    r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads"
    r"\Dhan_Yashima_1108852293\Contract_Notes\FY2026-27"
)
PASSWORD = "HVXPR6879F"

DATE_RE = re.compile(r"Contract Date\s*:\s*(\d{2})-(\d{2})-(\d{4})")
NUM_RE = re.compile(r"-?\d[\d,]*\.\d{2}")
EXPIRY_RE = re.compile(r"(\d{1,2})([A-Za-z]{3})(\d{4})")


def num(value: str | None) -> float:
    if value is None:
        return 0.0
    text = str(value).replace(",", "").strip()
    if text in {"", "-", "nan"}:
        return 0.0
    try:
        return float(text)
    except ValueError:
        return 0.0


@dataclass
class NoteDay:
    trade_date: date
    contract_no: str = ""
    mtm: float = 0.0
    levies: float = 0.0
    settlement: float = 0.0
    buy_value: float = 0.0
    sell_value: float = 0.0
    legs: int = 0
    contracts: set[str] = field(default_factory=set)
    trades: list[dict] = field(default_factory=list)
    rms: list[dict] = field(default_factory=list)
    expiring: list[dict] = field(default_factory=list)
    open_rows: int = 0
    pay_in: float = 0.0
    fut_mtm: float = 0.0
    opt_premium: float = 0.0


def parse_note(path: Path) -> NoteDay | None:
    with pdfplumber.open(path, password=PASSWORD) as pdf:
        text = "\n".join((p.extract_text() or "") for p in pdf.pages)
        tables_by_page = [table for page in pdf.pages for table in page.extract_tables()]
    tables = [row for table in tables_by_page for row in table]

    m = DATE_RE.search(text)
    if not m:
        return None
    d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    day = NoteDay(trade_date=d)
    cm = re.search(r"Contract Note No:\s*(\d+)", text)
    day.contract_no = cm.group(1) if cm else ""

    tables_rows: list[list[str]] = []
    for row in tables:
        if not row or len(row) < 9:
            continue
        cells = [(c or "").strip() for c in row]
        tables_rows.append(cells)
        code = cells[1].replace("\n", "")
        if code in {"B", "S", "BF", "CF"}:
            desc = cells[0].replace("\n", " ")
            qty = num(cells[2])
            net = num(cells[8])
            day.mtm += net
            if desc.upper().startswith("OPT"):
                day.opt_premium += net
            else:
                day.fut_mtm += net
            if code == "BF" and abs(qty) > 0:
                day.open_rows += 1
            if code in {"B", "S"}:
                day.legs += 1
                day.contracts.add(desc)
                value = abs(qty * num(cells[4]))
                if code == "B":
                    day.buy_value += value
                else:
                    day.sell_value += value
            continue

        if cells[0] == "Order Number" or not re.fullmatch(r"\d{10,}", cells[0]):
            continue
        desc = cells[4].replace("\n", " ")
        side = cells[5]
        qty = num(cells[6])
        price = num(cells[7])
        amount = num(cells[9])
        remark = cells[10] if len(cells) > 10 else ""
        trade = {
            "date": d.isoformat(),
            "contract": desc,
            "time": cells[3],
            "order_time": cells[1],
            "side": "BUY" if side.upper().startswith("B") else "SELL",
            "qty": qty,
            "price": price,
            "amount": amount,
            "remark": remark,
        }
        day.trades.append(trade)
        if "*" in remark:
            day.rms.append(trade)

    # Expiry-day settlement: any position left open at the close of a contract
    # that expires that day is squared off by the exchange, not by a trade.
    per_contract: dict[str, dict] = {}
    for cells in tables_rows:
        code = cells[1].replace("\n", "")
        if code not in {"B", "S", "BF", "CF"}:
            continue
        desc = cells[0].replace("\n", " ")
        qty = num(cells[2])
        per_contract.setdefault(desc, {"qty": 0.0, "net": 0.0, "close": 0.0})
        per_contract[desc]["qty"] += qty
        per_contract[desc]["net"] += num(cells[8])
        per_contract[desc]["close"] = num(cells[7])

    for desc, info in per_contract.items():
        em = EXPIRY_RE.search(desc)
        if not em:
            continue
        try:
            expiry = datetime.strptime(f"{em.group(1)} {em.group(2)} {em.group(3)}", "%d %b %Y").date()
        except ValueError:
            continue
        if expiry == d and abs(info["qty"]) > 1e-9:
            day.expiring.append({
                "date": d.isoformat(),
                "contract": desc,
                "open_qty": info["qty"],
                "close_rate": info["close"],
            })

    # Levies and settlement live in the obligation table
    # (Description | NCLCM | NCLFO | Total). Dhan splits that table over two
    # pages, so the second page arrives without a header row - classify each
    # row on its own label instead of relying on the header.
    for rows in tables_by_page:
        for row in rows or []:
            cells = [str(c or "").strip() for c in row]
            if not cells or not cells[0]:
                continue
            label = cells[0].lower()
            total = cells[-1]
            amounts = re.findall(r"([\d,]+\.\d{2})", total)
            if not amounts:
                continue
            value = num(amounts[-1])
            credit = "cr" in total.lower()
            if label.startswith("net amount"):
                day.settlement = value * (-1 if credit else 1)
            elif label.startswith("pay in"):
                day.pay_in = value * (-1 if credit else 1)
            elif ("taxable value" in label or label.startswith("igst")
                  or label.startswith("cgst") or label.startswith("sgst")
                  or "stamp duty" in label or "securities transactions tax" in label):
                day.levies += -value if credit else value

    return day


def build(since: date, until: date) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    days: list[NoteDay] = []
    for path in sorted(CN_DIR.glob("ContractNote_*.pdf")):
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", path.name)
        if not m:
            continue
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        if not (since <= d <= until):
            continue
        note = parse_note(path)
        if note:
            days.append(note)

    days.sort(key=lambda x: x.trade_date)
    rows, trades, rms, expiring = [], [], [], []
    running = 0.0
    for day in days:
        running += day.mtm
        rows.append({
            "date": day.trade_date,
            "contract_no": day.contract_no,
            "legs": day.legs,
            "contracts": len(day.contracts),
            "buy_value": round(day.buy_value, 2),
            "sell_value": round(day.sell_value, 2),
            "mtm_pnl": round(day.mtm, 2),
            "fut_mtm": round(day.fut_mtm, 2),
            "opt_premium": round(day.opt_premium, 2),
            "pay_in": round(day.pay_in, 2),
            "levies": round(day.levies, 2),
            "net": round(day.mtm - day.levies, 2),
            "cum_mtm": round(running, 2),
            "carried_rows": day.open_rows,
            "rms_count": len(day.rms),
            "expiries": len(day.expiring),
        })
        trades.extend(day.trades)
        rms.extend(day.rms)
        expiring.extend(day.expiring)

    return (
        pd.DataFrame(rows),
        pd.DataFrame(trades),
        pd.DataFrame(rms),
        pd.DataFrame(expiring),
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-10-01")
    ap.add_argument("--until", default="2026-11-30")
    ap.add_argument("--excel", default=None)
    args = ap.parse_args()
    since = date.fromisoformat(args.since)
    until = date.fromisoformat(args.until)

    summary, trades, rms, expiring = build(since, until)
    if summary.empty:
        print("No contract notes in range.")
        return 1

    print(f"Window {since} .. {until} | notes={len(summary)} | legs={int(summary['legs'].sum())}")
    print(f"MTM P&L total {summary['mtm_pnl'].sum():,.2f} (futures {summary['fut_mtm'].sum():,.2f} "
          f"+ option premium {summary['opt_premium'].sum():,.2f}) | levies {summary['levies'].sum():,.2f} "
          f"| net {summary['net'].sum():,.2f}")
    print()
    header = f"{'date':<11} {'legs':>4} {'ctr':>3} {'fut MTM':>13} {'opt prem':>13} {'day total':>13} {'levies':>9} {'net':>13} {'cum':>12} {'EXP':>3}"
    print(header)
    print("-" * len(header))
    for r in summary.itertuples():
        print(f"{r.date} {r.legs:>4} {r.contracts:>3} {r.fut_mtm:>13,.2f} {r.opt_premium:>13,.2f} "
              f"{r.mtm_pnl:>13,.2f} {r.levies:>9,.2f} {r.net:>13,.2f} {r.cum_mtm:>12,.2f} {r.expiries:>3}")
    gap = (summary["mtm_pnl"] + summary["pay_in"]).abs()
    print(f"MTM vs -pay-in: max gap {gap.max():,.2f}")

    if not rms.empty:
        print("\nRMS / AUTO SQUARE-OFF TRADES (marked '*' by Dhan)")
        for r in rms.itertuples():
            print(f"  {r.date} {r.time} {r.side:<4} {r.qty:>8,.0f} @ {r.price:>10,.2f}  {r.contract}")
    else:
        print("\nNo trades carry Dhan's '*' RMS square-off mark in this window.")

    if not expiring.empty:
        print("\nEXPIRY-DAY AUTO SETTLEMENTS (position still open at close on expiry)")
        for r in expiring.itertuples():
            print(f"  {r.date} {r.contract:<42} qty {r.open_qty:>9,.0f} @ close {r.close_rate:>7,.2f}")

    if args.excel:
        out = Path(args.excel)
        with pd.ExcelWriter(out, engine="xlsxwriter") as xw:
            summary.to_excel(xw, sheet_name="Day_Summary", index=False)
            trades.to_excel(xw, sheet_name="Trades", index=False)
            (rms if not rms.empty else pd.DataFrame(columns=["date", "contract"])).to_excel(
                xw, sheet_name="RMS_SquareOff", index=False)
            (expiring if not expiring.empty else pd.DataFrame(columns=["date", "contract"])).to_excel(
                xw, sheet_name="Expiry_Settlement", index=False)
        print(f"\nExcel: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
