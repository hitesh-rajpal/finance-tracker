"""File the documents that landed in _unclassified into their proper folders."""
import re
import shutil
from datetime import date, datetime
from pathlib import Path

import pdfplumber

root = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads\5paisa_HUF_52598262")
unclass = root / "_unclassified"
contract_notes = root / "Contract Notes"
funds_fy = root / "Funds_Statements" / "FY2026-27"

PERIOD = re.compile(r"period\s+from\s+(\d{2})/(\d{2})/(\d{4})\s+To\s+(\d{2})/(\d{2})/(\d{4})", re.I)


def period_of(pdf_path: Path):
    pdf = None
    for pw in (None, "AAHHH2655H"):
        try:
            pdf = pdfplumber.open(pdf_path, password=pw) if pw else pdfplumber.open(pdf_path)
            break
        except Exception:
            pdf = None
    if pdf is None:
        return None
    try:
        text = pdf.pages[0].extract_text() or ""
    finally:
        pdf.close()
    m = PERIOD.search(text)
    if not m:
        return None
    d1, m1, y1, d2, m2, y2 = (int(x) for x in m.groups())
    return date(y1, m1, d1), date(y2, m2, d2)


moved, skipped = [], []
for f in sorted(unclass.glob("*")):
    if not f.is_file():
        continue
    name = f.name

    if name.upper().startswith("COMM_CONTRACT"):
        dest = contract_notes / name
        if dest.exists():
            skipped.append((name, "already in Contract Notes"))
            continue
        contract_notes.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(dest))
        moved.append((name, str(dest.relative_to(root))))
        continue

    if name.upper().startswith("ROF_"):
        period = period_of(f)
        if not period:
            skipped.append((name, "no period found in PDF"))
            continue
        start, end = period
        dest = funds_fy / f"Funds_SOA_{start.isoformat()}_to_{end.isoformat()}.pdf"
        if dest.exists():
            skipped.append((name, f"already have {dest.name}"))
            continue
        funds_fy.mkdir(parents=True, exist_ok=True)
        shutil.move(str(f), str(dest))
        moved.append((name, str(dest.relative_to(root))))
        continue

    skipped.append((name, "no rule"))

print("MOVED")
for src, dst in moved:
    print(f"  {src}\n    -> {dst}")
print("\nSKIPPED")
for name, why in skipped:
    print(f"  {name}: {why}")

left = [f.name for f in unclass.glob("*") if f.is_file()] if unclass.exists() else []
print("\nleft in _unclassified:", left or "none")
