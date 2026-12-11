"""Position MTM calculator for open F&O positions.

User provides open positions for a date, this calculates MTM using
closing prices. Integrates with dhan_daily_pnl.py as 'unrealized_pnl' column.

Usage:
    from dhan_position_mtm import PositionMTM
    mtm = PositionMTM()
    mtm.add_position(
        date="2026-12-01",
        contract="NIFTY 25000 PE 08Dec2026",
        side="SHORT",      # or "LONG"
        qty=195,
        avg_price=75.50,   # premium received/paid per unit
        close_price=8.00,  # NSE close on that date
        lot_size=75
    )
    print(mtm.get_mtm("2026-12-01"))  # total MTM for the day
"""

from __future__ import annotations
import json
from dataclasses import dataclass, asdict
from datetime import date
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
@dataclass
class OpenPosition:
    """One open F&O position on a specific date."""
    trade_date: str          # "YYYY-MM-DD"
    contract: str            # e.g., "NIFTY 25000 PE 08Dec2026"
    side: str                # "LONG" or "SHORT"
    qty: float               # number of lots
    avg_price: float         # premium per unit at entry
    close_price: float       # NSE close price on trade_date
    lot_size: int = 75       # NIFTY/BANKNIFTY=75, FINNIFTY=40, stock options vary
    exchange: str = "NSE"    # "NSE" or "BSE"
    notes: str = ""          # optional

    def mtm(self) -> float:
        """Mark-to-market P&L for this position (unrealized)."""
        if self.side.upper() == "LONG":
            # Bought at avg_price, now worth close_price
            return (self.close_price - self.avg_price) * self.qty * self.lot_size
        else:
            # Sold at avg_price, now worth close_price (liability)
            return (self.avg_price - self.close_price) * self.qty * self.lot_size

    def to_dict(self) -> dict:
        d = asdict(self)
        d["mtm"] = round(self.mtm(), 2)
        return d


# ---------------------------------------------------------------------------
# Storage (JSON file per month, simple and portable)
# ---------------------------------------------------------------------------
STORE_DIR = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads\Dhan_Yashima_1108852293\Position_MTM")


def _store_path(d: date) -> Path:
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    return STORE_DIR / f"positions_{d:%Y-%m}.json"


def load_month(d: date) -> list[OpenPosition]:
    """Load all positions for a month."""
    path = _store_path(d)
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for p in data:
        # Remove computed 'mtm' field if present
        p_clean = {k: v for k, v in p.items() if k != "mtm"}
        out.append(OpenPosition(**p_clean))
    return out


def save_month(d: date, positions: list[OpenPosition]) -> None:
    """Save all positions for a month."""
    path = _store_path(d)
    with path.open("w", encoding="utf-8") as f:
        json.dump([p.to_dict() for p in positions], f, indent=2, default=str)


# ---------------------------------------------------------------------------
# High-level API
# ---------------------------------------------------------------------------
class PositionMTM:
    """Manage open positions and calculate daily MTM."""

    def __init__(self, snapshot_date: str | None = None):
        self._cache: dict[str, list[OpenPosition]] = {}
        self._snapshot_date = snapshot_date  # e.g., '2026-12-09'

    def _get_month(self, d: date) -> list[OpenPosition]:
        key = f"{d:%Y-%m}"
        if key not in self._cache:
            self._cache[key] = load_month(d)
        return self._cache[key]

    def add_position(self, pos: OpenPosition) -> None:
        """Add or update a position (by contract+date)."""
        d = date.fromisoformat(pos.trade_date)
        month = self._get_month(d)
        # Remove existing same contract on same date
        month[:] = [p for p in month if not (p.contract == pos.contract and p.trade_date == pos.trade_date)]
        month.append(pos)
        save_month(d, month)

    def add_from_dict(self, d: dict) -> None:
        """Add position from dict (e.g., user input)."""
        self.add_position(OpenPosition(**d))

    def remove_position(self, trade_date: str, contract: str) -> bool:
        """Remove a position. Returns True if found."""
        d = date.fromisoformat(trade_date)
        month = self._get_month(d)
        before = len(month)
        month[:] = [p for p in month if not (p.contract == contract and p.trade_date == trade_date)]
        if len(month) < before:
            save_month(d, month)
            return True
        return False

    def get_positions(self, trade_date: str) -> list[OpenPosition]:
        """All open positions for a date."""
        d = date.fromisoformat(trade_date)
        return [p for p in self._get_month(d) if p.trade_date == trade_date]

    def get_snapshot_positions(self) -> list[OpenPosition]:
        """Get all positions from the snapshot date."""
        if not self._snapshot_date:
            return []
        d = date.fromisoformat(self._snapshot_date)
        return [p for p in self._get_month(d) if p.trade_date == self._snapshot_date]

    def get_mtm(self, trade_date: str, until_date: str | None = None) -> float:
        """Total unrealized MTM for a date.
        
        If snapshot_date is set:
        - If snapshot_date > until_date: snapshot is AFTER our range.
          Return 0 for all days in range (snapshot positions opened after range).
        - If snapshot_date <= until_date: snapshot is WITHIN range.
          Show MTM only on the last day as 'current exposure'.
        Otherwise returns MTM for the specific trade_date.
        """
        if self._snapshot_date and until_date:
            if self._snapshot_date > until_date:
                # Snapshot is after our range - positions opened after range ends
                return 0.0
            elif trade_date == until_date:
                # Snapshot within range - show on last day as reference
                positions = self.get_snapshot_positions()
                return round(sum(p.mtm() for p in positions), 2)
            else:
                return 0.0
        elif self._snapshot_date:
            positions = self.get_snapshot_positions()
            return round(sum(p.mtm() for p in positions), 2)
        else:
            positions = self.get_positions(trade_date)
        return round(sum(p.mtm() for p in positions), 2)

    def get_detail(self, trade_date: str) -> list[dict]:
        """Detailed MTM breakdown for a date."""
        return [p.to_dict() for p in self.get_positions(trade_date)]

    def list_all(self) -> list[dict]:
        """All positions across all months."""
        out = []
        for path in sorted(STORE_DIR.glob("positions_*.json")):
            with path.open() as f:
                out.extend(json.load(f))
        return out


# ---------------------------------------------------------------------------
# CLI for quick entry
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Dhan open position MTM")
    ap.add_argument("--date", help="Trade date YYYY-MM-DD")
    ap.add_argument("--contract", help="Contract name (e.g., 'NIFTY 25000 PE 08Dec2026')")
    ap.add_argument("--side", choices=["LONG", "SHORT"], help="LONG = bought, SHORT = sold")
    ap.add_argument("--qty", type=float, help="Number of lots")
    ap.add_argument("--avg", type=float, help="Avg entry premium per unit")
    ap.add_argument("--close", type=float, help="NSE close price on that date")
    ap.add_argument("--lot", type=int, default=75, help="Lot size (default 75)")
    ap.add_argument("--list", action="store_true", help="List all stored positions")
    ap.add_argument("--mtm", help="Show MTM for date YYYY-MM-DD")
    ap.add_argument("--remove", action="store_true", help="Remove position (with --date --contract)")
    args = ap.parse_args()

    mtm = PositionMTM()

    if args.list:
        for p in mtm.list_all():
            print(f"{p['trade_date']}  {p['side']:5}  {p['qty']:>4} lots  {p['contract']}  "
                  f"avg={p['avg_price']}  close={p['close_price']}  MTM={p['mtm']:,.2f}")
    elif args.mtm:
        d = args.mtm
        print(f"\n=== {d} MTM ===")
        total = 0
        for p in mtm.get_detail(d):
            print(f"  {p['side']:5}  {p['qty']:>4} lots  {p['contract']}  "
                  f"avg={p['avg_price']}  close={p['close_price']}  MTM={p['mtm']:,.2f}")
            total += p['mtm']
        print(f"  TOTAL UNREALIZED MTM: {total:,.2f}")
    elif args.remove and args.date and args.contract:
        if mtm.remove_position(args.date, args.contract):
            print(f"Removed {args.contract} on {args.date}")
        else:
            print(f"Not found: {args.contract} on {args.date}")
    elif all(v is not None for v in [args.date, args.contract, args.side, args.qty, args.avg, args.close]):
        pos = OpenPosition(
            trade_date=args.date,
            contract=args.contract,
            side=args.side,
            qty=args.qty,
            avg_price=args.avg,
            close_price=args.close,
            lot_size=args.lot,
        )
        mtm.add_position(pos)
        print(f"Added: {pos.contract} {pos.side} {pos.qty} lots  MTM={pos.mtm():,.2f}")
    else:
        ap.print_help()