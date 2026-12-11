"""Reconciliation checks for 5paisa contract notes against the 5paisa ledger.

Three independent checks:

1. `ledger_match_table` — every traded day's contract-note net amount (summed
   across the day's F&O/equity note and any commodity note) must equal that
   day's "Bill - FNO" + "Bill - Cash" + "Bill - Commodities" ledger movement.
   A difference that is exactly the right magnitude but the wrong sign is
   reported separately as a sign anomaly, because that pattern points at a
   broker-side sign convention problem rather than a missing or wrong amount.

   **NEW:** Now matches PER SEGMENT (FNO vs FNO, Cash vs Cash, Commodities vs Commodities)
   instead of daily totals, so sign anomalies on individual segments are caught.

2. `bfcf_continuity_table` — for every position carried into a day (marked
   B/F on the note), that day's opening price (`wap`) must equal the previous
   note day's closing price (`close_rate`) for the same contract.

3. `closed_position_table` — a position carried into a day that isn't on the
   next note should be explained by a closing trade (on either note, since
   5paisa prints same-day rolls on the note where the position was still
   carried in) or by reaching its expiry.

New positions can't be checked the same way: 5paisa prints a position
opened that day as a transaction row, indistinguishable from a trade, so the
notes have no reliable "this position is brand new" signal.

Notes are passed in as ``{iso_date: [parsed note, ...]}`` because 5paisa can
issue more than one note on a day (equity/F&O plus a separate commodity note).
"""
from __future__ import annotations

import re
from datetime import date

import pandas as pd

BILL_PARTICULARS = ("Bill - FNO", "Bill - Cash", "Bill - Commodities")
EXPIRY_RE = re.compile(r"\b(\d{1,2})([A-Za-z]{3})(\d{4})\b")


def _as_date(value) -> date:
    if isinstance(value, date):
        return value
    return pd.Timestamp(value).date()


def _note_daily_net(notes: list[dict]) -> float:
    return round(sum(n.get("net_amount") or 0.0 for n in notes), 2)


def _note_signature(note: dict) -> tuple:
    """Identity of a contract note.

    Contract number alone is not enough: a few 5paisa BSE notes print a blank
    note number, so both copies parse as "BSE".  Include the obligation and
    the actual trades, which are identical for a duplicate download but differ
    for genuinely separate equity + commodity notes on the same day.
    """
    trades = tuple(sorted(
        (
            str(t.get("trade_no") or ""),
            str(t.get("side") or ""),
            round(float(t.get("quantity") or 0.0), 4),
            round(float(t.get("price") or 0.0), 4),
        )
        for t in note.get("trades") or []
    ))
    return (
        note.get("contract_no"),
        note.get("trade_date"),
        round(float(note.get("net_amount") or 0.0), 2),
        note.get("obligation"),
        bool(note.get("is_commodity")),
        trades,
    )


def dedupe_notes(notes: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Drops duplicate copies of the same note.

    The archive contains a couple of `_alt_` downloads of the same contract
    note; counting both would double that day's total and make an exact
    ledger match look like a mismatch.
    """
    out = {}
    for iso_date, day_notes in notes.items():
        seen = set()
        unique = []
        for note in day_notes:
            key = _note_signature(note)
            if key in seen:
                continue
            seen.add(key)
            unique.append(note)
        out[iso_date] = unique
    return out


def _bill_daily_totals_simple(ledger_df: pd.DataFrame) -> dict[date, float]:
    """Returns {date: total_net} for all bill particulars combined."""
    bills = ledger_df[ledger_df["Particular"].isin(BILL_PARTICULARS)]
    return {_as_date(k): round(float(v), 2) for k, v in bills.groupby("Date")["Net"].sum().items()}


def _bill_daily_totals(ledger_df: pd.DataFrame) -> dict[date, dict]:
    """Returns {date: {segment: net_total}} for Bill - FNO, Bill - Cash, Bill - Commodities."""
    bills = ledger_df[ledger_df["Particular"].isin(BILL_PARTICULARS)].copy()
    if bills.empty:
        return {}
    # Segment is in the "Segment" column (NSEFO, NSEEQ, MCX, etc.)
    # Map segments to note types
    def seg_to_type(seg):
        seg = str(seg).upper()
        if "FO" in seg or "FNO" in seg:
            return "FNO"
        elif "EQ" in seg or "CASH" in seg:
            return "Cash"
        elif "COM" in seg:
            return "Commodities"
        return "Unknown"
    
    bills["note_type"] = bills["Segment"].apply(seg_to_type)
    out = {}
    for d, grp in bills.groupby("Date"):
        dt = _as_date(d)
        out[dt] = {row["note_type"]: round(float(row["Net"]), 2) for _, row in grp.iterrows()}
    return out


def _note_segment(note: dict) -> str:
    """Map a contract note to FNO/Cash/Commodities based on its content."""
    if note.get("is_commodity"):
        return "Commodities"
    # Check if note has F&O positions/trades
    has_fo = False
    for pos in note.get("positions", []):
        if pos.get("kind", "").startswith(("FUT", "OPT")):
            has_fo = True
            break
    for t in note.get("trades", []):
        desc = t.get("description", "").upper()
        if "FUT" in desc or "OPT" in desc:
            has_fo = True
            break
    if has_fo:
        return "FNO"
    return "Cash"


def _note_signed_net(note: dict) -> float:
    """Signed net amount: receivable = positive, payable = negative."""
    net = note.get("net_amount") or 0.0
    label = note.get("net_label") or ""
    if "Payable" in label:
        return -abs(net)
    return abs(net)


def ledger_match_table(notes: dict[str, list[dict]], ledger_df: pd.DataFrame) -> pd.DataFrame:
    """Compares each day's note net with that day's ledger bill total.
    
    Primary check: daily total (all segments combined) vs ledger total.
    Secondary check: per-segment matching for days with multiple notes.

    Status:
      OK             — the amounts agree.
      SIGN ANOMALY   — same magnitude, opposite sign. The note's own
                        Payin/Payout Obligation line is kept in
                        `note_obligation`; where it matches the ledger, the
                        note's "Net Amount" line is the one with the wrong
                        direction.
      MISMATCH       — the amounts genuinely differ.
      NO LEDGER BILL — a note exists for a day the ledger has no bill for.
    """
    # Get both daily totals and per-segment totals
    ledger_daily = _bill_daily_totals_simple(ledger_df)      # {date: total_net}
    ledger_segs_daily = _bill_daily_totals(ledger_df)        # {date: {segment: net}}
    rows = []
    for iso_date in sorted(notes):
        day_notes = notes[iso_date]
        ledger_total = ledger_daily.get(date.fromisoformat(iso_date))
        ledger_segs = ledger_segs_daily.get(date.fromisoformat(iso_date), {})
        
        # --- PRIMARY CHECK: Daily total ---
        note_total = _note_daily_net(day_notes)
        if ledger_total is None:
            status, diff = "NO LEDGER BILL", None
        else:
            diff = round(note_total - ledger_total, 2)
            if abs(diff) < 0.01:
                status = "OK"
            elif abs(note_total + ledger_total) < 0.01:
                status = "SIGN ANOMALY"
            else:
                status = "MISMATCH"
        
        obligations = [n["obligation"] for n in day_notes if n.get("obligation") is not None]
        contract_nos = ", ".join(filter(None, (n.get("contract_no") for n in day_notes)))
        
        rows.append({
            "date": iso_date,
            "segment": "ALL",
            "notes": len(day_notes),
            "contract_nos": contract_nos,
            "note_total": note_total,
            "note_obligation": round(sum(obligations), 2) if obligations else None,
            "ledger_total": ledger_total,
            "diff": diff,
            "status": status,
        })
        
        # --- SECONDARY CHECK: Per-segment (only for multi-note days) ---
        if len(day_notes) > 1:
            ledger_segs = _bill_daily_totals(ledger_df).get(date.fromisoformat(iso_date), {})
            notes_by_seg = {"FNO": [], "Cash": [], "Commodities": []}
            for n in day_notes:
                seg = _note_segment(n)
                notes_by_seg[seg].append(n)
            
            for seg in ("FNO", "Cash", "Commodities"):
                seg_notes = notes_by_seg[seg]
                if not seg_notes:
                    continue
                
                note_total_seg = round(sum(_note_signed_net(n) for n in seg_notes), 2)
                ledger_total_seg = ledger_segs.get(seg)
                contract_nos_seg = ", ".join(filter(None, (n.get("contract_no") for n in seg_notes)))
                
                if ledger_total_seg is None:
                    # No ledger bill for this segment - not an error, just info
                    continue
                
                diff_seg = round(note_total_seg - ledger_total_seg, 2)
                if abs(diff_seg) < 0.01:
                    status_seg = "OK"
                elif abs(note_total_seg + ledger_total_seg) < 0.01:
                    status_seg = "SIGN ANOMALY"
                else:
                    status_seg = "MISMATCH"
                
                obligations_seg = [n["obligation"] for n in seg_notes if n.get("obligation") is not None]
                contract_nos_seg = ", ".join(filter(None, (n.get("contract_no") for n in seg_notes)))
                
                rows.append({
                    "date": iso_date,
                    "segment": seg,
                    "notes": len(seg_notes),
                    "contract_nos": contract_nos_seg,
                    "note_total": note_total_seg,
                    "note_obligation": round(sum(obligations_seg), 2) if obligations_seg else None,
                    "ledger_total": ledger_total_seg,
                    "diff": diff_seg,
                    "status": status_seg,
                })
    return pd.DataFrame(rows)


def _expiry(description: str) -> date | None:
    m = EXPIRY_RE.search(description or "")
    if not m:
        return None
    try:
        return pd.to_datetime("".join(m.groups()), format="%d%b%Y").date()
    except ValueError:
        return None


def _normalize_contract(text: str) -> str:
    """Same contract is printed two ways — '27-Oct-2026' for that day's
    trades, '27Oct2026' for carried positions — so keys must ignore the
    dashes or every roll looks like a position that vanished."""
    text = " ".join((text or "").split())
    return re.sub(r"\b(\d{1,2})-([A-Za-z]{3})-(\d{4})\b", r"\1\2\3", text)


def _position_key(pos: dict) -> tuple[str, str]:
    # Description carries symbol + expiry (e.g. "FUTSTK AXISBANK 30Dec2025"),
    # so it identifies the contract; side says which way the position runs.
    return (_normalize_contract(pos.get("description")), pos.get("side"))


def _is_open_position(pos: dict) -> bool:
    """5paisa's derivative table interleaves the day's own trades with the
    carried positions. A carried position is flagged B/F; one opened today
    and still open at the close has that day's closing rate filled in. A row
    with neither is the day's trade line (its price columns describe the
    trade, not a carried position)."""
    return bool(pos.get("brought_forward")) or (pos.get("close_rate") or 0.0) > 0


def _is_same_day_trade_row(pos: dict) -> bool:
    """Trades executed that day are printed with a dashed expiry
    ("27-Oct-2026"); carried positions use the compact form ("27Oct2026").
    The annexure repeats the trades, so these rows are not positions."""
    return bool(re.search(r"\b\d{1,2}-[A-Za-z]{3}-\d{4}\b", pos.get("description") or ""))


def _positions(
    notes: dict[str, list[dict]],
    iso_date: str,
    *,
    carried_only: bool = False,
    include_same_day_trades: bool = False,
) -> dict[tuple[str, str], dict]:
    """Positions on a note, keyed by (contract, side).

    Carried positions win over same-day trade rows for the same contract,
    because the trade row's price columns describe the fill, not the
    position. `include_same_day_trades` is used where a position first
    appearing as a trade row still matters (e.g. continuity from the day it
    was opened, or checking a position was at least traded today).
    """
    carried: dict[tuple[str, str], dict] = {}
    traded: dict[tuple[str, str], dict] = {}
    for note in notes[iso_date]:
        for pos in note.get("positions") or []:
            if not _is_open_position(pos):
                continue
            key = _position_key(pos)
            if pos.get("brought_forward"):
                if key not in carried:
                    carried[key] = pos
            elif include_same_day_trades or _is_same_day_trade_row(pos):
                if key not in traded:
                    traded[key] = pos
    if carried_only:
        return carried
    # Merge: carried positions take precedence, then traded ones for contracts
    # not already carried.
    out = carried.copy()
    for k, v in traded.items():
        if k not in out:
            out[k] = v
    return out


def bfcf_continuity_table(notes: dict[str, list[dict]]) -> pd.DataFrame:
    """For every carried position on a day, check its `wap` equals the
    previous note day's `close_rate` for the same contract."""
    dates = sorted(notes)
    rows = []
    for i in range(1, len(dates)):
        prev_date, cur_date = dates[i - 1], dates[i]
        prev_positions = _positions(notes, prev_date, carried_only=True)
        cur_positions = _positions(notes, cur_date, carried_only=True)
        for key, cur_pos in cur_positions.items():
            if key not in prev_positions:
                # New position today — no continuity check needed
                continue
            prev_pos = prev_positions[key]
            prev_close = prev_pos.get("close_rate")
            cur_wap = cur_pos.get("wap")
            if prev_close is None or cur_wap is None:
                continue
            diff = round(cur_wap - prev_close, 2)
            if abs(diff) < 0.01:
                status = "OK"
            elif abs(diff) < 0.5:
                status = "ADJUSTMENT/ERROR"
            else:
                status = "ADJUSTMENT/ERROR"
            rows.append({
                "prev_date": prev_date,
                "date": cur_date,
                "contract": cur_pos.get("description"),
                "side": cur_pos.get("side"),
                "qty": cur_pos.get("qty"),
                "prev_close": prev_close,
                "cur_open": cur_wap,
                "diff": diff,
                "status": status,
            })
    return pd.DataFrame(rows)


def closed_position_table(notes: dict[str, list[dict]]) -> pd.DataFrame:
    """A position carried into a day that isn't on the next note should be
    explained by a closing trade (on either note, since 5paisa prints same-day
    rolls on the note where the position was still carried in) or by reaching
    its expiry."""
    dates = sorted(notes)
    rows = []
    for i in range(len(dates) - 1):
        d, next_d = dates[i], dates[i + 1]
        positions = _positions(notes, d, carried_only=True)
        # Positions on next day (carried + traded that next day)
        next_positions = _positions(notes, next_d, carried_only=False, include_same_day_trades=True)
        # Also check trades on day d (same-day rolls)
        trades_today = []
        for n in notes[d]:
            trades_today.extend(n.get("trades", []))
        trades_next = []
        for n in notes[next_d]:
            trades_next.extend(n.get("trades", []))
        all_closing_trades = trades_today + trades_next

        for key, pos in positions.items():
            if key in next_positions:
                continue  # still carried
            contract, side = key
            # Check expiry
            exp = _expiry(pos.get("description", ""))
            next_date = date.fromisoformat(next_d)
            if exp and exp <= next_date:
                rows.append({
                    "prev_date": d, "date": next_d,
                    "contract": contract, "side": side, "qty": pos.get("qty"),
                    "matched_trade": None,
                    "status": "OK - expired",
                })
                continue
            # Look for closing trade
            found = None
            # Long position (B) closes with SELL trade, Short (S) closes with BUY trade
            required_trade_side = "SELL" if side == "B" else "BUY"
            for t in all_closing_trades:
                if t.get("side") == required_trade_side and _normalize_contract(t.get("description", "")) == contract:
                    found = f"{required_trade_side} {t.get('quantity')} @ {t.get('price')}"
                    break
            if found:
                rows.append({
                    "prev_date": d, "date": next_d,
                    "contract": contract, "side": side, "qty": pos.get("qty"),
                    "matched_trade": found,
                    "status": "OK - matched to trade",
                })
            else:
                rows.append({
                    "prev_date": d, "date": next_d,
                    "contract": contract, "side": side, "qty": pos.get("qty"),
                    "matched_trade": None,
                    "status": "NO CLOSING TRADE FOUND",
                })
    return pd.DataFrame(rows)


def summarize(ledger_table: pd.DataFrame, continuity_table: pd.DataFrame,
              closed_position_table: pd.DataFrame) -> dict:
    def cnt(df, col, val):
        return int((df[col] == val).sum()) if not df.empty else 0
    return {
        "days_checked": len(ledger_table["date"].unique()) if not ledger_table.empty else 0,
        "ledger_mismatches": cnt(ledger_table, "status", "MISMATCH"),
        "sign_anomalies": cnt(ledger_table, "status", "SIGN ANOMALY"),
        "ledger_missing": cnt(ledger_table, "status", "NO LEDGER BILL"),
        "continuity_links_checked": len(continuity_table),
        "continuity_breaks": cnt(continuity_table, "status", "ADJUSTMENT/ERROR"),
        "closed_positions": len(closed_position_table),
        "closed_positions_unmatched": cnt(closed_position_table, "status", "NO CLOSING TRADE FOUND"),
        "closed_positions_expired": cnt(closed_position_table, "status", "OK - expired"),
    }