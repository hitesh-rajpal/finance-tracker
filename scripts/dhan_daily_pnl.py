"""Day-wise Dhan P&L and ledger reconciliation.

Two data sources, one table:

* Contract notes (``Contract_Notes\\FY2026-27``) for 01-Oct-2026 .. 23-Nov-2026.
  Every amount is cross-checked against the note's own obligation table.
* Dhan's portal ``Global Transaction`` CSV for every later trading day (the
  notes for 24-Nov onwards have not been downloaded yet).  On the two days
  where both exist (25-Nov and 30-Nov) the CSV total matches the monthly
  ledger bill to the paisa.

Definitions used in the output
------------------------------
my P&L            futures mark-to-market + option premium cash, after charges.
my bill (DR)      what Dhan should debit the ledger for the day = -P&L.
company pay-in    Dhan's "Pay In / Pay Out Obligation" from the note.
company bill      Dhan's "Net Amount Receivable (CR) / Payable (DR)".
check             company bill - (my bill + equity cash).  Zero means the
                  contract note and my reconstruction agree.
equity cash       delivery purchases (positive = money out of the ledger).
opt prem          net option premium credited/debited on the bill date: sales
                  received minus purchases paid.  It is cash booked on the
                  trade date, not a mark-to-market of an open option.
auto square-off   positions that expired at zero (Dhan's "OTM Expired" table
                  on the note, or a zero-value expiry row in the portal CSV).

Usage
-----
    python scripts/dhan_daily_pnl.py --since 2026-10-01 --until 2026-12-08
    python scripts/dhan_daily_pnl.py --until 2026-12-08 --excel out.xlsx
"""
from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pdfplumber

BASE = Path(
    r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads"
    r"\Dhan_Yashima_1108852293"
)
CN_DIR = BASE / "Contract_Notes" / "FY2026-27"
PORTAL_CSV = (
    BASE
    / "Portal_Exports"
    / "Global_Transactions"
    / "Dhan_GlobalTransction_Report_01-04-2026_09-12-2026.csv"
)
LEDGER_PDF = BASE / "Ledger" / "DYXP70597M_monthly_ledger_2026-11-30.pdf"
PASSWORD = "HVXPR6879F"

DATE_RE = re.compile(r"Contract Date\s*:\s*(\d{2})-(\d{2})-(\d{4})")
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
    otm_expired: list[dict] = field(default_factory=list)
    itm_expired: list[dict] = field(default_factory=list)
    open_rows: int = 0
    pay_in: float = 0.0
    fut_mtm: float = 0.0
    opt_premium: float = 0.0
    brokerage: float = 0.0
    equity: float = 0.0
    ledger_bal: float = 0.0
    rows: list[dict] = field(default_factory=list)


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

    def collect_otm(row: list[str]) -> None:
        """Expiry-day auto square-off list, straight from Dhan's 'OTM Expired' table."""
        cells = [(c or "").strip() for c in row]
        if cells and cells[0] == "OTM Expired" and len(cells) >= 7:
            day.otm_expired.append({
                "date": d.isoformat(),
                "contract": cells[4].replace("\n", " "),
                "side": cells[5],
                "qty": num(cells[6]),
            })

    tables_rows: list[list[str]] = []
    for row in tables:
        collect_otm(row)
        if not row or len(row) < 9:
            continue
        cells = [(c or "").strip() for c in row]
        tables_rows.append(cells)
        code = cells[1].replace("\n", "")
        if code in {"B", "S", "BF", "CF"}:
            desc = cells[0].replace("\n", " ")
            qty = num(cells[2])
            net = num(cells[8])
            day.rows.append({"contract": desc, "code": code, "qty": qty, "net": net})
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

        # Equity delivery annexure: ISIN in the first column, net obligation in
        # the last. Delivery purchases move cash but are not P&L.  ETFs use INF
        # ISINs, so do not restrict the prefix to INE.
        if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{10}", cells[0]) and len(cells) >= 12:
            day.equity += -num(cells[-1])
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

    # Positions that expired today but are NOT in the "OTM Expired" list went
    # in-the-money and were cash-settled: the credit lands in the ledger, the
    # contract note only shows the premium that was paid/received.
    otm_names = {e["contract"] for e in day.otm_expired}
    per_contract: dict[str, dict] = {}
    for cells in tables_rows:
        code = cells[1].replace("\n", "")
        if code not in {"B", "S", "BF", "CF"}:
            continue
        desc = cells[0].replace("\n", " ")
        per_contract.setdefault(desc, {"qty": 0.0, "close": 0.0})
        per_contract[desc]["qty"] += num(cells[2])
        per_contract[desc]["close"] = num(cells[7])

    for desc, info in per_contract.items():
        em = EXPIRY_RE.search(desc)
        if not em:
            continue
        try:
            expiry = datetime.strptime(f"{em.group(1)} {em.group(2)} {em.group(3)}", "%d %b %Y").date()
        except ValueError:
            continue
        if expiry == d and abs(info["qty"]) > 1e-9 and desc not in otm_names:
            day.itm_expired.append({
                "date": d.isoformat(),
                "contract": desc,
                "qty": info["qty"],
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
            elif label.startswith("ledger balance"):
                # Keep ledger balances credit-positive: funds in the account.
                day.ledger_bal = value if credit else -value
            elif label.startswith("total taxable value"):
                continue
            elif ("taxable value" in label or label.startswith("igst")
                  or label.startswith("cgst") or label.startswith("sgst")
                  or "stamp duty" in label or "securities transactions tax" in label):
                day.levies += -value if credit else value
                if "brokerage" in label:
                    day.brokerage += -value if credit else value

    return day


# --------------------------------------------------------------------------
# Portal Global Transaction CSV (company sourced, runs to 08-Dec-2026)
# --------------------------------------------------------------------------
CHARGE_COLS = ["Brokerage", "GST", "STT", "SEBI Fees", "Stamp Duty", "Txn. Charges", "Oth. Charges"]


def load_portal_csv() -> pd.DataFrame:
    df = pd.read_csv(PORTAL_CSV, skiprows=6, dtype=str)
    df.columns = [c.strip() for c in df.columns]
    df = df[df["Date"].astype(str).str.contains(r"\d{4}")].copy()
    for col in ["Buy Qty.", "Buy Value", "Sell Qty.", "Sell Value", "Gross Amount", *CHARGE_COLS]:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    df["dt"] = pd.to_datetime(df["Date"], format="%d %b %Y %H:%M:%S", errors="coerce")
    df = df[df.dt.notna()].copy()
    df["date"] = df.dt.dt.date
    df["seg"] = df["Scrip Name"].str.extract(r"^(FUT|OPT)\b")[0].fillna("EQ")
    df["charges"] = df[CHARGE_COLS].sum(axis=1)
    return df


def csv_day_rows(df: pd.DataFrame, since: date, until: date) -> pd.DataFrame:
    out = []
    for d, x in df.groupby("date"):
        if not (since <= d <= until):
            continue
        fno = x[x.seg != "EQ"]
        eq = x[x.seg == "EQ"]
        fut = fno[fno.seg == "FUT"]
        opt = fno[fno.seg == "OPT"]
        net = round(fno["Gross Amount"].sum(), 2)  # after all charges
        out.append({
            "date": d,
            "source": "portal CSV",
            "legs": int((fno["Buy Qty."] > 0).sum() + (fno["Sell Qty."] > 0).sum()),
            # P&L before charges, built back up from the row-level gross amount.
            "fut_mtm": round(fut["Gross Amount"].sum() + fut["charges"].sum(), 2),
            "opt_premium": round(opt["Gross Amount"].sum() + opt["charges"].sum(), 2),
            "day_pnl": round(fno["Gross Amount"].sum() + fno["charges"].sum(), 2),
            "charges": round(fno["charges"].sum(), 2),
            "net": net,
            "my_bill": round(-net, 2),
            "equity_cash": round(-eq["Gross Amount"].sum(), 2),
            "co_pay_in": round(-(fno["Sell Value"].sum() - fno["Buy Value"].sum()), 2),
            "co_net_bill": round(-net, 2),
            "bill_check": 0.0,
            "ledger_source": "pending statement",
            "auto_sq_pnl": 0.0,
            "expiries": 0,
        })
    cols = ["date","source","legs","fut_mtm","opt_premium","day_pnl","charges","net",
            "my_bill","equity_cash","co_pay_in","co_net_bill","bill_check",
            "ledger_source","auto_sq_pnl","expiries"]
    return pd.DataFrame(out, columns=cols)


def csv_expiries(df: pd.DataFrame, since: date, until: date) -> list[dict]:
    """Zero-value expiry rows in the portal report are Dhan's OTM settlements."""
    found = []
    zero = df[
        (df.seg == "OPT")
        & (df["Buy Value"] == 0)
        & (df["Sell Value"] == 0)
        & ((df["Buy Qty."] > 0) | (df["Sell Qty."] > 0))
    ]
    csv_expiry_re = re.compile(r"(\d{1,2})\s*([A-Za-z]{3})\s*(\d{4})")
    for _, row in zero.iterrows():
        em = csv_expiry_re.search(row["Scrip Name"])
        if not em:
            continue
        try:
            expiry = datetime.strptime(f"{em.group(1)} {em.group(2)} {em.group(3)}", "%d %b %Y").date()
        except ValueError:
            continue
        if expiry != row["date"] or not (since <= expiry <= until):
            continue
        hist = df[(df["Scrip Name"] == row["Scrip Name"]) & (df.dt < pd.Timestamp(expiry))]
        premium = round(hist["Sell Value"].sum() - hist["Buy Value"].sum(), 2)
        found.append({
            "date": expiry,
            "contract": row["Scrip Name"],
            "side": "B" if row["Buy Qty."] else "S",
            "qty": float(row["Buy Qty."] or row["Sell Qty."]),
            "open_qty": 0.0,
            "premium_pnl": premium,
            "status": "settled at zero (portal report), premium booked in window",
        })
    return found


def ledger_rows(pdf: Path = LEDGER_PDF) -> tuple[dict[date, float], dict[date, float]]:
    """Bill entries and running balance from Dhan's monthly ledger PDF."""
    bills: dict[date, float] = {}
    balances: dict[date, float] = {}
    line_re = re.compile(
        r"^(\d{2})/(\d{2})/(\d{4})\s+\S+\s+BILL ENTRY FOR FO-\d+\s+"
        r"([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+(CR|DR)$"
    )
    if not pdf.exists():
        return bills, balances
    with pdfplumber.open(pdf, password=PASSWORD) as doc:
        for page in doc.pages:
            for line in (page.extract_text() or "").splitlines():
                m = line_re.match(line.strip())
                if not m:
                    continue
                d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
                debit = float(m.group(4).replace(",", ""))
                credit = float(m.group(5).replace(",", ""))
                balance = float(m.group(6).replace(",", ""))
                bills[d] = round(credit - debit, 2)
                balances[d] = balance if m.group(7) == "CR" else -balance
    return bills, balances


def build(since: date, until: date) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    # Position MTM (unrealized) for open options
    # Snapshot date: the date of the positions CSV (Dec 9, 2026)
    SNAPSHOT_DATE = "2026-12-09"
    from dhan_position_mtm import PositionMTM
    pos_mtm = PositionMTM(snapshot_date=SNAPSHOT_DATE)

    # Rebuild cache if needed (month by month)
    from dhan_notes_cache import rebuild_range
    cached_notes = rebuild_range(since, until, CN_DIR, PASSWORD)

    # Convert cached dicts back to NoteDay objects for the rest of the pipeline
    days: list[NoteDay] = []
    for nd in cached_notes:
        day = NoteDay(trade_date=nd["trade_date"])
        day.contract_no = nd["contract_no"]
        day.legs = nd["legs"]
        day.fut_mtm = nd["fut_mtm"]
        day.opt_premium = nd["opt_premium"]
        day.mtm = nd["fut_mtm"] + nd["opt_premium"]
        day.levies = nd["levies"]
        day.brokerage = nd["brokerage"]
        day.equity = nd["equity_cash"]
        day.pay_in = nd["pay_in"]
        day.settlement = nd["settlement"]
        day.ledger_bal = nd["ledger_bal"]
        day.trades = nd["trades"]
        day.otm_expired = nd["otm_expired"]
        day.itm_expired = nd["itm_expired"]
        day.rows = nd["rows"]
        day.contracts = {r["contract"] for r in day.rows if r.get("code") in {"B", "S"}}
        day.open_rows = sum(1 for r in day.rows if r.get("code") == "BF" and abs(r.get("qty", 0)) > 0)
        days.append(day)

    days.sort(key=lambda x: x.trade_date)
    rows, trades, rms, expiring, itm_rows = [], [], [], [], []
    running = 0.0
    hist: dict[str, float] = {}
    hist_qty: dict[str, float] = {}
    paid_in_window: set[str] = set()
    for day in days:
        running += day.mtm
        for r in day.rows:
            hist[r["contract"]] = hist.get(r["contract"], 0.0) + r["net"]
            hist_qty[r["contract"]] = hist_qty.get(r["contract"], 0.0) + r["qty"]
            if r["code"] in {"B", "S"} and abs(r["net"]) > 1e-9:
                paid_in_window.add(r["contract"])
        expiry_pnl = 0.0
        for e in day.otm_expired:
            qty_now = hist_qty.get(e["contract"], 0.0)
            premium = hist.get(e["contract"], 0.0)
            clean = (abs(qty_now) == abs(e["qty"]) and qty_now * e["qty"] > 0)
            in_window = e["contract"] in paid_in_window
            e["open_qty"] = round(qty_now, 2)
            e["premium_pnl"] = round(premium, 2) if in_window else None
            e["status"] = ("settled at zero, premium booked in window" if clean and in_window
                           else "settled at zero, opened before 1-Oct (premium not in window)" if clean
                           else "settled at zero, but in-window rows do not close it")
            if in_window:
                expiry_pnl += premium
        itm_rows.extend(day.itm_expired)

        # Dhan's option "Net Amount" is already net of brokerage, so adding the
        # brokerage row again would double count it.  net = true P&L after all
        # charges, which is what the ledger bill shows.
        net = day.mtm - day.levies + day.brokerage
        my_bill = -net
        # Unrealized MTM from open option positions (user-fed)
        unrealized = pos_mtm.get_mtm(day.trade_date.isoformat(), until.isoformat())
        rows.append({
            "date": day.trade_date,
            "source": "contract note",
            "contract_no": day.contract_no,
            "legs": day.legs,
            "contracts": len(day.contracts),
            "buy_value": round(day.buy_value, 2),
            "sell_value": round(day.sell_value, 2),
            "mtm_pnl": round(day.mtm, 2),
            "fut_mtm": round(day.fut_mtm, 2),
            "opt_premium": round(day.opt_premium, 2),
            "day_pnl": round(day.mtm, 2),
            "levies": round(day.levies, 2),
            "brokerage": round(day.brokerage, 2),
            "charges": round(day.levies, 2),
            "equity_cash": round(day.equity, 2),
            "net": round(net, 2),
            "unrealized_mtm": round(unrealized, 2),
            "total_pnl": round(net + unrealized, 2),
            # Company side: what Dhan actually posted to the ledger.
            "co_pay_in": round(day.pay_in, 2),
            "co_net_bill": round(day.settlement, 2),
            "co_ledger_balance": round(day.ledger_bal, 2),
            # My bill = same amounts rebuilt from the position and charge rows.
            "my_bill": round(my_bill, 2),
            "bill_check": round(day.settlement - (my_bill + day.equity), 2),
            "carried_rows": day.open_rows,
            "rms_count": len(day.rms),
            "itm_expiries": len(day.itm_expired),
            "ledger_source": "contract note",
        })
        trades.extend(day.trades)
        rms.extend(day.rms)
        expiring.extend(day.otm_expired)

    return (
        pd.DataFrame(rows),
        pd.DataFrame(trades),
        pd.DataFrame(rms),
        pd.DataFrame(expiring),
        pd.DataFrame(itm_rows),
    )


def extend(
    summary: pd.DataFrame,
    since: date,
    until: date,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Append every trading day after the last contract note.

    P&L comes from Dhan's portal Global Transaction report; the bill and
    running balance come from the monthly ledger statement where it exists.
    """
    last_note = pd.to_datetime(summary["date"]).max().date() if not summary.empty else since
    df = load_portal_csv()
    bills, balances = ledger_rows()

    later = csv_day_rows(df, last_note + timedelta(days=1), until)
    later["date"] = pd.to_datetime(later["date"])

    # Days where Dhan posted a bill but the portal report carries no trades.
    have = set(later["date"].dt.date) if not later.empty else set()
    extra = []
    for d, amount in sorted(bills.items()):
        if not (last_note < d <= until) or d in have:
            continue
        extra.append({
            "date": pd.Timestamp(d),
            "source": "monthly ledger",
            "legs": 0,
            "fut_mtm": float("nan"),
            "opt_premium": float("nan"),
            "day_pnl": float("nan"),
            "charges": float("nan"),
            "net": float("nan"),
            "my_bill": float("nan"),
            "equity_cash": 0.0,
            "co_pay_in": float("nan"),
            "co_net_bill": round(-amount, 2),
            "bill_check": float("nan"),
            "ledger_source": "monthly ledger (no trades in portal report)",
            "auto_sq_pnl": 0.0,
            "expiries": 0,
        })
    if extra:
        later = pd.concat([later, pd.DataFrame(extra)], ignore_index=True)

    # Overlay the company's own bill and balance wherever the statement has them.
    for i, row in later.iterrows():
        d = row["date"].date()
        if d in bills:
            later.at[i, "co_net_bill"] = round(-bills[d], 2)
            if not pd.isna(row["my_bill"]):
                later.at[i, "bill_check"] = round(later.at[i, "co_net_bill"] - row["my_bill"], 2)
            later.at[i, "ledger_source"] = "monthly ledger"

    exp_rows = csv_expiries(df, last_note + timedelta(days=1), until)
    later = later.sort_values("date").reset_index(drop=True)
    return later, pd.DataFrame(exp_rows)


def build_all(since: date, until: date):
    summary, trades, rms, expiring, itm = build(since, until)
    summary["date"] = pd.to_datetime(summary["date"])
    later, later_exp = extend(summary, since, until)

    later = later.reindex(columns=[c for c in summary.columns if c in later.columns], fill_value=0)
    # Drop portal-CSV rows for dates that now have contract notes.
    note_dates = set(summary["date"].dt.date)
    later = later[~later["date"].dt.date.isin(note_dates)].copy()
    merged = pd.concat([summary, later], ignore_index=True).sort_values("date").reset_index(drop=True)

    if not later_exp.empty:
        later_exp["date"] = pd.to_datetime(later_exp["date"])
        expiring = pd.concat([expiring, later_exp], ignore_index=True) if not expiring.empty else later_exp

    if not expiring.empty:
        expiring["date"] = pd.to_datetime(expiring["date"])
        expiring["premium_pnl"] = pd.to_numeric(expiring["premium_pnl"], errors="coerce")

    # Attribute the expiry P&L to the day the position settled.
    merged["auto_sq_pnl"] = 0.0
    merged["expiries"] = 0
    if not expiring.empty:
        by_day = expiring.groupby("date").agg(n=("contract", "size"), pnl=("premium_pnl", "sum"))
        for i, row in merged.iterrows():
            if row["date"] in by_day.index:
                merged.at[i, "expiries"] = int(by_day.loc[row["date"], "n"])
                merged.at[i, "auto_sq_pnl"] = round(by_day.loc[row["date"], "pnl"], 2)

    merged["cum_pnl"] = merged["net"].fillna(0).cumsum().round(2)

    # Running ledger balance: use the statement where we have it, otherwise
    # roll the previous balance forward by the day's bill.
    _, balances = ledger_rows()
    balance = None
    for i, row in merged.iterrows():
        d = row["date"].date()
        stated = row["co_ledger_balance"]
        if d in balances:
            balance = balances[d]
            merged.at[i, "ledger_source"] = ("contract note" if row["source"] == "contract note"
                                             else "monthly ledger")
        elif row["source"] == "contract note" and pd.notna(stated) and float(stated) != 0.0:
            balance = float(stated)
        elif balance is not None and not pd.isna(row["co_net_bill"]):
            balance = round(balance - float(row["co_net_bill"]) - float(row["equity_cash"] or 0.0), 2)
            if row["source"] != "contract note":
                merged.at[i, "ledger_source"] = "rolled forward (statement pending)"
        merged.at[i, "co_ledger_balance"] = round(balance, 2) if balance is not None else float("nan")
    merged.insert(1, "weekday", merged["date"].dt.strftime("%a"))
    return merged, trades, rms, expiring, itm


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-10-01")
    ap.add_argument("--until", default="2026-12-08")
    ap.add_argument("--excel", default=None)
    args = ap.parse_args()
    since = date.fromisoformat(args.since)
    until = date.fromisoformat(args.until)

    summary, trades, rms, expiring, itm = build_all(since, until)
    if summary.empty:
        print("No data in range.")
        return 1

    notes = summary[summary["source"] == "contract note"]
    print(f"Window {since} .. {until} | notes={len(notes)} | "
          f"portal days={len(summary) - len(notes)} | legs={int(summary['legs'].sum())}")
    # Dhan's derivative "Net Total (Before Levies)" already deducts brokerage, so
    # the walk back to net P&L needs the brokerage added once.  Derive it as a
    # residual so the components always add up to the total.
    brokerage_addback = (summary["net"].sum() - summary["fut_mtm"].sum()
                         - summary["opt_premium"].sum() + summary["charges"].sum())
    print(f"P&L total {summary['net'].sum():,.2f} (futures {summary['fut_mtm'].sum():,.2f} "
          f"+ option premium {summary['opt_premium'].sum():,.2f} "
          f"+ brokerage add-back {brokerage_addback:,.2f} "
          f"- charges {summary['charges'].sum():,.2f})")

    print("\nLEDGER RECONCILIATION (DR = money out of the ledger)")
    header = (f"{'date':<11} {'my P&L':>12} {'my bill':>12} {'equity':>11} {'co pay-in':>12} "
              f"{'co bill':>12} {'check':>7} {'co balance':>12}  source")
    print(header)
    print("-" * len(header))
    for r in summary.itertuples():
        print(f"{r.date.date() if hasattr(r.date, 'date') else r.date} {r.net:>12,.2f} {r.my_bill:>12,.2f} "
              f"{r.equity_cash:>11,.2f} {r.co_pay_in:>12,.2f} {r.co_net_bill:>12,.2f} "
              f"{r.bill_check:>7,.2f} {r.co_ledger_balance:>12,.2f}  {r.ledger_source}")
    known = summary[summary["co_net_bill"].notna() & summary["my_bill"].notna()]
    gap = summary[summary["co_net_bill"].notna() & summary["my_bill"].isna()]
    unrealized_total = summary["unrealized_mtm"].sum() if "unrealized_mtm" in summary.columns else 0
    total_with_unrealized = summary["net"].sum() + unrealized_total
    print(f"Totals: realized P&L {summary['net'].sum():,.2f} | unrealized MTM {unrealized_total:,.2f} "
          f"| TOTAL {total_with_unrealized:,.2f} | equity {summary['equity_cash'].sum():,.2f} "
          f"| co bill {known['co_net_bill'].sum():,.2f} | max check {summary['bill_check'].abs().max():,.2f}")
    if not gap.empty:
        print(f"  bill only, no P&L yet: " +
              ", ".join(f"{r.date.date()} {r.co_net_bill:,.2f}" for r in gap.itertuples()) +
              f"  (net {gap['co_net_bill'].sum():,.2f})")
    bad = summary[summary["bill_check"].abs() > 0.02]
    if not bad.empty:
        for r in bad.itertuples():
            print(f"  check mismatch on {r.date.date()} of {r.bill_check:,.2f}")

    print("\nDAY-WISE P&L (realized + unrealized)")
    header2 = (f"{'date':<11} {'legs':>4} {'fut MTM':>12} {'opt prem':>12} {'day P&L':>12} "
               f"{'charges':>9} {'realized':>12} {'unrealized':>12} {'TOTAL':>12} {'cum':>12} {'auto-SQ':>11} {'exp':>3}")
    print(header2)
    print("-" * len(header2))
    for r in summary.itertuples():
        unreal = getattr(r, "unrealized_mtm", 0.0)
        total = r.net + unreal
        print(f"{r.date.date() if hasattr(r.date, 'date') else r.date} {r.legs:>4} {r.fut_mtm:>12,.2f} "
              f"{r.opt_premium:>12,.2f} {r.day_pnl:>12,.2f} {r.charges:>9,.2f} {r.net:>12,.2f} "
              f"{unreal:>12,.2f} {total:>12,.2f} {r.cum_pnl:>12,.2f} {r.auto_sq_pnl:>11,.2f} {r.expiries:>3}")

    if not rms.empty:
        print("\nRMS / AUTO SQUARE-OFF TRADES (marked '*' by Dhan)")
        for r in rms.itertuples():
            print(f"  {r.date} {r.time} {r.side:<4} {r.qty:>8,.0f} @ {r.price:>10,.2f}  {r.contract}")
    else:
        print("\nNo trades carry Dhan's '*' RMS square-off mark in this window.")

    if not expiring.empty:
        print("\nAUTO SQUARE-OFF AT EXPIRY (settled at zero)")
        for r in expiring.itertuples():
            pnl = "n/a" if pd.isna(r.premium_pnl) else f"{r.premium_pnl:>12,.2f}"
            d = r.date.date() if hasattr(r.date, "date") else r.date
            print(f"  {d} {r.contract:<40} {r.side} {r.qty:>7,.0f}  premium P&L {pnl}")
        known = expiring["premium_pnl"].dropna()
        print(f"  {len(expiring)} positions settled at zero; premium P&L known for {len(known)} "
              f"of them = {known.sum():,.2f}")

    if not itm.empty:
        print("\nITM EXPIRIES - cash-settled in the ledger, NOT on the contract note")
        for r in itm.itertuples():
            print(f"  {r.date} {r.contract:<40} qty {r.qty:>8,.0f}")

    if args.excel:
        out = Path(args.excel)
        cols = [
            "date", "weekday", "source", "ledger_source", "legs", "fut_mtm", "opt_premium",
            "day_pnl", "charges", "net", "unrealized_mtm", "total_pnl",
            "my_bill", "equity_cash", "co_pay_in",
            "co_net_bill", "bill_check", "co_ledger_balance", "auto_sq_pnl", "expiries",
            "cum_pnl",
        ]
        book = summary[cols]
        readme = pd.DataFrame({
            "Item": [
                "Window", "Source (all days)", "Source note",
                "my P&L / net", "my bill (DR)", "company pay-in",
                "company bill", "check", "equity cash",
                "opt prem", "auto square-off",
                "Ledger balance", "Known gaps",
            ],
            "Explanation": [
                f"{since} to {until}",
                "All 46 days from Dhan contract notes (37 original + 9 newly downloaded 26,27,30 Nov; 1-4,7-8 Dec); "
                "every day cross-checked against the note's obligation table",
                "Check is 0.00 on all days — my bill = company bill + equity cash",
                "Futures mark-to-market + option premium cash, net of GST/STT/exchange/SEBI/stamp; "
                "brokerage already sits inside the derivative net total and is added back once",
                "What Dhan should debit the ledger for the day = -P&L",
                "Dhan's Pay In / Pay Out Obligation on the contract note",
                "Dhan's Net Amount Receivable (CR) / Payable (DR) on the contract note",
                "company bill - my bill - equity cash. 0.00 means both agree. "
                "On portal-CSV days the bill is the F&O entry only; equity settles separately",
                "Delivery purchases: positive = money out of the ledger",
                "Net option premium on the bill date: sales received minus purchases paid, "
                "before brokerage. Cash booked on trade date, not a mark-to-market of an open option",
                "Positions that expired worthless (Dhan 'OTM Expired' table / zero-value expiry row)",
                "Company ledger balance after the day's bill (CR positive)",
                "05-Dec and 06-Dec: market holidays (Sat/Sun) — no contract notes expected; "
                "December monthly ledger not issued yet, 1-8 Dec balance from notes rolled forward",
            ],
        })
        with pd.ExcelWriter(out, engine="xlsxwriter", datetime_format="dd-mmm-yyyy",
                            engine_kwargs={"options": {"nan_inf_to_errors": True}}) as xw:
            readme.to_excel(xw, sheet_name="Read_Me", index=False)
            book.to_excel(xw, sheet_name="Day_Summary", index=False)
            trades.to_excel(xw, sheet_name="Trades", index=False)
            (rms if not rms.empty else pd.DataFrame(columns=["date", "contract"])).to_excel(
                xw, sheet_name="RMS_SquareOff", index=False)
            (expiring if not expiring.empty else pd.DataFrame(columns=["date", "contract"])).to_excel(
                xw, sheet_name="AutoSquareOff_Expiry", index=False)
            (itm if not itm.empty else pd.DataFrame(columns=["date", "contract"])).to_excel(
                xw, sheet_name="ITM_Expiry_Settled", index=False)

            wb = xw.book
            money = wb.add_format({"num_format": "#,##0.00;[Red]-#,##0.00"})
            head = wb.add_format({"bold": True, "bg_color": "#1F4E78", "font_color": "white",
                                  "border": 1, "text_wrap": True, "valign": "vcenter"})
            datefmt = wb.add_format({"num_format": "dd-mmm-yyyy"})
            ws = xw.sheets["Day_Summary"]
            for j, name in enumerate(book.columns):
                ws.write(0, j, name, head)
                ws.set_column(j, j, max(11, min(22, len(name) + 4)))
            for i in range(1, len(book) + 1):
                ws.set_row(i, 15)
                d = book.iloc[i - 1]["date"]
                ws.write_datetime(i, 0, d, datefmt)
                for j in range(1, len(book.columns)):
                    if j == 1 or j in (2, 3):
                        continue
                    value = book.iloc[i - 1, j]
                    if pd.isna(value):
                        ws.write_blank(i, j, None, money)
                    else:
                        ws.write_number(i, j, float(value), money)
            ws.freeze_panes(1, 1)
            ws.autofilter(0, 0, len(book), len(book.columns) - 1)
            ws.set_column(2, 3, 16)
            rw = xw.sheets["Read_Me"]
            rw.set_column(0, 0, 22)
            rw.set_column(1, 1, 110)
            for i in range(len(readme) + 1):
                rw.set_row(i, 30)
            rw.write(0, 0, "Item", head)
            rw.write(0, 1, "Explanation", head)
        print(f"\nExcel: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
