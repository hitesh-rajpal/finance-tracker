"""Download pending Dhan documents from hitesh.rajpal.data@gmail.com"""
from __future__ import annotations

import argparse
import email
import imaplib
import json
import os
import re
import sys
import zipfile
from datetime import date, datetime
from email.header import decode_header
from io import BytesIO
from pathlib import Path

BASE = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads")
MANIFEST_DIR = BASE / "_catalog" / "download_runs"

DHAN_ROOT = BASE / "Dhan_Yashima_1108852293"
DHAN_SENDER = "statements@dhan.co"
DHAN_SUBJECTS = ["Dhan", "Contract Note", "Statement", "SOF", "SOS"]

ATTACHMENT_EXT = {".pdf", ".xls", ".xlsx", ".csv", ".zip"}

ROUTES = [
    (re.compile(r"contractnote", re.I), "Contract_Notes", True),
    (re.compile(r"contract[ _-]?note", re.I), "Contract_Notes", True),
    (re.compile(r"margin", re.I), "Margin_Statements", True),
    (re.compile(r"holding", re.I), "Holdings", True),
    (re.compile(r"funds[ _]?soa|funds_?statement", re.I), "Funds_Statements", True),
    (re.compile(r"ledger", re.I), "Ledger", False),
    (re.compile(r"tax", re.I), "Tax_Reports", True),
    (re.compile(r"pnl", re.I), "PnL", False),
    (re.compile(r"charges?", re.I), "Charges", False),
    (re.compile(r"dividend", re.I), "Dividend", False),
    (re.compile(r"securities", re.I), "Securities_Statements", True),
]

DATE_IN_NAME = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")

def decode_mime(value: str) -> str:
    out = []
    for chunk, enc in decode_header(value or ""):
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="ignore"))
        else:
            out.append(str(chunk))
    return "".join(out)

def clean_name(name: str) -> str:
    name = decode_mime(name).replace("\\", "_").replace("/", "_")
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    return name.strip().strip(".")

def fy_folder(d: date) -> str:
    return f"FY{d.year}-{str(d.year + 1)[-2:]}" if d.month >= 4 else f"FY{d.year - 1}-{str(d.year)[-2:]}"

def route(filename: str, when: date, subject: str = "") -> Path:
    if re.match(r"^\d{8}_(SOF_SOS|COMM_CONTRACT|CONTRACT)_", filename, re.I):
        return DHAN_ROOT / filename
    for pat, sub, use_fy in ROUTES:
        if pat.search(filename):
            folder = DHAN_ROOT / sub
            if use_fy:
                folder = folder / fy_folder(when)
            
            # Add date to filename for recurring documents to avoid collisions
            base_name = Path(filename).stem
            ext = Path(filename).suffix
            
            # Add date for recurring document types
            # Check if this is a recurring document type based on the matched pattern/folder
            recurring_folders = {"Contract_Notes", "Margin_Statements", "Holdings", "Ledger", "Funds_Statements", "Funds_Statements"}
            if sub in recurring_folders:
                # Try to extract date from subject first
                date_str = when.strftime("%Y-%m-%d")
                # Check subject for trade date
                subj_date_match = re.search(r"(\d{1,2}\s+\w+\s+\d{4}|\d{2}/\d{2}/\d{4}|\d{4}-\d{2}-\d{2})", subject)
                if subj_date_match:
                    for fmt in ("%d %b %Y", "%d/%m/%Y", "%Y-%m-%d"):
                        try:
                            subj_date = datetime.strptime(subj_date_match.group(1), fmt)
                            date_str = subj_date.strftime("%Y-%m-%d")
                            break
                        except:
                            continue
                filename = f"{base_name}_{date_str}{ext}"
            
            return folder / filename
    return DHAN_ROOT / "_unclassified" / filename

def existing_index(root: Path) -> dict[str, int]:
    idx: dict[str, int] = {}
    if not root.exists():
        return idx
    for f in root.rglob("*"):
        if f.is_file():
            idx.setdefault(f.name.lower(), f.stat().st_size)
    return idx

def filename_date(filename: str, mail_date: datetime) -> date:
    m = DATE_IN_NAME.search(filename)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m = re.search(r"(20\d{2})(\d{2})(\d{2})", filename)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return mail_date.date()

def iter_attachments(msg) -> list[tuple[str, bytes]]:
    out = []
    for part in msg.walk():
        if part.get_content_maintype() == "multipart":
            continue
        disposition = (part.get("Content-Disposition") or "")
        filename = part.get_filename()
        if not filename and "attachment" not in disposition.lower():
            continue
        if not filename:
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        name = clean_name(filename)
        if Path(name).suffix.lower() not in ATTACHMENT_EXT:
            continue
        out.append((name, payload))
    return out

def unpack_zip(name: str, payload: bytes) -> list[tuple[str, bytes]]:
    if not name.lower().endswith(".zip"):
        return [(name, payload)]
    files = []
    try:
        with zipfile.ZipFile(BytesIO(payload)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                inner = clean_name(Path(info.filename).name)
                if Path(inner).suffix.lower() in {".pdf", ".xls", ".xlsx", ".csv"}:
                    files.append((inner, zf.read(info)))
    except zipfile.BadZipFile:
        print(f"   ! {name}: not a readable zip, skipped")
    return files

def imap_search(mail: imaplib.IMAP4_SSL, since: date, sender: str, subjects: list[str]):
    ids = set()
    since_str = since.strftime("%d-%b-%Y")
    queries = [f'(SINCE "{since_str}" FROM "{sender}")']
    for subj in subjects:
        queries.append(f'(SINCE "{since_str}" FROM "{sender}" SUBJECT "{subj}")')
    for q in queries:
        try:
            status, data = mail.search(None, q)
        except Exception as exc:
            print(f"   search failed {q}: {exc}")
            continue
        if status == "OK" and data and data[0]:
            ids.update(data[0].split())
    return sorted(ids, key=lambda b: int(b))

def decode_mime(value: str) -> str:
    out = []
    for chunk, enc in decode_header(value or ""):
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="ignore"))
        else:
            out.append(str(chunk))
    return "".join(out)

def run(since: date, dry_run: bool) -> dict:
    root = DHAN_ROOT
    index = existing_index(root)
    stats = {"saved": 0, "skipped": 0, "emails": 0, "attachments": 0}
    saved_rows = []

    sender = DHAN_SENDER
    print(f"\n[Dhan] {sender}: searching since {since}")
    
    mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        mail.login("hitesh.rajpal.data@gmail.com", os.environ["DHAN_APP_PASSWORD"])
        mail.select("INBOX")
    except Exception as exc:
        print(f"Login failed: {exc}")
        return {"saved": 0, "skipped": 0, "emails": 0, "attachments": 0, "rows": []}

    ids = imap_search(mail, since, DHAN_SENDER, DHAN_SUBJECTS)
    print(f"\n[Dhan] {sender}: {len(ids)} email(s) since {since}")
    
    stats = {"saved": 0, "skipped": 0, "emails": 0, "attachments": 0}
    saved_rows = []
    index = existing_index(DHAN_ROOT)

    for mid in ids:
        status, data = mail.fetch(mid, "(RFC822)")
        if status != "OK" or not data or not data[0]:
            continue
        msg = email.message_from_bytes(data[0][1])
        stats["emails"] += 1
        subject = decode_mime(msg.get("Subject", ""))
        try:
            mail_date = email.utils.parsedate_to_datetime(msg.get("Date", "")) or datetime.now()
        except Exception:
            mail_date = datetime.now()
        attachments = iter_attachments(msg)
        if not attachments:
            continue
        print(f"  - {mail_date:%Y-%m-%d} {subject[:70]}")
        for name, payload in attachments:
            stats["attachments"] += 1
            for fname, fbytes in unpack_zip(name, payload):
                when = filename_date(fname, mail_date)
                dest = route(fname, when, subject)
                # Check if the NEW dated filename already exists
                key = dest.name.lower()
                if key in index:
                    stats["skipped"] += 1
                    print(f"      - SKIP (exists): {dest.relative_to(DHAN_ROOT)}")
                    continue
                print(f"      + {dest.relative_to(DHAN_ROOT)}  ({len(fbytes):,} bytes)")
                saved_rows.append({
                    "account": "dhan",
                    "file": str(dest),
                    "bytes": len(fbytes),
                    "email_date": mail_date.isoformat(),
                    "subject": subject,
                    "sender": DHAN_SENDER,
                })
                if not dry_run:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(fbytes)
                    index[key] = len(fbytes)
                stats["saved"] += 1
    
    mail.logout()
    return {**stats, "rows": saved_rows}

def main() -> int:
    ap = argparse.ArgumentParser(description="Download pending Dhan documents from hitesh.rajpal.data@gmail.com")
    ap.add_argument("--since", default=None, help="YYYY-MM-DD; default = 21 days ago")
    ap.add_argument("--dry-run", action="store_true", help="list what would be saved, write nothing")
    args = ap.parse_args()

    since = date.fromisoformat(args.since) if args.since else date.today().fromordinal(date.today().toordinal() - 21)
    password = os.environ.get("DHAN_APP_PASSWORD", "")
    if not password:
        import getpass
        password = getpass.getpass("Dhan Gmail App Password: ").strip()
    if not password:
        print("No password given.")
        return 2

    print(f"IMAP login as hitesh.rajpal.data@gmail.com ...")
    
    res = run(since, args.dry_run)
    
    print("\n" + "=" * 60)
    print(("DRY RUN - nothing written" if args.dry_run else "DOWNLOAD COMPLETE"))
    print(f"emails={res['emails']} attachments={res['attachments']} saved={res['saved']} skipped(existing)={res['skipped']}")
    print("=" * 60)

    if res["rows"] and not args.dry_run:
        MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
        out = MANIFEST_DIR / f"dhan_mail_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
        with out.open("w", encoding="utf-8") as fh:
            for row in res["rows"]:
                fh.write(json.dumps(row) + "\n")
        print(f"Manifest: {out}")
    return 0

if __name__ == "__main__":
    import re
    sys.exit(main())