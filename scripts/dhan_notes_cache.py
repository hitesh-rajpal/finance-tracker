"""Supabase cache for parsed Dhan contract notes — month-by-month with verification.

Table: dhan_contract_notes
  trade_date       DATE PRIMARY KEY
  contract_no      TEXT
  source_file      TEXT
  file_sha256      TEXT
  file_mtime       TIMESTAMPTZ
  parsed_at        TIMESTAMPTZ DEFAULT now()
  fy_month         TEXT        -- '2026-10', '2026-11', etc.
  verified         BOOLEAN DEFAULT false
  verified_at      TIMESTAMPTZ
  -- core P&L
  legs             INTEGER
  fut_mtm          NUMERIC
  opt_premium      NUMERIC
  levies           NUMERIC
  brokerage        NUMERIC
  equity_cash      NUMERIC
  pay_in           NUMERIC
  settlement       NUMERIC
  ledger_bal       NUMERIC
  -- detail as JSONB
  trades_json      JSONB
  otm_expired_json JSONB
  itm_expired_json JSONB
  rows_json        JSONB
"""

import hashlib
import json
import os
from calendar import monthrange
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional

import psycopg2
from psycopg2.extras import RealDictCursor, Json

# ---------------------------------------------------------------------------
# Supabase connection
# ---------------------------------------------------------------------------
def _secrets() -> dict:
    """Read [supabase] from .streamlit/secrets.toml (git-ignored). Returns {} if absent."""
    path = Path(__file__).resolve().parent.parent / ".streamlit" / "secrets.toml"
    if not path.exists():
        return {}
    try:
        import tomllib
        with path.open("rb") as fh:
            return tomllib.load(fh).get("supabase", {})
    except Exception:
        return {}


def _connect():
    sec = _secrets()
    host = os.getenv("SUPABASE_HOST") or sec.get("host")
    port = int(os.getenv("SUPABASE_PORT", "5432"))
    dbname = os.getenv("SUPABASE_DBNAME", "postgres")
    user = os.getenv("SUPABASE_USER") or sec.get("user")
    password = os.getenv("SUPABASE_PASSWORD") or sec.get("password")
    if not all([host, user, password]):
        raise RuntimeError(
            "Supabase credentials missing: set SUPABASE_HOST/SUPABASE_USER/SUPABASE_PASSWORD "
            "or add a [supabase] block to .streamlit/secrets.toml"
        )
    return psycopg2.connect(
        host=host, port=port, dbname=dbname, user=user, password=password,
        cursor_factory=RealDictCursor
    )


def init_schema() -> None:
    """Create table if not exists."""
    ddl = """
    CREATE TABLE IF NOT EXISTS dhan_contract_notes (
        trade_date        DATE PRIMARY KEY,
        contract_no       TEXT,
        source_file       TEXT,
        file_sha256       TEXT NOT NULL,
        file_mtime        TIMESTAMPTZ NOT NULL,
        parsed_at         TIMESTAMPTZ DEFAULT now(),
        fy_month          TEXT,
        verified          BOOLEAN DEFAULT false,
        verified_at       TIMESTAMPTZ,
        legs              INTEGER DEFAULT 0,
        fut_mtm           NUMERIC DEFAULT 0,
        opt_premium       NUMERIC DEFAULT 0,
        levies            NUMERIC DEFAULT 0,
        brokerage         NUMERIC DEFAULT 0,
        equity_cash       NUMERIC DEFAULT 0,
        pay_in            NUMERIC DEFAULT 0,
        settlement        NUMERIC DEFAULT 0,
        ledger_bal        NUMERIC DEFAULT 0,
        trades_json       JSONB DEFAULT '[]'::jsonb,
        otm_expired_json  JSONB DEFAULT '[]'::jsonb,
        itm_expired_json  JSONB DEFAULT '[]'::jsonb,
        rows_json         JSONB DEFAULT '[]'::jsonb
    );
    CREATE INDEX IF NOT EXISTS idx_dhan_notes_fy_month ON dhan_contract_notes(fy_month);
    CREATE INDEX IF NOT EXISTS idx_dhan_notes_verified ON dhan_contract_notes(verified);
    """
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(ddl)
        conn.commit()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime)


def _fy_month(d: date) -> str:
    """FY month key: '2026-10', '2026-11', etc. (Apr-Mar FY)"""
    fy = d.year if d.month >= 4 else d.year - 1
    return f"{fy}-{d.month:02d}"


def upsert_note(note: dict[str, Any], verify: bool = False) -> None:
    """Insert or update a parsed note row."""
    sql = """
    INSERT INTO dhan_contract_notes (
        trade_date, contract_no, source_file, file_sha256, file_mtime,
        fy_month, verified, verified_at,
        legs, fut_mtm, opt_premium, levies, brokerage,
        equity_cash, pay_in, settlement, ledger_bal,
        trades_json, otm_expired_json, itm_expired_json, rows_json
    ) VALUES (
        %(trade_date)s, %(contract_no)s, %(source_file)s, %(file_sha256)s, %(file_mtime)s,
        %(fy_month)s, %(verified)s, %(verified_at)s,
        %(legs)s, %(fut_mtm)s, %(opt_premium)s, %(levies)s, %(brokerage)s,
        %(equity_cash)s, %(pay_in)s, %(settlement)s, %(ledger_bal)s,
        %(trades_json)s, %(otm_expired_json)s, %(itm_expired_json)s, %(rows_json)s
    )
    ON CONFLICT (trade_date) DO UPDATE SET
        contract_no       = EXCLUDED.contract_no,
        source_file       = EXCLUDED.source_file,
        file_sha256       = EXCLUDED.file_sha256,
        file_mtime        = EXCLUDED.file_mtime,
        fy_month          = EXCLUDED.fy_month,
        verified          = EXCLUDED.verified,
        verified_at       = EXCLUDED.verified_at,
        legs              = EXCLUDED.legs,
        fut_mtm           = EXCLUDED.fut_mtm,
        opt_premium       = EXCLUDED.opt_premium,
        levies            = EXCLUDED.levies,
        brokerage         = EXCLUDED.brokerage,
        equity_cash       = EXCLUDED.equity_cash,
        pay_in            = EXCLUDED.pay_in,
        settlement        = EXCLUDED.settlement,
        ledger_bal        = EXCLUDED.ledger_bal,
        trades_json       = EXCLUDED.trades_json,
        otm_expired_json  = EXCLUDED.otm_expired_json,
        itm_expired_json  = EXCLUDED.itm_expired_json,
        rows_json         = EXCLUDED.rows_json;
    """
    verified_at = datetime.now() if verify else None
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(sql, {
            **{k: note[k] for k in (
                "trade_date", "contract_no", "source_file", "file_sha256", "file_mtime",
                "fy_month", "legs", "fut_mtm", "opt_premium", "levies", "brokerage",
                "equity_cash", "pay_in", "settlement", "ledger_bal"
            )},
            "verified": verify,
            "verified_at": verified_at,
            "trades_json": Json(note.get("trades", [])),
            "otm_expired_json": Json(note.get("otm_expired", [])),
            "itm_expired_json": Json(note.get("itm_expired", [])),
            "rows_json": Json(note.get("rows", [])),
        })
        conn.commit()


def get_cached(trade_date: date) -> Optional[dict[str, Any]]:
    """Fetch a cached note by trade date."""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM dhan_contract_notes WHERE trade_date = %s", (trade_date,))
        row = cur.fetchone()
    if row:
        return {
            "trade_date": row["trade_date"],
            "contract_no": row["contract_no"],
            "source_file": row["source_file"],
            "file_sha256": row["file_sha256"],
            "file_mtime": row["file_mtime"],
            "fy_month": row["fy_month"],
            "verified": row["verified"],
            "legs": row["legs"],
            "fut_mtm": float(row["fut_mtm"] or 0),
            "opt_premium": float(row["opt_premium"] or 0),
            "levies": float(row["levies"] or 0),
            "brokerage": float(row["brokerage"] or 0),
            "equity_cash": float(row["equity_cash"] or 0),
            "pay_in": float(row["pay_in"] or 0),
            "settlement": float(row["settlement"] or 0),
            "ledger_bal": float(row["ledger_bal"] or 0),
            "trades": row["trades_json"] or [],
            "otm_expired": row["otm_expired_json"] or [],
            "itm_expired": row["itm_expired_json"] or [],
            "rows": row["rows_json"] or [],
        }
    return None


def list_cached_dates() -> set[date]:
    """All trade_dates currently in cache."""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT trade_date FROM dhan_contract_notes")
        return {row["trade_date"] for row in cur.fetchall()}


def list_months(since: date, until: date) -> list[str]:
    """FY months between since and until (inclusive)."""
    months = []
    d = since
    while d <= until:
        months.append(_fy_month(d))
        # Move to first of next month
        if d.month == 12:
            d = date(d.year + 1, 1, 1)
        else:
            d = date(d.year, d.month + 1, 1)
    # Deduplicate preserving order
    seen = set()
    uniq = []
    for m in months:
        if m not in seen:
            seen.add(m)
            uniq.append(m)
    return uniq


def verify_month(fy_month: str) -> dict:
    """Print verification summary for a month."""
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT trade_date, legs, fut_mtm, opt_premium, levies, brokerage,
                   equity_cash, pay_in, settlement, ledger_bal, verified
            FROM dhan_contract_notes
            WHERE fy_month = %s
            ORDER BY trade_date
        """, (fy_month,))
        rows = cur.fetchall()
    if not rows:
        return {"month": fy_month, "days": 0, "verified": 0}
    days = len(rows)
    verified = sum(1 for r in rows if r["verified"])
    total_net = sum(float(r["fut_mtm"] or 0) + float(r["opt_premium"] or 0)
                    - float(r["levies"] or 0) + float(r["brokerage"] or 0) for r in rows)
    print(f"\n=== {fy_month} ===  days={days}  verified={verified}/{days}  net={total_net:,.2f}")
    for r in rows:
        v = "V" if r["verified"] else "."
        net = float(r["fut_mtm"] or 0) + float(r["opt_premium"] or 0) - float(r["levies"] or 0) + float(r["brokerage"] or 0)
        print(f"  {r['trade_date']}  {v}  legs={r['legs']}  fut={r['fut_mtm']:>10,.2f}  opt={r['opt_premium']:>8,.2f}  lev={r['levies']:>6,.2f}  brk={r['brokerage']:>6,.2f}  eq={r['equity_cash']:>8,.2f}  setl={r['settlement']:>10,.2f}  bal={r['ledger_bal']:>10,.2f}  net={net:>10,.2f}")
    return {"month": fy_month, "days": days, "verified": verified, "net": total_net}


def rebuild_month(fy_month: str, cn_dir: Path, password: str, verify: bool = False) -> list[dict]:
    """
    Parse all notes for a single FY month. Only re-parse files whose SHA256 differs.
    If verify=True, mark each successfully parsed row as verified.
    """
    import re
    from dhan_daily_pnl import parse_note, NoteDay

    # Determine date range for this FY month
    parts = fy_month.split("-")
    fy = int(parts[0])
    mo = int(parts[1])
    if mo >= 4:
        start = date(fy, mo, 1)
        # FY month ends at month-end
        _, last_day = monthrange(fy if mo < 12 else fy + 1, mo if mo < 12 else 1)
        end = date(fy if mo < 12 else fy + 1, mo if mo < 12 else 1, last_day)
    else:
        # Jan-Mar belong to FY starting previous April
        start = date(fy, mo, 1)
        _, last_day = monthrange(fy, mo)
        end = date(fy, mo, last_day)

    cached_dates = list_cached_dates()
    notes: list[dict] = []

    print(f"\n--- Rebuilding {fy_month} ({start} to {end}) ---")
    for path in sorted(cn_dir.glob("ContractNote_*.pdf")):
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", path.name)
        if not m:
            continue
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if not (start <= d <= end):
            continue

        sha = _sha256(path)
        mtime = _mtime(path)

        if d in cached_dates:
            cached = get_cached(d)
            if cached and cached["file_sha256"] == sha:
                notes.append(cached)
                continue

        print(f"  parsing {path.name} …")
        parsed: NoteDay | None = parse_note(path)
        if not parsed:
            print(f"    WARNING: parse failed")
            continue

        note_dict = {
            "trade_date": parsed.trade_date,
            "contract_no": parsed.contract_no,
            "source_file": path.name,
            "file_sha256": sha,
            "file_mtime": mtime,
            "fy_month": fy_month,
            "legs": parsed.legs,
            "fut_mtm": round(parsed.fut_mtm, 2),
            "opt_premium": round(parsed.opt_premium, 2),
            "levies": round(parsed.levies, 2),
            "brokerage": round(parsed.brokerage, 2),
            "equity_cash": round(parsed.equity, 2),
            "pay_in": round(parsed.pay_in, 2),
            "settlement": round(parsed.settlement, 2),
            "ledger_bal": round(parsed.ledger_bal, 2),
            "trades": parsed.trades,
            "otm_expired": parsed.otm_expired,
            "itm_expired": parsed.itm_expired,
            "rows": parsed.rows,
        }
        upsert_note(note_dict, verify=verify)
        notes.append(note_dict)

    notes.sort(key=lambda x: x["trade_date"])
    return notes


def rebuild_range(since: date, until: date, cn_dir: Path, password: str, verify: bool = False) -> list[dict]:
    """Rebuild month by month, verifying each month."""
    all_notes = []
    for fy_month in list_months(since, until):
        month_notes = rebuild_month(fy_month, cn_dir, password, verify=verify)
        all_notes.extend(month_notes)
        # Auto-verify after rebuild for transparency
        verify_month(fy_month)
    return all_notes


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Dhan contract notes Supabase cache — month by month")
    ap.add_argument("--since", default="2026-10-01")
    ap.add_argument("--until", default="2026-12-08")
    ap.add_argument("--verify", action="store_true", help="Mark parsed rows as verified")
    ap.add_argument("--verify-only", action="store_true", help="Only print verification, no parsing")
    args = ap.parse_args()

    since = date.fromisoformat(args.since)
    until = date.fromisoformat(args.until)
    cn_dir = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads\Dhan_Yashima_1108852293\Contract_Notes\FY2026-27")

    init_schema()

    if args.verify_only:
        for m in list_months(since, until):
            verify_month(m)
    else:
        print(f"Rebuilding cache {since} .. {until} from {cn_dir}")
        if args.verify:
            print("Mode: VERIFY (rows will be marked verified)")
        rebuilt = rebuild_range(since, until, cn_dir, "HVXPR6879F", verify=args.verify)
        print(f"\nDone. {len(rebuilt)} notes in window.")