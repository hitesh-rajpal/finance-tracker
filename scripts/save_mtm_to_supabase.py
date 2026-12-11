import psycopg2
from psycopg2.extras import Json
from datetime import date
from dhan_position_mtm import PositionMTM
from dhan_notes_cache import _connect

conn = _connect()
cur = conn.cursor()

# Create MTM positions table
ddl = """
CREATE TABLE IF NOT EXISTS dhan_mtm_positions (
    id BIGSERIAL PRIMARY KEY,
    trade_date DATE NOT NULL,
    contract TEXT NOT NULL,
    side TEXT NOT NULL,           -- 'LONG' or 'SHORT'
    qty NUMERIC NOT NULL,
    avg_price NUMERIC NOT NULL,
    close_price NUMERIC NOT NULL,
    lot_size INTEGER NOT NULL DEFAULT 75,
    exchange TEXT NOT NULL DEFAULT 'NSE',
    mtm NUMERIC NOT NULL,
    notes TEXT,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE (trade_date, contract, side, avg_price)
);
CREATE INDEX IF NOT EXISTS idx_dhan_mtm_trade_date ON dhan_mtm_positions(trade_date);
"""
cur.execute(ddl)
conn.commit()
print("Table created/verified")

# Load positions from JSON store
mtm = PositionMTM()
today = date.today().isoformat()
positions = mtm.get_detail(today)

print(f"Found {len(positions)} positions for {today}")

# Upsert each position
upserted = 0
for p in positions:
    if p['mtm'] != p['mtm']:  # NaN check
        print(f"Skipping NaN MTM: {p['contract']}")
        continue
    cur.execute("""
        INSERT INTO dhan_mtm_positions (trade_date, contract, side, qty, avg_price, close_price, lot_size, exchange, mtm, notes)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (trade_date, contract, side, avg_price) DO UPDATE SET
            qty = EXCLUDED.qty,
            close_price = EXCLUDED.close_price,
            lot_size = EXCLUDED.lot_size,
            exchange = EXCLUDED.exchange,
            mtm = EXCLUDED.mtm,
            notes = EXCLUDED.notes,
            updated_at = now()
    """, (
        p['trade_date'], p['contract'], p['side'], p['qty'],
        p['avg_price'], p['close_price'], p['lot_size'],
        p['exchange'], p['mtm'], p['notes']
    ))
    upserted += 1

conn.commit()
print(f"Upserted {upserted} positions")

# Verify
cur.execute("SELECT trade_date, contract, side, qty, avg_price, close_price, mtm FROM dhan_mtm_positions WHERE trade_date = %s ORDER BY contract", (today,))
for r in cur.fetchall():
    print(f"  {r[0]}  {r[1]:40}  {r[2]:5}  {r[3]:>8}  avg={r[4]:>8.2f}  close={r[5]:>8.2f}  MTM={r[6]:>12,.2f}")

# Also show totals
cur.execute("SELECT SUM(mtm), COUNT(*) FROM dhan_mtm_positions WHERE trade_date = %s", (today,))
total_mtm, count = cur.fetchone()
print(f"\nTotal: {count} positions, MTM = {total_mtm:,.2f}")