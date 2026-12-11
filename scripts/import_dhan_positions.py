import pandas as pd
from datetime import date
from dhan_position_mtm import PositionMTM, OpenPosition

# Read the P&L CSV (skip first 6 header rows)
df = pd.read_csv(r'C:\Users\hp\Downloads\Dhan_P&L_09-09-2026_09-12-2026.csv', skiprows=6)
print('Rows:', len(df))
print('Columns:', list(df.columns))

# IMMEDIATELY filter out known summary rows by Scrip Name (BEFORE any conversion)
summary_names = ['Net P&L', 'Total', 'Gross P&L', 'NOTE : This sheet was downloaded at 12/9/2026 11:41 PM']
print(f"Before filter: {len(df)} rows")
print(f"Scrip Name unique count: {df['Scrip Name'].nunique()}")
df = df[~df['Scrip Name'].isin(summary_names)].copy()
print(f'After summary filter: {len(df)} rows')
print(f"Remaining unique names: {df['Scrip Name'].nunique()}")

# Verify Net P&L is gone
if 'Net P&L' in df['Scrip Name'].values:
    print("WARNING: Net P&L still present!")
else:
    print("Net P&L successfully removed")

# Filter out summary/total rows (non-numeric Buy Qty)
df = df[pd.to_numeric(df['Buy Qty.'], errors='coerce').notna()].copy()
print(f'After numeric filter: {len(df)} rows')

# Convert numeric columns
for col in ['Buy Qty.', 'Sell Qty.', 'Avg. Buy Price', 'Avg. Sell Price', 'Closing Price']:
    df[col] = pd.to_numeric(df[col], errors='coerce')

mtm = PositionMTM()
today = date.today().isoformat()
count = 0

for _, row in df.iterrows():
    symbol = str(row['Scrip Name']).strip()
    if not symbol or symbol.lower() == 'nan':
        continue
    
    buy_qty = float(row['Buy Qty.'])
    sell_qty = float(row['Sell Qty.'])
    net_qty = buy_qty - sell_qty
    
    if net_qty == 0:
        continue
    
    side = 'LONG' if net_qty > 0 else 'SHORT'
    qty = abs(net_qty)
    
    # Use average price based on side
    if side == 'LONG':
        avg_price = float(row['Avg. Buy Price']) if pd.notna(row['Avg. Buy Price']) else 0
    else:
        avg_price = float(row['Avg. Sell Price']) if pd.notna(row['Avg. Sell Price']) else 0
    
    close_price = float(row['Closing Price']) if pd.notna(row['Closing Price']) else 0
    
    # Lot size heuristic
    lot_size = 75
    if 'BANKNIFTY' in symbol.upper():
        lot_size = 25
    elif 'FINNIFTY' in symbol.upper():
        lot_size = 40
    elif 'NIFTY' in symbol.upper() and ('CE' in symbol.upper() or 'PE' in symbol.upper()):
        lot_size = 75
    
    pos = OpenPosition(
        trade_date=today,
        contract=symbol,
        side=side,
        qty=qty,
        avg_price=avg_price,
        close_price=close_price,
        lot_size=lot_size,
        exchange='NSE',
        notes='Imported from Dhan P&L CSV'
    )
    mtm.add_position(pos)
    count += 1

print(f'Added {count} positions')
print()
for p in mtm.get_detail(today):
    side = p['side']
    qty = p['qty']
    contract = p['contract'][:50]
    avg = p['avg_price']
    close = p['close_price']
    m = p['mtm']
    print(f'  {side:5}  {qty:>6,.0f} lots  {contract}  avg={avg:.2f}  close={close:.2f}  MTM={m:,.2f}')
print(f'  TOTAL UNREALIZED MTM: {mtm.get_mtm(today):,.2f}')