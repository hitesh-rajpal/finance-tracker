"""Download pending broker documents from Gmail (Dhan + 5paisa).

Brokers email the documents (Dhan: statements@dhan.co, 5paisa: statements@5paisa.com).
This connects over IMAP, pulls every attachment in the date window, files each one
into the existing Email_Downloads tree (routing by filename), and skips anything
already on disk.

Usage
-----
    set GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
    python scripts/download_broker_mail.py --since 2026-11-18
    python scripts/download_broker_mail.py --since 2026-11-18 --dry-run
    python scripts/download_broker_mail.py --since 2026-11-18 --account dhan

GMAIL_USER defaults to hiteshrajpal@gmail.com. The password must be a Gmail
App Password (Google Account -> Security -> 2-Step Verification -> App passwords),
not the normal account password.
"""
from __future__ import annotations

import argparse
import email
import imaplib
import json
import os
import re
import sys
import zipfile
from datetime import date, datetime, timedelta
from email.header import decode_header
from io import BytesIO
from pathlib import Path

BASE = Path(r"C:\Users\hp\OneDrive\Personal\Investment\Grok\Investment\Email_Downloads")
MANIFEST_DIR = BASE / "_catalog" / "download_runs"

ACCOUNTS = {
    "dhan": {
        "root": BASE / "Dhan_Yashima_1108852293",
        "senders": ["statements@dhan.co"],
        "subjects": ["Dhan", "Contract Note", "Statement", "SOF", "SOS"],
    },
    "5paisa": {
        "root": BASE / "5paisa_HUF_52598262",
        "senders": ["statements@5paisa.com"],
        "subjects": ["5paisa", "Contract Note", f"52598262"],
    },
}

ATTACHMENT_EXT = {".pdf", ".xls", ".xlsx", ".csv", ".zip"}

# Filename -> (subfolder, use FY subfolder?) routing, checked in order.
ROUTES = [
    # 5paisa ships commodity notes as COMM_CONTRACT_YYYYMMDD_<client>.pdf and
    # funds statements as ROF_NSE_<client>_<yyyymmdd>.pdf — neither name says
    # "contract note" / "funds SOA", so they need explicit rules.
    (re.compile(r"^COMM[_-]?CONTRACT", re.I), "Contract Notes", False),
    (re.compile(r"^ROF[_-]", re.I), "Funds_Statements", True),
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


def route(account: str, filename: str, when: date) -> Path:
    root = ACCOUNTS[account]["root"]
    # Dhan's daily bulk files keep their original names in the account root.
    if re.match(r"^\d{8}_(SOF_SOS|COMM_CONTRACT|CONTRACT)_", filename, re.I):
        return root / filename
    # 5paisa's weekly Statement of Account of Funds arrives as
    # ROF_NSE_<client>_<yyyymmdd>.pdf where the date is the period end
    # (Saturday). Store it under the canonical Funds_SOA_<from>_to_<to>.pdf.
    rof = re.match(r"^ROF[_-].*?(20\d{2})(\d{2})(\d{2})\.pdf$", filename, re.I)
    if rof:
        end = date(int(rof.group(1)), int(rof.group(2)), int(rof.group(3)))
        start = end - timedelta(days=5)
        folder = root / "Funds_Statements" / fy_folder(end)
        return folder / f"Funds_SOA_{start.isoformat()}_to_{end.isoformat()}.pdf"

    for pat, sub, use_fy in ROUTES:
        if pat.search(filename):
            folder = root / sub
            if use_fy:
                folder = folder / fy_folder(when)
            return folder / filename
    return root / "_unclassified" / filename


def existing_index(root: Path) -> dict[str, int]:
    """filename(lower) -> size, for everything already downloaded under this account."""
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


def run(account: str, cfg: dict, mail: imaplib.IMAP4_SSL, since: date, dry_run: bool) -> dict:
    root = cfg["root"]
    index = existing_index(root)
    stats = {"saved": 0, "skipped": 0, "emails": 0, "attachments": 0}
    saved_rows = []

    for sender in cfg["senders"]:
        ids = imap_search(mail, since, sender, cfg["subjects"])
        print(f"\n[{account}] {sender}: {len(ids)} email(s) since {since}")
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
            print(f"  Â- {mail_date:%Y-%m-%d} {subject[:70]}")
            for name, payload in attachments:
                stats["attachments"] += 1
                for fname, fbytes in unpack_zip(name, payload):
                    key = fname.lower()
                    if key in index:
                        stats["skipped"] += 1
                        continue
                    when = filename_date(fname, mail_date)
                    dest = route(account, fname, when)
                    print(f"      + {dest.relative_to(root)}  ({len(fbytes):,} bytes)")
                    saved_rows.append({
                        "account": account,
                        "file": str(dest),
                        "bytes": len(fbytes),
                        "email_date": mail_date.isoformat(),
                        "subject": subject,
                        "sender": sender,
                    })
                    if not dry_run:
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(fbytes)
                        index[key] = len(fbytes)
                    stats["saved"] += 1
    return {**stats, "rows": saved_rows}


def main() -> int:
    ap = argparse.ArgumentParser(description="Download pending Dhan/5paisa documents from Gmail")
    ap.add_argument("--since", default=None, help="YYYY-MM-DD; default = 21 days ago")
    ap.add_argument("--account", choices=["all", "dhan", "5paisa"], default="all")
    ap.add_argument("--dry-run", action="store_true", help="list what would be saved, write nothing")
    args = ap.parse_args()

    since = date.fromisoformat(args.since) if args.since else date.today().fromordinal(date.today().toordinal() - 21)
    user = os.environ.get("GMAIL_USER", "hiteshrajpal@gmail.com")
    password = os.environ.get("GMAIL_APP_PASSWORD", "")
    if not password:
        import getpass
        password = getpass.getpass(f"Gmail App Password for {user}: ").strip()
    if not password:
        print("No password given.")
        return 2

    print(f"IMAP login as {user} â€¦")
    mail = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        mail.login(user, password)
    except Exception as exc:
        print(f"Login failed: {exc}")
        print("Use a Gmail App Password, not the account password.")
        return 3

    try:
        mail.select("INBOX")
        targets = ["dhan", "5paisa"] if args.account == "all" else [args.account]
        totals = {"saved": 0, "skipped": 0, "emails": 0, "attachments": 0}
        rows = []
        for acc in targets:
            res = run(acc, ACCOUNTS[acc], mail, since, args.dry_run)
            for k in totals:
                totals[k] += res[k]
            rows.extend(res["rows"])
    finally:
        try:
            mail.logout()
        except Exception:
            pass

    print("\n" + "=" * 60)
    print(("DRY RUN â€” nothing written" if args.dry_run else "DOWNLOAD COMPLETE"))
    print(f"emails={totals['emails']} attachments={totals['attachments']} "
          f"saved={totals['saved']} skipped(existing)={totals['skipped']}")
    print("=" * 60)

    if rows and not args.dry_run:
        MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
        out = MANIFEST_DIR / f"broker_mail_{datetime.now():%Y%m%d_%H%M%S}.jsonl"
        with out.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        print(f"Manifest: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
