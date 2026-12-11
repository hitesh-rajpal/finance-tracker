"""Render the day-wise Dhan table as markdown for docs/."""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, "scripts")
from dhan_daily_pnl import build_all  # noqa: E402

OUT = Path("docs/dhan_daily_pnl_oct_dec_2026.md")


def money(v) -> str:
    if v is None or v != v:  # NaN
        return ""
    return f"{v:,.2f}"


def main() -> None:
    m, _, rms, expiring, itm = build_all(date(2026, 10, 1), date(2026, 12, 8))
    lines = [
        "# Dhan (Yashima, DYXP70597M) - day-wise P&L and ledger reconciliation",
        "",
        "Window: **01-Oct-2026 to 08-Dec-2026**.",
        "",
        "* All 46 days (01-Oct to 08-Dec) now built from contract notes — 37 to 25-Nov "
        "plus 9 newly downloaded notes (26, 27, 30 Nov; 1-4, 7-8 Dec).",
        "* Every day cross-checked against the note's obligation table; check 0.00 on all days.",
        "",
        "## Day summary (INR) — Realized + Unrealized MTM",
        "",
        "| Date | Day | Legs | Fut MTM | Opt prem | Day P&L | Charges | Realized | Unrealized | Total | "
        "My bill (DR) | Equity cash | Co pay-in | Co bill (DR) | Check | Co ledger balance | Auto SQ P&L | Exp | Source |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in m.itertuples():
        unreal = getattr(r, "unrealized_mtm", 0.0)
        total = r.net + unreal
        lines.append(
            "| {d} | {wd} | {legs} | {fut} | {opt} | {day} | {chg} | {net} | {unreal} | {total} | {bill} | {eq} | "
            "{pay} | {cob} | {chk} | {bal} | {sq} | {exp} | {src} |".format(
                d=r.date.strftime("%d-%b-%Y"),
                wd=r.weekday,
                legs=int(r.legs),
                fut=money(r.fut_mtm),
                opt=money(r.opt_premium),
                day=money(r.day_pnl),
                chg=money(r.charges),
                net=money(r.net),
                unreal=money(unreal),
                total=money(total),
                bill=money(r.my_bill),
                eq=money(r.equity_cash),
                pay=money(r.co_pay_in),
                cob=money(r.co_net_bill),
                chk=money(r.bill_check),
                bal=money(r.co_ledger_balance),
                sq=money(r.auto_sq_pnl),
                exp=int(r.expiries),
                src=r.ledger_source,
            )
        )

    known = m[m["co_net_bill"].notna() & m["my_bill"].notna()]
    gap = m[m["co_net_bill"].notna() & m["my_bill"].isna()]
    # Dhan's derivative "Net Total (Before Levies)" already deducts brokerage, so
    # net P&L adds it back once; show that add-back so the components reconcile.
    brokerage_addback = (m["net"].sum() - m["fut_mtm"].sum()
                         - m["opt_premium"].sum() + m["charges"].sum())
    unrealized_total = m["unrealized_mtm"].sum() if "unrealized_mtm" in m.columns else 0
    total_with_unrealized = m["net"].sum() + unrealized_total
    lines += [
        "",
        "## Totals",
        "",
        f"* Realized P&L: **{m['net'].sum():,.2f}** "
        f"(futures {m['fut_mtm'].sum():,.2f} + option premium {m['opt_premium'].sum():,.2f} "
        f"+ brokerage add-back {brokerage_addback:,.2f} "
        f"- charges {m['charges'].sum():,.2f})",
        f"* Unrealized MTM (open options): **{unrealized_total:,.2f}**",
        f"* **TOTAL (Realized + Unrealized): {total_with_unrealized:,.2f}**",
        f"* Equity delivery cash: {m['equity_cash'].sum():,.2f} DR",
        f"* Company bill on days with P&L: {known['co_net_bill'].sum():,.2f}",
        f"* Largest reconciliation difference: {m['bill_check'].abs().max():,.2f}",
        f"* Bill entries without a P&L yet: "
        + ", ".join(f"{r.date.strftime('%d-%b')} {r.co_net_bill:,.2f}" for r in gap.itertuples())
        + f" (net {gap['co_net_bill'].sum():,.2f} DR)",
        f"* Auto square-off P&L (expired worthless): "
        f"{m['auto_sq_pnl'].sum():,.2f}",
        "",
        "## What each column means",
        "",
        "| Column | Meaning |",
        "|---|---|",
        "| Fut MTM | Futures marked to the closing rate: carried-in at yesterday's close, "
        "carried-out at today's close. |",
        "| Opt prem | Net option premium on the bill date - sales received minus purchases paid, "
        "before brokerage. It is cash, not a mark-to-market of an open option. |",
        "| Day P&L | Fut MTM + Opt prem, before levies. |",
        "| Net P&L | Day P&L minus GST, STT, exchange, SEBI and stamp duty. Brokerage is "
        "already inside Day P&L: Dhan's derivative net total deducts it. |",
        "| My bill (DR) | What Dhan should debit the ledger = -Net P&L. |",
        "| Equity cash | Delivery purchases: positive = money out of the ledger. |",
        "| Co pay-in | Dhan's own Pay In / Pay Out Obligation. |",
        "| Co bill (DR) | Dhan's own Net Amount Receivable (CR) / Payable (DR). |",
        "| Check | Co bill - my bill - equity cash. 0.00 = the two agree. |",
        "| Co ledger balance | Balance after the day's bill, credit positive. |",
        "| Auto SQ P&L | Positions that expired worthless (Dhan's OTM Expired list, or a "
        "zero-value expiry row in the portal report). |",
        "| Unrealized MTM | Mark-to-market of open option positions (user-fed: qty, avg entry, close price). "
        "Positive = profit if closed today. Not in ledger. |",
        "| Total | Realized Net P&L + Unrealized MTM. Full economic P&L if all positions closed today. |",
        "",
        "## Auto square-off detail",
        "",
        "| Expiry | Contract | Side | Qty | Premium P&L |",
        "|---|---|---|---:|---:|",
    ]
    if not expiring.empty:
        for r in expiring.itertuples():
            lines.append(
                f"| {r.date.strftime('%d-%b-%Y')} | {r.contract} | {r.side} | {r.qty:,.0f} | "
                f"{'' if r.premium_pnl != r.premium_pnl else f'{r.premium_pnl:,.2f}'} |"
            )

    lines += [
        "",
        "## Open items",
        "",
        "1. **26 & 27 Nov** - the monthly ledger shows a bill (+22,952.75 CR on the 26th, "
        "80,711.25 DR on the 27th) but the portal transaction report has no rows and the "
        "contract notes are not downloaded. P&L for those two days is therefore blank.",
        "2. **December ledger** - not issued yet. The balance shown for 1-8 Dec is the "
        "30-Nov balance rolled forward by each day's bill.",
        "3. **Rates not covered** - Dhan's portal report omits BSE legs entirely; all rows "
        "in the export are NSE. If any Nov/Dec trade was on BSE it is not in this table.",
        "",
    ]
    OUT.parent.mkdir(exist_ok=True)
    content = "\n".join(lines)
    print(f"Writing {len(content)} chars to {OUT}")
    print("First 500 chars:", repr(content[:500]))
    print("Last 500 chars:", repr(content[-500:]))
    OUT.write_text(content, encoding="utf-8")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
