import hmac
import io
import os
import re
import uuid
from datetime import date
from pathlib import Path

import pandas as pd
import plotly.express as px
import psycopg2.extras
import streamlit as st

from core.storage import (
    init_db, upsert_transactions, fetch_all, make_txn_id, delete_transactions, delete_all,
    ensure_account, get_account_master, update_account, update_transaction,
    save_rule, get_rules, delete_rule, ensure_party, get_party_master, delete_party, rename_party,
    save_rate_change, get_rate_changes, delete_rate_change,
    save_upload_batch, get_upload_batches, save_upload_matches, get_upload_matches,
    delete_upload_batch, get_batch_transactions,
    save_statement_profile, get_pdf_passwords, delete_pdf_password,
    save_expense_claim, get_expense_claims, mark_claim_given_to_accounts, delete_expense_claim,
    save_claim_payment, get_claim_payments, delete_claim_payment,
    save_investment_policy, get_investment_policies, save_investment_snapshot,
    get_investment_snapshots, get_investment_snapshot_funds, delete_investment_snapshot,
    get_latest_note_scans, get_note_scan_days, get_note_scan_runs,
    get_cc_statement_cycles,
    get_conn,
)
from core.categorize import categorize, apply_correction, is_office_for_category
from core import reports
from core import financial_rules as fr
from core import auth
from core import file_storage
from parsers import sms_parser, statement_parser, contract_note_parser, dhan_parser
from parsers.dhan_parser import parse_dhan_trades, parse_dhan_ledger, parse_dhan_pnl, parse_dhan_tax_pnl, pnl_to_standard_trades, tax_pnl_to_standard_trades
from core import dhan_reconcile

try:
    from streamlit_cookies_controller import CookieController
except ImportError:
    CookieController = None

st.set_page_config(page_title="Finance Tracker", layout="wide")

REMEMBER_COOKIE = "finance_tracker_remember_token"
REMEMBER_MAX_AGE = 60 * 60 * 24 * 30  # 30 days

# Full-UI access (this Streamlit app's own login) is intentionally narrower
# than "any valid Supabase Auth user" — a login created only for scoped API/
# RLS access (e.g. an external tool pushing investment snapshots) must NOT
# also be able to sign into the app itself, since the app's own DB access
# goes through a direct Postgres connection that bypasses RLS entirely and
# would hand that login everything (transactions, PDF passwords, all of it).
ALLOWED_APP_EMAILS = {"hiteshrajpal@gmail.com"}


def _email_allowed(email: str) -> bool:
    return (email or "").strip().lower() in ALLOWED_APP_EMAILS


def _legacy_password_gate():
    """Old single-shared-password check — kept only as a fallback for while
    [supabase_auth] isn't configured yet in secrets, so the deployed app
    doesn't break mid-migration to real login."""
    def on_submit():
        entered = st.session_state.get("password_input", "")
        expected = st.secrets.get("APP_PASSWORD", "")
        if expected and hmac.compare_digest(entered, expected):
            st.session_state["authenticated"] = True
        else:
            st.session_state["auth_failed"] = True

    st.caption("(Temporary fallback login — real email/password login isn't configured yet.)")
    st.text_input("Password", type="password", key="password_input", on_change=on_submit)
    if st.session_state.get("auth_failed"):
        st.error("Incorrect password.")


def require_login():
    """Gates the whole app behind real Supabase Auth email/password login
    (with a working forgot-password flow and an optional "Remember me" that
    persists across browser restarts via a cookie holding Supabase's
    refresh_token) once [supabase_auth] is set in secrets; falls back to the
    old shared-password check until then. This app is deployed to a public
    URL and holds bank/trading data, so nothing below this check should
    render for an unauthenticated visitor."""
    if st.session_state.get("authenticated"):
        return

    st.title("🔒 Finance Tracker")
    auth_cfg = st.secrets.get("supabase_auth")

    if not auth_cfg:
        _legacy_password_gate()
        st.stop()

    controller = CookieController() if CookieController else None

    # Try a silent re-login from a remembered refresh token before showing
    # the form at all. The cookie component reports its value asynchronously
    # (None on the very first script run, since the component's JS hasn't
    # loaded yet) — its real value arriving is itself what triggers the next
    # Streamlit rerun, so this check must run on EVERY rerun until we're
    # authenticated, not just once. A one-shot check (this function's first
    # version) gives up permanently before the cookie ever has a chance to
    # load, which is exactly the "remember me doesn't work" bug this fixes.
    if controller is not None:
        remembered = controller.get(REMEMBER_COOKIE)
        if remembered:
            ok, result = auth.refresh_session(auth_cfg["url"], auth_cfg["anon_key"], remembered)
            if ok and _email_allowed(result.get("user", {}).get("email", "")):
                st.session_state["authenticated"] = True
                st.session_state["user_email"] = result.get("user", {}).get("email", "")
                new_refresh = result.get("refresh_token")
                if new_refresh:
                    controller.set(REMEMBER_COOKIE, new_refresh, max_age=REMEMBER_MAX_AGE)
                st.rerun()
            elif ok:
                controller.remove(REMEMBER_COOKIE)  # valid login, but not allowed into the app UI

    def on_submit():
        email = st.session_state.get("login_email", "").strip()
        password = st.session_state.get("login_password", "")
        ok, result = auth.sign_in(auth_cfg["url"], auth_cfg["anon_key"], email, password)
        if ok and _email_allowed(result.get("user", {}).get("email", "")):
            st.session_state["authenticated"] = True
            st.session_state["user_email"] = result.get("user", {}).get("email", "")
            if st.session_state.get("remember_me") and controller is not None:
                controller.set(REMEMBER_COOKIE, result["refresh_token"], max_age=REMEMBER_MAX_AGE)
        elif ok:
            st.session_state["auth_failed"] = "This login isn't authorized for the app UI."
        else:
            st.session_state["auth_failed"] = result

    st.text_input("Email", key="login_email")
    st.text_input("Password", type="password", key="login_password", on_change=on_submit)
    st.checkbox("Remember me on this device", value=True, key="remember_me",
                disabled=controller is None,
                help=None if controller else "Cookie support isn't installed, so this can't persist.")
    if st.button("Log in"):
        on_submit()
    if st.session_state.get("auth_failed"):
        st.error(st.session_state["auth_failed"])

    with st.expander("Forgot password?"):
        reset_email = st.text_input("Your email", key="reset_email")
        if st.button("Send reset link"):
            auth.send_password_reset(auth_cfg["url"], auth_cfg["anon_key"], reset_email.strip())
            st.success("If that email has an account, a reset link has been sent to it.")

    st.stop()


def render_logout():
    """Sidebar control to end the session and forget this device, for when
    Remember me was used and someone wants to actually log out."""
    auth_cfg = st.secrets.get("supabase_auth")
    with st.sidebar:
        if st.session_state.get("user_email"):
            st.caption(f"Logged in as {st.session_state['user_email']}")
        if st.button("Log out"):
            if auth_cfg and CookieController:
                CookieController().remove(REMEMBER_COOKIE)
            for k in ("authenticated", "user_email"):
                st.session_state.pop(k, None)
            st.rerun()


require_login()


@st.cache_resource(show_spinner=False)
def _init_db_once():
    """Run the schema DDL once per process, not on every rerun (it's ~1s of
    DDL round-trips against a remote Supabase database)."""
    init_db()


_init_db_once()
ensure_party("Office")
render_logout()


def load_df() -> pd.DataFrame:
    df = reports.to_dataframe(fetch_all())
    if df.empty:
        return df
    masters = {m["key"]: m["label"] for m in get_account_master()}
    df["account"] = df.apply(
        lambda row: masters.get(row.get("account_key"), row["account"]), axis=1
    )
    return df


def account_key_and_label(bank: str | None, account: str | None) -> tuple[str | None, str | None]:
    """Builds one normalized key regardless of source. SMS rows already fold
    the bank name into 'account' (e.g. 'Kotak XX2071'); statement/contract-note
    rows keep them separate ('Kotak' + 'XX2071'). Concatenating unconditionally
    would double up the bank name for SMS rows and split what's really the same
    account into two different keys for statement rows — so only concatenate
    when the bank name isn't already present in the account text."""
    bank = (bank or "").strip()
    account = (account or "").strip()
    if account and bank and bank.lower() not in account.lower():
        label = f"{bank} {account}"
    else:
        label = account or bank
    label = label.strip()
    return (label.lower() or None), (label or None)


def storage_cfg():
    return st.secrets.get("supabase_storage")


def one_indexed(df: pd.DataFrame) -> pd.DataFrame:
    """Row numbers starting at 1 instead of pandas' default 0-based index —
    also works around a real Streamlit quirk: hide_index=True silently does
    nothing on a data_editor with num_rows='dynamic' unless the index is
    already a clean range, so this doubles as that fix wherever it's used
    on an editable table."""
    df = df.reset_index(drop=True)
    df.index = df.index + 1
    return df


def save_rows(rows: list[dict], raw_file: tuple[str, bytes, str] | None = None) -> tuple[int, int]:
    """Normalizes rows, skips ones that match an already-recorded transaction
    (by shared reference number, else amount+direction+date), and saves the
    rest. Returns (saved_count, skipped_as_already_recorded_count). Also logs
    an upload_batches row (what/when, with counts) and, for every skipped
    row, an upload_matches row recording exactly which existing transaction
    it matched and why — visible in the Uploads tab. If raw_file is given
    (filename, bytes, content_type) and Storage is configured, the original
    uploaded file is kept there too, linked to the batch."""
    if not rows:
        return 0, 0

    for r in rows:
        has_category = bool(r.get("category"))
        has_is_office = "is_office" in r
        if not has_category:
            cat, auto_is_office = categorize(r.get("description", ""))
            r["category"] = cat
            if not has_is_office:
                r["is_office"] = auto_is_office
            r["edit_source"] = "auto"
        else:
            if not has_is_office:
                r["is_office"] = is_office_for_category(r["category"])
            r["edit_source"] = "manual" if r.get("source") == "manual" else (
                "sms_tag" if r.get("source") == "sms" else (
                    "bank_category" if r.get("source") == "statement" else "auto"
                )
            )
        r["is_office"] = bool(r.get("is_office"))
        if not r.get("parties"):
            r["parties"] = ["Office"] if r["is_office"] else []
        for p in r["parties"]:
            ensure_party(p)
        for k in ("account", "bank", "source_file", "scrip", "raw_text"):
            r.setdefault(k, None)
        for k in ("quantity", "price", "charges"):
            r.setdefault(k, None)
        r["id"] = make_txn_id(r["date"], r["amount"], r["description"], r["source"])
        key, label = account_key_and_label(r.get("bank"), r.get("account"))
        r["account_key"] = key
        if key:
            ensure_account(key, label)

    existing_df = load_df()
    matched, unmatched = reports.find_new_transactions(existing_df, rows)

    batch_id = uuid.uuid4().hex[:16]
    for r in unmatched:
        r["upload_batch_id"] = batch_id
    n = upsert_transactions(unmatched)

    file_path = None
    scfg = storage_cfg()
    if raw_file and scfg:
        filename, data, content_type = raw_file
        ok, result = file_storage.upload_file(
            scfg["url"], scfg["service_role_key"], f"{batch_id}/{filename}", data, content_type
        )
        if ok:
            file_path = result

    save_upload_batch({
        "id": batch_id,
        "source_file": rows[0].get("source_file"),
        "source_type": rows[0].get("source"),
        "parsed_count": len(rows),
        "saved_count": n,
        "skipped_count": len(matched),
        "file_storage_path": file_path,
    })
    save_upload_matches([
        {
            "id": uuid.uuid4().hex[:16],
            "batch_id": batch_id,
            "new_raw_text": m["new"].get("raw_text") or m["new"].get("description"),
            "new_amount": m["new"]["amount"],
            "new_date": m["new"]["date"],
            "matched_transaction_id": m["matched_id"],
            "match_reason": m["reason"],
        }
        for m in matched
    ])

    return n, len(matched)


def handle_password_protected_pdf(f, extract_fn, saved_passwords):
    """extract_fn(password) -> result, raising statement_parser.PasswordRequired
    on a wrong/missing password. Returns the result once extraction succeeds,
    or None while the password-entry UI is showing (caller should skip this
    file for the rest of this rerun in that case)."""
    pw_state_key = f"pw_ok_{f.name}"

    def _try(password=None):
        try:
            return extract_fn(password), None
        except statement_parser.PasswordRequired:
            return None, "needs_password"

    result, err = _try(st.session_state.get(pw_state_key))
    if not err:
        if st.session_state.get(pw_state_key):
            st.caption("🔓 Opened with a saved/entered password.")
        return result

    st.warning("This PDF needs a password to open.")
    pw_options = ["-- type a new password --"] + [p["label"] for p in saved_passwords]
    choice = st.selectbox("Use a saved password", pw_options, key=f"pwchoice_{f.name}")
    if choice != "-- type a new password --":
        match = next(p for p in saved_passwords if p["label"] == choice)
        result, err = _try(match["password"])
        if not err:
            st.session_state[pw_state_key] = match["password"]
            st.session_state[f"profile_label_{f.name}"] = choice
            st.rerun()
        else:
            st.error("That saved password didn't work for this file.")
        return None

    typed_pw = st.text_input("PDF password", type="password", key=f"pwtype_{f.name}")
    label_input = st.text_input(
        "Save this password for future statements as",
        value=f.name.rsplit(".", 1)[0], key=f"pwlabel_{f.name}",
        help="Next month's statement from this same source — pick this label from the dropdown "
             "instead of retyping the password. The bank/account you enter next will be remembered "
             "under this same label too.",
    )
    if st.button("Try this password", key=f"pwtry_{f.name}") and typed_pw:
        result, err = _try(typed_pw)
        if err:
            st.error("Incorrect password.")
        else:
            st.session_state[pw_state_key] = typed_pw
            save_label = label_input.strip() or f.name.rsplit(".", 1)[0]
            save_statement_profile(save_label, password=typed_pw)
            st.session_state[f"profile_label_{f.name}"] = save_label
            st.success(f"Password worked — saved as '{save_label}' for next time.")
            st.rerun()
    return None


def extract_bank_table(raw_bytes: bytes, password: str | None = None):
    """Generic statement extraction, with an IndusInd fallback.

    IndusInd quarterly statements put a term-deposit table (and a merged
    "Product Description" cell) before the transaction table, which makes the
    generic header heuristic pick the wrong columns.  Detect that case and use
    the IndusInd-specific parser instead.
    """
    from parsers import indusind_parser

    df = None
    try:
        df = statement_parser.extract_raw_table(raw_bytes, password=password)
        guess = statement_parser.guess_column_mapping(df)
        if guess.get("date") and (guess.get("debit") or guess.get("credit") or guess.get("amount")):
            return df
        generic_error = None
    except statement_parser.PasswordRequired:
        raise  # wrong/missing password — the UI needs to ask for it
    except Exception as exc:  # malformed table — try the stricter parser
        generic_error = exc

    try:
        indus = indusind_parser.extract_raw_like(raw_bytes, password=password)
        if not indus.empty:
            return indus
    except statement_parser.PasswordRequired:
        raise
    except Exception:
        pass

    if df is not None:
        return df
    raise generic_error  # type: ignore[misc]


if storage_cfg() and not st.session_state.get("_bucket_ensured"):
    file_storage.ensure_bucket(storage_cfg()["url"], storage_cfg()["service_role_key"])
    st.session_state["_bucket_ensured"] = True

st.title("Office Expenses, Bank & Trading Tracker")
st.caption("Data is stored in your private Supabase project — accessible only with the app password.")

# Show when this version was deployed (git commit + local build time)
import subprocess, os, datetime
def _deploy_info():
    try:
        root = os.path.dirname(os.path.abspath(__file__))
        sha = subprocess.run(["git", "-C", root, "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        when = subprocess.run(["git", "-C", root, "log", "-1", "--format=%ci", sha],
                              capture_output=True, text=True, timeout=3).stdout.strip()
        if sha and when:
            return f"v{sha} · {when}"
    except Exception:
        pass
    return f"built {datetime.datetime.now():%Y-%m-%d %H:%M}"
st.caption(_deploy_info())

# Only the selected section's code runs. Streamlit executes every st.tabs
# body on each rerun — even the hidden ones — so with 16 sections each doing
# its own DB queries / file scans / Storage calls, the app could take 40s+
# before it painted anything. This pills control reruns the script with only
# the chosen section active, so the app opens in a couple of seconds.
_TAB_LABELS = [
    "📥 Upload", "📁 Uploads", "🗂️ Note Coverage", "💳 CC Statements", "🏷️ Review & Categorize", "🏦 Accounts", "🎭 Parties",
    "🧾 Expense Claims", "📊 Reports", "📈 Trading", "🔗 Reconciliation", "🪙 Dhan Recon", "🏦 5paisa Recon",
    "💸 Fund Flow Recon", "💹 Investments", "🎯 Expected & Cross-Check", "📦 Bulk Archive Upload",
]
_active = st.pills("Section", _TAB_LABELS, default=_TAB_LABELS[0], selection_mode="single",
                   key="active_section", label_visibility="collapsed")
if _active is None:
    _active = _TAB_LABELS[0]

# ---------------------------------------------------------------- Upload ---
if _active == "📥 Upload":
    st.subheader("Bank SMS alerts")
    st.caption(
        "Upload a .txt file. Works best as forwarded-to-yourself chat text: each bank alert "
        "(can span several lines) followed by a tag reply — 'Office'/'Personal' set the "
        "office/personal split, and any other reply (e.g. 'FD', 'Cashback', 'Home Loan EMI') "
        "becomes the category directly. A .csv/.xlsx SMS-backup export also works (no tags there)."
    )
    sms_files = st.file_uploader("SMS export", type=["txt", "csv", "xlsx", "xls"],
                                  accept_multiple_files=True, key="sms_upl")
    if sms_files and st.button("Parse & save SMS"):
        total, total_skipped = 0, 0
        for f in sms_files:
            raw_bytes = f.getvalue()
            try:
                rows = sms_parser.parse_sms_file(f.name, raw_bytes)
            except ValueError as e:
                st.error(str(e))
                continue
            for r in rows:
                r["source_file"] = f.name
            n, skipped = save_rows(rows, raw_file=(f.name, raw_bytes, f.type or "text/plain"))
            total += n
            total_skipped += skipped
        msg = f"Saved {total} new SMS transactions."
        if total_skipped:
            msg += f" Skipped {total_skipped} that matched an already-recorded transaction."
        msg += " See the 📁 Uploads tab for the itemized list of exactly what was saved vs skipped, and why."
        st.success(msg)

    st.divider()
    st.subheader("Bank / Credit Card statement PDFs")
    st.caption("Same uploader for both — a savings/current account statement or a credit card statement, "
               "any bank. You'll confirm which columns mean what after it's parsed.")
    stmt_files = st.file_uploader("Bank or Credit Card statement PDF(s)", type=["pdf"],
                                   accept_multiple_files=True, key="stmt_upl")
    saved_passwords = get_pdf_passwords()
    for f in stmt_files or []:
        with st.expander(f"📄 {f.name}", expanded=True):
            raw_bytes = f.getvalue()
            df = handle_password_protected_pdf(
                f, lambda pw: extract_bank_table(raw_bytes, password=pw), saved_passwords
            )
            if df is None:
                continue
            if df.empty:
                st.warning("Couldn't detect a transaction table in this PDF. "
                           "It may be a scanned/image PDF — try exporting a text-based statement instead.")
                continue
            st.caption(f"Extracted {len(df)} row(s), numbered 1-{len(df)} below.")
            st.dataframe(one_indexed(df), use_container_width=True, height=400)
            mapping_guess = statement_parser.guess_column_mapping(df)
            cols = ["-- none --"] + list(df.columns)

            def idx(field):
                val = mapping_guess.get(field)
                return cols.index(val) if val in cols else 0

            active_label = st.session_state.get(f"profile_label_{f.name}")
            profile_options = ["-- none --"] + [p["label"] for p in saved_passwords]

            if active_label and f"bank_{f.name}" not in st.session_state:
                match = next((p for p in saved_passwords if p["label"] == active_label), None)
                if match and (match.get("bank") or match.get("account")):
                    st.session_state[f"bank_{f.name}"] = match.get("bank") or ""
                    st.session_state[f"acct_{f.name}"] = match.get("account") or ""

            def _apply_profile(_fname=f.name, _profiles=saved_passwords):
                chosen = st.session_state.get(f"profilechoice_{_fname}")
                if chosen and chosen != "-- none --":
                    match = next((p for p in _profiles if p["label"] == chosen), None)
                    if match:
                        st.session_state[f"bank_{_fname}"] = match.get("bank") or ""
                        st.session_state[f"acct_{_fname}"] = match.get("account") or ""

            default_idx = profile_options.index(active_label) if active_label in profile_options else 0
            st.selectbox(
                "Use a saved statement source (auto-fills bank/account below)",
                profile_options, index=default_idx, key=f"profilechoice_{f.name}", on_change=_apply_profile,
                help="Auto-selected once a saved password matched. Pick a different one, or leave as-is "
                     "and just save under a new label below once you type the bank/account.",
            )

            c1, c2 = st.columns(2)
            bank = c1.text_input("Bank name", key=f"bank_{f.name}",
                                  help="Use the same spelling as any existing account (Accounts tab) so they merge into one.")
            account = c2.text_input("Account/card label (e.g. XX1234)", key=f"acct_{f.name}")
            save_profile_label = st.text_input(
                "Remember this bank/account for next time as",
                value=active_label or f.name.rsplit(".", 1)[0], key=f"profilelabel_{f.name}",
                help="Next month's statement — pick this label from the dropdown above instead of "
                     "retyping the bank/account.",
            )
            c1, c2, c3, c4 = st.columns(4)
            date_col = c1.selectbox("Date column", cols, index=idx("date"), key=f"date_{f.name}")
            desc_col = c2.selectbox("Description column", cols, index=idx("description"), key=f"desc_{f.name}")
            debit_col = c3.selectbox("Debit column (or use single amount)", cols, index=idx("debit"), key=f"debit_{f.name}")
            credit_col = c4.selectbox("Credit column", cols, index=idx("credit"), key=f"credit_{f.name}")
            c1, c2, c3 = st.columns(3)
            amount_col = c1.selectbox("...OR single amount column (leave debit/credit as none)",
                                       cols, index=idx("amount"), key=f"amt_{f.name}")
            default_dir = c2.selectbox(
                "If that amount has no sign/Cr/Dr marker, treat as",
                ["debit", "credit"], key=f"dir_{f.name}",
                help="Most credit-card statements list unsigned purchase amounts — pick 'debit'. "
                     "A 'Cr'/'Dr' suffix on a specific row (e.g. '3,643.00 Cr') always overrides this.",
            )
            category_col = c3.selectbox(
                "Category column (optional)", cols, index=idx("category"), key=f"cat_{f.name}",
                help="If your statement already assigns a category per transaction (e.g. 'Restaurants', 'Fuel'), "
                     "use it directly instead of guessing from the description.",
            )

            if st.button(f"Add transactions from {f.name}", key=f"commit_{f.name}"):
                if bank.strip() and account.strip() and save_profile_label.strip():
                    save_statement_profile(save_profile_label.strip(), bank=bank.strip(), account=account.strip())
                mapping = {"date": date_col, "description": desc_col}
                if debit_col != "-- none --":
                    mapping["debit"] = debit_col
                if credit_col != "-- none --":
                    mapping["credit"] = credit_col
                if amount_col != "-- none --":
                    mapping["amount"] = amount_col
                if category_col != "-- none --":
                    mapping["category"] = category_col
                rows = statement_parser.normalize_table(df, mapping, bank or "Unknown Bank",
                                                         account or "Unknown", f.name,
                                                         default_direction=default_dir)
                n, skipped = save_rows(rows, raw_file=(f.name, raw_bytes, "application/pdf"))
                msg = f"Saved {n} new transactions from {f.name} (of {len(rows)} parsed)."
                if skipped:
                    msg += f" {skipped} already matched an existing transaction (e.g. an SMS you tagged) and were not duplicated."
                msg += " See the 📁 Uploads tab for the itemized list."
                st.success(msg)

    st.divider()
    st.subheader("🏦 Kotak savings → Axis home loan (one-click import)")
    st.caption(
        "Upload your Kotak savings statement PDFs (annual or monthly). This extracts only the "
        "`NACH-10-DR-TP ACH ABL` / `NACH-10-DR-AXIS BANK` / `CLG TO AXIS BANK LTD` debits "
        "and saves them to the database under account **Kotak 2711874925** with category **Home Loan EMI**. "
        "Do this once — the Expected & Cross-Check section will then read from the database automatically."
    )
    hl_files = st.file_uploader("Kotak savings statement PDFs for Axis HL", type=["pdf"],
                                 accept_multiple_files=True, key="kotak_hl_upl")
    hl_pw_saved = get_pdf_passwords()
    hl_pw_options = ["-- type a new password --"] + [p["label"] for p in hl_pw_saved]
    hl_pw_choice = st.selectbox("Statement password", hl_pw_options, key="kotak_hl_pw_choice")
    if hl_pw_choice != "-- type a new password --":
        hl_pw = next(p["password"] for p in hl_pw_saved if p["label"] == hl_pw_choice)
    else:
        hl_pw = st.text_input("PDF password", type="password", key="kotak_hl_pw_typed")
    if st.button("Extract & save Axis HL NACH debits", key="kotak_hl_import", type="primary"):
        if not hl_files:
            st.warning("Please upload at least one Kotak statement PDF.")
        else:
            all_rows = []
            for f in hl_files:
                rows = _axis_hl_scan_pdf(f.getvalue(), f.name, hl_pw or None)
                all_rows.extend(rows)
            if not all_rows:
                st.warning("No Axis home-loan NACH rows found in the uploaded PDFs.")
            else:
                # Convert to transaction format and save
                txn_rows = []
                for r in all_rows:
                    txn_rows.append({
                        "date": r["date"],
                        "amount": r["amount"],
                        "direction": "debit",
                        "description": r["narration"],
                        "bank": "Kotak",
                        "account": "2711874925",
                        "category": "Home Loan EMI",
                        "is_office": False,
                        "source": "statement",
                        "source_file": r["file"],
                        "account_key": "kotak 2711874925",
                    })
                n, skipped = save_rows(txn_rows)
                st.success(f"Saved {n} Axis home-loan NACH debits to the database ({skipped} already existed).")
                st.rerun()

    st.divider()
    st.subheader("Demat contract notes")
    cn_files = st.file_uploader("Contract note PDF(s)", type=["pdf"],
                                 accept_multiple_files=True, key="cn_upl")
    for f in cn_files or []:
        with st.expander(f"📄 {f.name}", expanded=True):
            raw_bytes = f.getvalue()
            result = handle_password_protected_pdf(
                f, lambda pw: contract_note_parser.extract_trade_table(raw_bytes, password=pw), saved_passwords
            )
            if result is None:
                continue
            df, meta = result
            if df.empty:
                st.warning("Couldn't detect a trade table in this PDF.")
                continue
            st.caption(f"Extracted {len(df)} row(s), numbered 1-{len(df)} below.")
            st.dataframe(one_indexed(df), use_container_width=True, height=400)
            if meta.get("net_settlement"):
                st.caption(f"Detected net settlement amount: {meta['net_settlement']:,.2f} "
                           f"on {meta.get('trade_date', 'unknown date')} — match this against your bank statement.")
            mapping_guess = contract_note_parser.guess_trade_mapping(df)
            cols = ["-- none --"] + list(df.columns)

            def idx2(field):
                val = mapping_guess.get(field)
                return cols.index(val) if val in cols else 0

            broker = st.text_input("Broker name", key=f"broker_{f.name}")
            c1, c2, c3, c4, c5 = st.columns(5)
            scrip_col = c1.selectbox("Scrip/Security", cols, index=idx2("scrip"), key=f"scrip_{f.name}")
            side_col = c2.selectbox("Buy/Sell", cols, index=idx2("side"), key=f"side_{f.name}")
            qty_col = c3.selectbox("Quantity", cols, index=idx2("quantity"), key=f"qty_{f.name}")
            price_col = c4.selectbox("Price/Rate", cols, index=idx2("price"), key=f"price_{f.name}")
            net_col = c5.selectbox("Net amount", cols, index=idx2("net_amount"), key=f"net_{f.name}")

            if st.button(f"Add trades from {f.name}", key=f"commitcn_{f.name}"):
                mapping = {k: v for k, v in {
                    "scrip": scrip_col, "side": side_col, "quantity": qty_col,
                    "price": price_col, "net_amount": net_col,
                }.items() if v != "-- none --"}
                rows = contract_note_parser.normalize_trades(df, mapping, meta, broker or "Unknown Broker", f.name)
                n, skipped = save_rows(rows, raw_file=(f.name, raw_bytes, "application/pdf"))
                msg = f"Saved {n} new trade rows from {f.name} (of {len(rows)} parsed)."
                if skipped:
                    msg += f" {skipped} already matched an existing trade row and were not duplicated."
                msg += " See the 📁 Uploads tab for the itemized list."
                st.success(msg)

    st.divider()
    st.subheader("Cash / manual entry")
    st.caption("For anything with no SMS or statement trail — cash spend, or a correction you know by hand.")
    with st.form("manual_entry_form", clear_on_submit=True):
        c1, c2, c3 = st.columns(3)
        m_date = c1.date_input("Date", value=date.today())
        m_amount = c2.number_input("Amount (₹)", min_value=0.0, step=10.0)
        m_direction = c3.selectbox("Direction", ["debit", "credit"])
        c1, c2 = st.columns(2)
        m_desc = c1.text_input("Description", placeholder="e.g. Auto fare, cash paid")
        m_category = c2.text_input("Category (optional — leave blank to auto-suggest)")
        if st.form_submit_button("Add cash transaction"):
            if not m_desc.strip():
                st.error("Add a description first.")
            else:
                row = {
                    "date": m_date.isoformat(), "amount": float(m_amount), "direction": m_direction,
                    "description": m_desc.strip(), "source": "manual", "source_file": "cash entry",
                    "bank": "Cash", "account": "Cash",
                }
                if m_category.strip():
                    row["category"] = m_category.strip()
                n, skipped = save_rows([row])
                if n:
                    st.success("Added.")
                elif skipped:
                    st.warning("This matched an existing transaction and wasn't added as a duplicate.")
                st.rerun()

# --------------------------------------------------------- Uploads tab ----
if _active == "📁 Uploads":
    st.caption(
        "Every 'Parse & save' / 'Add transactions' click, with what happened. Expand a batch to see "
        "exactly which rows were newly saved and which were skipped because they matched something "
        "already recorded (and which existing transaction, and why). Delete a batch to remove every "
        "transaction it saved."
    )
    batches = get_upload_batches()
    source_type_labels = {
        "sms": "SMS", "statement": "Bank/Credit Card statement",
        "contract_note": "Contract note", "manual": "Cash/manual entry",
    }
    if not batches:
        st.info("No uploads yet.")
    else:
        # Render a cheap summary first. The old version expanded every batch at
        # once, which meant a DB query + a Supabase Storage signed-URL request
        # for each of ~1,700 batches on every single rerun — that's what made
        # the whole app appear to hang. Now only the batch you pick is loaded.
        c1, c2, c3 = st.columns(3)
        c1.metric("Upload batches", len(batches))
        c2.metric("Rows saved", sum(b["saved_count"] or 0 for b in batches))
        c3.metric("Rows skipped", sum(b["skipped_count"] or 0 for b in batches))

        summary_df = pd.DataFrame([
            {
                "Uploaded": b["uploaded_at"],
                "File": b["source_file"] or "(unnamed)",
                "Type": source_type_labels.get(b["source_type"], b["source_type"]),
                "Parsed": b["parsed_count"],
                "Saved": b["saved_count"],
                "Skipped": b["skipped_count"],
            }
            for b in batches
        ])
        st.dataframe(summary_df, use_container_width=True, hide_index=True, height=300)

        idx = st.selectbox(
            "Inspect a batch",
            options=list(range(len(batches))),
            format_func=lambda i: (
                f"{batches[i]['uploaded_at']:%Y-%m-%d %H:%M} — {batches[i]['source_file'] or '(unnamed)'} "
                f"({source_type_labels.get(batches[i]['source_type'], batches[i]['source_type'])}) — "
                f"parsed {batches[i]['parsed_count']}, saved {batches[i]['saved_count']}, "
                f"skipped {batches[i]['skipped_count']}"
            ),
            key="uploads_inspect_idx",
        )
        b = batches[idx]
        with st.container(border=True):
            saved_rows = get_batch_transactions(b["id"]) if b["saved_count"] else []
            st.markdown(f"**✅ Saved (new) — {len(saved_rows)}:**")
            if saved_rows:
                st.dataframe(
                    one_indexed(pd.DataFrame(saved_rows)[["date", "amount", "direction", "category", "description"]]),
                    use_container_width=True,
                )
            elif b["saved_count"]:
                st.caption(f"{b['saved_count']} row(s) were saved here originally but have since been "
                           "deleted or edited elsewhere.")
            else:
                st.caption("Nothing new — every parsed row already existed.")

            st.markdown(f"**⏭️ Skipped (already recorded) — {b['skipped_count']}:**")
            if b["skipped_count"]:
                matches = get_upload_matches(b["id"])
                for m in matches:
                    reason = "same reference number" if m["match_reason"] == "reference_number" else "same amount/date"
                    st.markdown(
                        f"- Incoming ({m['new_date']}, ₹{m['new_amount']:,.2f}): "
                        f"`{(m['new_raw_text'] or '')[:120]}`\n\n"
                        f"  → matched existing transaction from **{m['matched_source'] or '?'}** "
                        f"(`{m['matched_source_file'] or '?'}`, {m['matched_date']}, "
                        f"₹{m['matched_amount']:,.2f}): `{(m['matched_description'] or '')[:120]}` "
                        f"— matched by {reason}"
                    )
            else:
                st.caption("Nothing was skipped — every parsed row was new.")

            scfg = storage_cfg()
            if b.get("file_storage_path"):
                if scfg:
                    # Only fetched for the one batch being inspected, not all of them.
                    url = file_storage.signed_url(scfg["url"], scfg["service_role_key"], b["file_storage_path"])
                    if url:
                        st.link_button("📄 Download original file", url)
                    else:
                        st.caption("Original file is saved, but couldn't generate a download link right now.")
                else:
                    st.caption("Original file is saved, but Storage isn't configured to fetch it right now.")
            elif scfg:
                st.caption("No original file kept for this upload (e.g. a cash entry, or uploaded before "
                           "file storage was added).")

            confirm_key = f"confirm_del_{b['id']}"
            confirm = st.checkbox(f"Yes, delete the {b['saved_count']} transaction(s) this batch saved"
                                   + (" and its stored file" if b.get("file_storage_path") else ""),
                                   key=confirm_key)
            if st.button("Delete this batch", key=f"del_{b['id']}", disabled=not confirm):
                if b.get("file_storage_path") and scfg:
                    file_storage.delete_file(scfg["url"], scfg["service_role_key"], b["file_storage_path"])
                delete_upload_batch(b["id"], b["source_file"])
                st.success("Batch, its transactions, and its stored file (if any) were deleted.")
                st.rerun()

# ------------------------------------------------------ CC Statements -----
if _active == "💳 CC Statements":
    st.caption(
        "Credit card statements (office/personal/suspense split) ingested into the database, "
        "per month-cycle, with a check for which cycles look like they're missing and which "
        "ingested cycles don't sum to a clean whole-rupee total (a sign of a mis-tagged or "
        "unresolved suspense item)."
    )
    CC_CARDS = ["Tata CC", "Kotak CC", "SBI BP (Octane)"]
    cycles = get_cc_statement_cycles(CC_CARDS)
    if not cycles:
        st.info("No credit card statements ingested yet.")
    else:
        from collections import defaultdict
        by_card: dict[str, list[dict]] = defaultdict(list)
        for c in cycles:
            by_card[c["bank"]].append(c)

        for card in CC_CARDS:
            card_cycles = by_card.get(card, [])
            st.subheader(card)
            if not card_cycles:
                st.warning("No statements ingested for this card yet.")
                continue

            rows = []
            for c in card_cycles:
                total = float(c["total"] or 0)
                rows.append({
                    "Cycle (month)": f"{c['month_tag'][:4]}-{c['month_tag'][4:6]}" if c["month_tag"] else "?",
                    "Transactions": c["txn_count"],
                    "Office": round(float(c["office_total"] or 0), 2),
                    "Personal": round(float(c["personal_total"] or 0), 2),
                    "Suspense": round(float(c["suspense_total"] or 0), 2),
                    "Total": round(total, 2),
                    "First txn": c["first_txn_date"],
                    "Last txn": c["last_txn_date"],
                })
            cdf = pd.DataFrame(rows).sort_values("Cycle (month)")
            st.dataframe(one_indexed(cdf), use_container_width=True)

            # Missing-month check: every calendar month between the first and
            # most recent ingested cycle for this card should have its own row.
            month_tags = sorted(c["month_tag"] for c in card_cycles if c["month_tag"])
            if len(month_tags) >= 1:
                start_y, start_m = int(month_tags[0][:4]), int(month_tags[0][4:6])
                end_y, end_m = int(month_tags[-1][:4]), int(month_tags[-1][4:6])
                expected = []
                y, m = start_y, start_m
                while (y, m) <= (end_y, end_m):
                    expected.append(f"{y:04d}{m:02d}")
                    m += 1
                    if m > 12:
                        m = 1
                        y += 1
                missing = [mt for mt in expected if mt not in month_tags]
                if missing:
                    missing_fmt = ", ".join(f"{mt[:4]}-{mt[4:6]}" for mt in missing)
                    st.error(f"⚠️ Missing cycle(s) between the earliest and latest ingested: {missing_fmt}")
                else:
                    st.success("No gaps between the earliest and latest ingested cycle.")
                st.caption(
                    "This only checks for gaps *within* the range already ingested — it can't tell you "
                    "about cycles before the earliest one here or after the latest one, since there's "
                    "nothing in the database yet to compare against for those."
                )

    st.divider()
    st.caption(
        "Note: this only covers statements that have been read and entered this way — it does not "
        "automatically know about a new statement until it's ingested the same way these were."
    )

# ---------------------------------------------------- Note Coverage tab ----
if _active == "🗂️ Note Coverage":
    st.subheader("Contract note archive — coverage")
    st.caption(
        "The scanned copy of each broker's archive is kept in Supabase, so this tab works "
        "on the deployed app even though the PDFs themselves are only on the PC. "
        "Re-run the scanner after downloading more notes; every run is kept."
    )
    scans = get_latest_note_scans()
    if not scans:
        st.info("No scan recorded yet. On the PC that holds the archive, run:")
        st.code("python scripts/note_coverage.py", language="bash")
    else:
        for scan in scans:
            st.markdown(f"### {scan.get('label') or scan['broker']}")
            rng = (
                f"{scan['range_start']} → {scan['range_end']}"
                if scan.get("range_start") else "no notes found"
            )
            st.caption(f"Downloaded range: **{rng}** · last scanned {scan['scanned_at']:%Y-%m-%d %H:%M}"
                       if hasattr(scan["scanned_at"], "strftime")
                       else f"Downloaded range: **{rng}** · last scanned {scan['scanned_at']}")

            c1, c2, c3, c4 = st.columns(4)
            c1.metric(
                "Contract notes on disk",
                f"{scan.get('note_count') or 0}",
                help=f"{scan.get('note_days') or 0} distinct dates"
                     + (f"; {scan['commodity_count']} commodity note(s)" if scan.get("commodity_count") else "")
                     + (f"; {scan['sof_sos_count']} SOF/SOS statement(s)" if scan.get("sof_sos_count") else ""),
            )
            c2.metric("Distinct note dates", f"{scan.get('note_days') or 0}")
            c3.metric("Trade days in range", f"{scan.get('expected_trade_days') or 0}")
            c4.metric("Missing (traded, no note)", f"{scan.get('missing_trade_days') or 0}",
                      delta="clear" if not scan.get("missing_trade_days") else "needs attention",
                      delta_color="normal" if not scan.get("missing_trade_days") else "inverse")
            if scan.get("quiet_weekdays"):
                st.caption(
                    f"{scan['quiet_weekdays']} quiet weekday(s) have no note and no trade "
                    "(holiday or no position) — not counted as missing."
                )

            readable = scan.get("readable")
            if readable is False:
                st.error("PDFs are password-protected and no saved password opens them. "
                         "Parsing/importing is blocked until the correct password is added.")
            elif readable is True:
                st.success("PDF password check: opens with a saved password.")
            else:
                st.caption("PDF password check: not run (no password supplied).")

            if scan.get("pending_notes"):
                st.markdown("**Pending**")
                for note in scan["pending_notes"]:
                    st.markdown(f"- {note}")

            if scan.get("pre_range_trade_days"):
                st.caption(
                    f"{scan['pre_range_trade_days']} traded date(s) sit before the earliest "
                    "downloaded note — those older notes are the pending items above."
                )

            missing = get_note_scan_days(scan["id"], "missing")
            if missing:
                st.markdown("#### Missing dates — traded, but no note on disk")
                st.dataframe(
                    pd.DataFrame([{
                        "Date": m["note_date"],
                        "Status": "MISSING",
                        "Traded": m["traded"],
                    } for m in missing]),
                    use_container_width=True, hide_index=True,
                )
            else:
                st.success("No traded date in the downloaded range is missing a note.")

            report = scan.get("report") or {}
            dups = report.get("duplicate_dates") if isinstance(report, dict) else None
            if dups:
                with st.expander(f"⚠️ {len(dups)} date(s) with more than one file"):
                    st.dataframe(
                        pd.DataFrame([{
                            "Date": d["date"],
                            "Files": ", ".join(f"{k} ×{n}" for k, n in d["counts"].items()),
                        } for d in dups]),
                        use_container_width=True, hide_index=True,
                    )

            quiet = get_note_scan_days(scan["id"], "quiet")
            if quiet:
                with st.expander(f"{len(quiet)} quiet weekday(s) — no note and no trade"):
                    st.caption("Holidays or days with no open position. These are not gaps — "
                               "there was nothing to issue a contract note for.")
                    st.dataframe(
                        pd.DataFrame([{"Date": q["note_date"]} for q in quiet]),
                        use_container_width=True, hide_index=True,
                    )

            with st.expander("All dates in this scan"):
                all_days = get_note_scan_days(scan["id"])
                all_df = pd.DataFrame([{
                    "Date": d["note_date"],
                    "Status": d["status"],
                    "Traded": d["traded"],
                    "Kinds": ", ".join(d.get("kinds") or []),
                    "Files": d.get("file_count") or 0,
                } for d in all_days])
                status_filter = st.multiselect(
                    "Status", ["present", "missing", "quiet"], default=["present", "missing", "quiet"],
                    key=f"note_status_{scan['id']}",
                )
                st.dataframe(all_df[all_df["Status"].isin(status_filter)],
                             use_container_width=True, hide_index=True)
                st.download_button(
                    "Download this scan (CSV)",
                    all_df.to_csv(index=False).encode("utf-8"),
                    file_name=f"note_coverage_{scan['broker']}_{scan['id']}.csv",
                    key=f"dl_note_{scan['id']}",
                )

            st.caption(f"Archive root scanned: `{scan.get('archive_root') or '—'}`")
            st.divider()

        st.markdown("#### Scan history")
        runs = get_note_scan_runs(30)
        st.dataframe(
            pd.DataFrame([{
                "Scanned": r["scanned_at"],
                "Broker": r["broker"],
                "Range": f"{r['range_start']} → {r['range_end']}" if r.get("range_start") else "—",
                "Notes": r.get("note_count"),
                "Trade days": r.get("expected_trade_days"),
                "Missing": r.get("missing_trade_days"),
                "Quiet": r.get("quiet_weekdays"),
                "Password": "opens" if r.get("readable") else ("blocked" if r.get("readable") is False else "—"),
            } for r in runs]),
            use_container_width=True, hide_index=True,
        )
        st.caption("To refresh after downloading more notes, run on the archive PC:")
        st.code("python scripts/note_coverage.py", language="bash")

# --------------------------------------------------------- Review tab -----
if _active == "🏷️ Review & Categorize":
    df = load_df()
    if df.empty:
        st.info("No transactions yet — upload some data first.")
    else:
        known_parties = get_party_master()
        st.caption(
            "Edit Category / Parties and hit Save — corrections are remembered for similar merchants "
            "going forward. Parties is who this relates to — 'Office' drives the office-expense reports, "
            "but you can add any name (comma-separated for more than one, e.g. 'Ram, Sham'). "
            f"Known so far: {', '.join(known_parties) if known_parties else '(none yet)'}. "
            "Particulars is a free note. Month defaults to the transaction's YYYYMM but can be changed "
            "(e.g. to book a late-cycle statement entry into the next month). Tags are freeform labels "
            "for what the spend was (comma-separated for more than one, e.g. 'Lunch, Purchased Card for "
            "Mr. abcd') — used to pick transactions when generating an expense claim in the 🧾 Expense "
            "Claims tab. Suspense is a checkbox for anything you can't classify right now — park it here "
            "and come back to it later. Delete a row with the trash icon on its left, then Save."
        )
        f1, f2, f3 = st.columns(3)
        show_uncat_only = f1.checkbox(
            "Show only Uncategorized",
            value=False,
            help="Off by default so statement uploads with a bank-given category (or an "
                 "auto-matched one) still show up here for you to review and correct.",
        )
        show_suspense_only = f2.checkbox(
            "Show suspense",
            value=False,
            help="Transactions checked as Suspense — not trackable/classifiable right now, parked "
                 "here to investigate and tag properly later.",
        )
        show_unlinked_only = f3.checkbox(
            "Show unlinked",
            value=False,
            help="Transactions with no party at all — not Office, not any person, nothing.",
        )
        active_filters = show_uncat_only or show_suspense_only or show_unlinked_only
        if active_filters:
            mask = pd.Series(False, index=df.index)
            if show_uncat_only:
                mask |= df["category"] == "Uncategorized"
            if show_suspense_only:
                mask |= df["is_suspense"]
            if show_unlinked_only:
                mask |= df["parties"].apply(lambda ps: len(ps) == 0)
            view = df[mask]
        else:
            view = df
        editable = view[["id", "date", "amount", "direction", "account", "bank",
                          "description", "category", "parties", "tags", "particulars", "month_tag",
                          "is_suspense", "source", "source_file", "edit_source"]].copy()
        editable["parties"] = editable["parties"].apply(lambda ps: ", ".join(ps))
        editable["tags"] = editable["tags"].apply(lambda ts: ", ".join(ts))
        editable["month_tag"] = editable["month_tag"].fillna(editable["date"].dt.strftime("%Y%m"))
        editable = editable.rename(columns={
            "source": "linked from", "source_file": "upload file", "edit_source": "how it was set",
            "tags": "Tags", "particulars": "Particulars", "month_tag": "Month", "is_suspense": "Suspense",
        })
        editable = one_indexed(editable)
        edited = st.data_editor(
            editable, use_container_width=True, key="editor",
            disabled=["id", "date", "amount", "direction", "account", "bank", "description",
                      "linked from", "upload file", "how it was set"],
            num_rows="dynamic",
        )
        if st.button("Save corrections"):
            removed_ids = set(editable["id"]) - set(edited["id"])
            delete_transactions(list(removed_ids))
            changed = 0
            for _, row in edited.iterrows():
                raw_parties = "" if pd.isna(row["parties"]) else str(row["parties"])
                parties = [p.strip() for p in raw_parties.split(",") if p.strip()]
                is_office = any(p.lower() == "office" for p in parties)
                for p in parties:
                    ensure_party(p)
                raw_tags = "" if pd.isna(row["Tags"]) else str(row["Tags"])
                tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
                particulars = None if pd.isna(row["Particulars"]) else str(row["Particulars"]).strip() or None
                month_tag = None if pd.isna(row["Month"]) else str(row["Month"]).strip() or None
                is_suspense = bool(row["Suspense"]) if not pd.isna(row["Suspense"]) else False
                update_transaction(row["id"], row["category"], is_office, parties, particulars, month_tag,
                                    tags, is_suspense)
                apply_correction(row["description"], row["category"], is_office)
                changed += 1
            msg = f"Updated {changed} rows."
            if removed_ids:
                msg += f" Deleted {len(removed_ids)} rows."
            st.success(msg)
            st.rerun()

        st.divider()
        with st.expander("🎭 Quick-assign parties to one transaction (pick from master list)"):
            st.caption(
                "The table above uses free-text (fast for bulk edits); this picks from your saved "
                "Parties master list instead, so there's no risk of a typo creating a near-duplicate "
                "name. Add new names in the 🎭 Parties tab first if they're not listed yet."
            )
            pick_options = {
                f"{r['date'].date()} — ₹{r['amount']:,.2f} — {r['description'][:60]}": r["id"]
                for _, r in view.iterrows()
            }
            if not pick_options:
                st.caption("No transactions in the current filter to pick from.")
            else:
                picked_label = st.selectbox("Transaction", list(pick_options.keys()), key="quick_assign_pick")
                picked_id = pick_options[picked_label]
                current = view.loc[view["id"] == picked_id, "parties"].iloc[0]
                master_now = get_party_master()
                chosen = st.multiselect("Parties", options=master_now, default=[p for p in current if p in master_now],
                                         key="quick_assign_multiselect")
                if st.button("Set parties for this transaction", key="quick_assign_save"):
                    is_office = any(p.lower() == "office" for p in chosen)
                    picked_row = view.loc[view["id"] == picked_id].iloc[0]
                    picked_particulars = None if pd.isna(picked_row["particulars"]) else picked_row["particulars"]
                    picked_month = None if pd.isna(picked_row["month_tag"]) else picked_row["month_tag"]
                    picked_tags = list(picked_row["tags"]) if picked_row["tags"] else []
                    picked_suspense = bool(picked_row["is_suspense"]) if not pd.isna(picked_row["is_suspense"]) else False
                    update_transaction(picked_id, picked_row["category"], is_office, chosen,
                                        picked_particulars, picked_month, picked_tags, picked_suspense)
                    st.success(f"Parties set to: {', '.join(chosen) if chosen else '(none)'}.")
                    st.rerun()

        st.divider()
        with st.expander("⚠️ Danger zone — delete all transactions"):
            st.caption("Useful while testing. This does not affect Account labels (Accounts tab) or "
                       "category-correction memory — only the transaction rows themselves.")
            confirm = st.checkbox("Yes, delete every transaction in the database", key="confirm_wipe")
            if st.button("Delete ALL transactions", disabled=not confirm, type="primary"):
                delete_all()
                st.success("All transactions deleted.")
                st.rerun()

# ------------------------------------------------------- Accounts tab -----
if _active == "🏦 Accounts":
    st.caption(
        "Every distinct bank/card the parsers have seen gets a row here automatically "
        "(e.g. 'kotak xx2071' the first time a Kotak x2071 transaction is parsed). "
        "Give it a real label and a type — relabeling here updates how that account shows "
        "up everywhere (Reports, Reconciliation) without touching past transactions."
    )
    masters = get_account_master()
    if not masters:
        st.info("No accounts seen yet — upload some transactions first.")
    else:
        m_df = pd.DataFrame(masters)
        m_df["account_type"] = m_df["account_type"].fillna("Unknown")
        edited_m = st.data_editor(
            m_df, use_container_width=True, hide_index=True, key="account_editor",
            disabled=["key"],
            column_config={
                "key": st.column_config.TextColumn("Internal key"),
                "label": st.column_config.TextColumn("Label", help="Shown throughout the app"),
                "account_type": st.column_config.SelectboxColumn(
                    "Type", options=["Unknown", "Bank Account", "Credit Card", "Demat/Trading", "Other"]
                ),
            },
        )
        if st.button("Save account labels"):
            for _, row in edited_m.iterrows():
                update_account(row["key"], row["label"], row["account_type"])
            st.success("Account labels updated.")
            st.rerun()

# -------------------------------------------------------- Parties tab -----
if _active == "🎭 Parties":
    st.caption(
        "The master list of names a transaction's Parties can be picked from (used in Review & "
        "Categorize). 'Office' always exists — it's what drives the office-expense reports."
    )
    known_parties = get_party_master()
    c1, c2 = st.columns([3, 1])
    new_party = c1.text_input("Add a new party", placeholder="e.g. Brother, Ram, Sham", key="new_party_input")
    if c2.button("Add", key="add_party_btn") and new_party.strip():
        ensure_party(new_party.strip())
        st.success(f"Added '{new_party.strip()}'.")
        st.rerun()

    if not known_parties:
        st.info("No parties yet — add one above, or tag a transaction with one in Review & Categorize.")
    else:
        df_all = load_df()
        counts = reports.party_breakdown(df_all) if not df_all.empty else pd.DataFrame()
        count_map = dict(zip(counts["party"], counts["count"])) if not counts.empty else {}
        for name in known_parties:
            c1, c2, c3 = st.columns([3, 2, 1])
            c1.write(f"**{name}**")
            c2.caption(f"{count_map.get(name, 0)} transaction(s)")
            if name.lower() != "office" and c3.button("Remove", key=f"rm_party_{name}"):
                delete_party(name)
                st.success(f"Removed '{name}' from the list (past transactions keep the tag).")
                st.rerun()

        with st.expander("Rename a party (updates past transactions too)"):
            rename_from = st.selectbox("Rename", known_parties, key="rename_from")
            rename_to = st.text_input("To", key="rename_to")
            if st.button("Rename", key="rename_btn") and rename_to.strip():
                rename_party(rename_from, rename_to.strip())
                st.success(f"Renamed '{rename_from}' to '{rename_to.strip()}' everywhere.")
                st.rerun()

# ------------------------------------------------- Expense Claims tab -----
if _active == "🧾 Expense Claims":
    df = load_df()
    if df.empty:
        st.info("No transactions yet — upload some data first.")
    else:
        st.subheader("Generate a new expense claim statement")
        st.caption(
            "Pick the transactions to include (unclaimed office debits by default), then Generate — "
            "this saves a claim record and builds an Excel you can hand to accounts. Tag transactions "
            "first in 🏷️ Review & Categorize (e.g. 'Lunch', 'Purchased Card for Mr. abcd') if you want "
            "that context on the statement."
        )

        claims = get_expense_claims()
        already_claimed_ids = {tid for c in claims for tid in (c["transaction_ids"] or [])}

        c1, c2, c3 = st.columns(3)
        min_d, max_d = df["date"].min().date(), df["date"].max().date()
        start = c1.date_input("From", value=min_d, key="claim_start")
        end = c2.date_input("To", value=max_d, key="claim_end")
        office_only = c3.checkbox("Office-tagged only", value=True, key="claim_office_only")

        pool = reports.filter_range(df, start, end)
        pool = pool[pool["direction"] == "debit"]
        if office_only:
            pool = pool[pool["is_office"]]
        include_claimed = st.checkbox("Include transactions already on another claim", value=False,
                                       key="claim_include_claimed")
        if not include_claimed:
            pool = pool[~pool["id"].isin(already_claimed_ids)]

        if pool.empty:
            st.caption("No matching transactions in this range.")
        else:
            picker = pool[["id", "date", "amount", "account", "bank", "category", "tags",
                            "particulars", "description"]].copy()
            picker["tags"] = picker["tags"].apply(lambda ts: ", ".join(ts) if ts else "")
            picker.insert(0, "Include", True)
            picker = one_indexed(picker)
            picked = st.data_editor(
                picker, use_container_width=True, key="claim_picker",
                disabled=["id", "date", "amount", "account", "bank", "category", "tags",
                          "particulars", "description"],
            )
            chosen = picked[picked["Include"]]
            st.metric("Selected total", f"₹{chosen['amount'].sum():,.2f}" if not chosen.empty else "₹0.00")
            default_label = f"Claim {start} to {end}"
            label = st.text_input("Claim label", value=default_label, key="claim_label")
            if st.button("Generate claim & Excel", disabled=chosen.empty):
                txn_ids = chosen["id"].tolist()
                total = float(chosen["amount"].sum())
                claim_id = uuid.uuid4().hex[:16]
                save_expense_claim({
                    "id": claim_id, "label": label, "transaction_ids": txn_ids, "total_amount": total,
                })
                detail_cols = ["date", "amount", "account", "bank", "category", "tags", "particulars", "description"]
                detail = chosen[detail_cols].sort_values("date")
                buf = io.BytesIO()
                with pd.ExcelWriter(buf, engine="openpyxl") as xw:
                    detail.to_excel(xw, sheet_name="Detail", index=False)
                    pd.DataFrame([{"Label": label, "Total": total, "Count": len(txn_ids),
                                    "Generated": date.today().isoformat()}]).to_excel(
                        xw, sheet_name="Summary", index=False)
                st.session_state["last_claim_excel"] = buf.getvalue()
                st.session_state["last_claim_filename"] = f"{label.replace(' ', '_')}.xlsx"
                st.success(f"Claim '{label}' generated — {len(txn_ids)} transaction(s), ₹{total:,.2f}.")
                st.rerun()

        if st.session_state.get("last_claim_excel"):
            st.download_button("Download last generated claim (Excel)", st.session_state["last_claim_excel"],
                                file_name=st.session_state.get("last_claim_filename", "claim.xlsx"))

        st.divider()
        st.subheader("Claims")
        if not claims:
            st.caption("No claims generated yet.")
        else:
            payments_by_id = {p["id"]: p for p in get_claim_payments()}
            claim_choice = {f"{c['label']} [{c['id'][:6]}]": c for c in claims}
            rows = []
            for c in claims:
                pay = payments_by_id.get(c["payment_id"])
                rows.append({
                    "Label": c["label"], "Created": c["created_at"], "Count": len(c["transaction_ids"] or []),
                    "Total": c["total_amount"], "Status": c["status"],
                    "Given to accounts": c["given_to_accounts_at"],
                    "Payment date": pay["payment_date"] if pay else None,
                    "Payment amount": pay["amount"] if pay else None,
                })
            st.dataframe(pd.DataFrame(rows), use_container_width=True)

            st.markdown("#### Mark a claim 'Given to Accounts'")
            generated = {k: c for k, c in claim_choice.items() if c["status"] == "Generated"}
            if generated:
                pick = st.selectbox("Claim", list(generated.keys()), key="give_to_accounts_pick")
                given_date = st.date_input("Given to accounts on", value=date.today(), key="given_date")
                if st.button("Mark 'Given to Accounts'"):
                    mark_claim_given_to_accounts(generated[pick]["id"], given_date)
                    st.success(f"'{pick}' marked as given to accounts.")
                    st.rerun()
            else:
                st.caption("No claims awaiting hand-off.")

            st.markdown("#### Record a payment (can cover more than one claim)")
            awaiting = {k: c for k, c in claim_choice.items() if c["status"] == "Given to Accounts"}
            if awaiting:
                pay_pick = st.multiselect("Claim(s) this payment covers", list(awaiting.keys()), key="pay_pick")
                pay_amount = st.number_input("Amount received", min_value=0.0, step=0.01, key="pay_amount")
                pay_date_in = st.date_input("Payment date", value=date.today(), key="pay_date")
                pay_note = st.text_input("Note (optional)", key="pay_note")
                if st.button("Record payment", disabled=not pay_pick):
                    ids = [awaiting[k]["id"] for k in pay_pick]
                    payment_id = uuid.uuid4().hex[:16]
                    save_claim_payment(
                        {"id": payment_id, "payment_date": pay_date_in, "amount": pay_amount,
                         "note": pay_note or None},
                        ids,
                    )
                    st.success(f"Payment of ₹{pay_amount:,.2f} recorded for {len(ids)} claim(s).")
                    st.rerun()
            else:
                st.caption("No claims awaiting payment.")

            st.markdown("#### Payments received")
            paid = get_claim_payments()
            if paid:
                for p in paid:
                    covered = [c["label"] for c in claims if c["payment_id"] == p["id"]]
                    pc1, pc2 = st.columns([5, 1])
                    note_suffix = f" — _{p['note']}_" if p.get("note") else ""
                    pc1.write(
                        f"₹{p['amount']:,.2f} on {p['payment_date']} — covers: "
                        f"{', '.join(covered) if covered else '(none linked)'}{note_suffix}"
                    )
                    if pc2.button("Undo", key=f"undo_pay_{p['id']}"):
                        delete_claim_payment(p["id"])
                        st.success("Payment undone; claim(s) reverted to 'Given to Accounts'.")
                        st.rerun()
            else:
                st.caption("No payments recorded yet.")

            st.markdown("#### Delete a claim")
            deletable = {k: c for k, c in claim_choice.items() if c["status"] == "Generated"}
            if deletable:
                del_pick = st.selectbox("Claim", list(deletable.keys()), key="del_claim_pick")
                if st.button("Delete claim", key="del_claim_btn"):
                    delete_expense_claim(deletable[del_pick]["id"])
                    st.success(f"Deleted '{del_pick}'.")
                    st.rerun()
            else:
                st.caption(
                    "Only claims still at 'Generated' status can be deleted, to keep the accounts "
                    "trail intact once a claim has been handed off."
                )

# -------------------------------------------------------- Reports tab -----
if _active == "📊 Reports":
    df = load_df()
    if df.empty:
        st.info("No transactions yet — upload some data first.")
    else:
        min_d, max_d = df["date"].min().date(), df["date"].max().date()
        c1, c2, c3 = st.columns(3)
        start = c1.date_input("From", value=min_d, key="rep_start")
        end = c2.date_input("To", value=max_d, key="rep_end")
        banks = sorted(df["bank"].dropna().unique().tolist())
        bank_filter = c3.multiselect("Bank/Broker", banks, default=banks)

        f = reports.filter_range(df, start, end)
        if bank_filter:
            f = f[f["bank"].isin(bank_filter) | f["bank"].isna()]

        st.markdown("### Office expense claim")
        claim = reports.office_expense_claim(f)
        if claim.empty:
            st.caption("No office-tagged expenses in this range.")
        else:
            st.dataframe(claim, use_container_width=True)
            st.metric("Total claimable", f"₹{claim['total'].sum():,.2f}")
            detail = reports.office_expense_detail(f)
            buf = io.BytesIO()
            with pd.ExcelWriter(buf, engine="openpyxl") as xw:
                claim.to_excel(xw, sheet_name="By Bank-Card", index=False)
                detail.to_excel(xw, sheet_name="Detail", index=False)
            st.download_button("Download claim as Excel", buf.getvalue(),
                                file_name=f"office_expense_claim_{start}_{end}.xlsx")

        st.markdown("### Monthly cash flow")
        flow = reports.monthly_cash_flow(f)
        if not flow.empty:
            fig = px.bar(flow, x="month", y=["credit", "debit"], barmode="group")
            st.plotly_chart(fig, use_container_width=True)
            st.dataframe(flow, use_container_width=True)

        c1, c2 = st.columns(2)
        with c1:
            st.markdown("### Expense by head (category)")
            cat = reports.category_breakdown(f)
            if not cat.empty:
                st.plotly_chart(px.pie(cat, names="category", values="total"), use_container_width=True)
                st.dataframe(cat, use_container_width=True)
        with c2:
            st.markdown("### Personal vs Office")
            pvo = reports.personal_vs_office(f)
            if not pvo.empty:
                st.plotly_chart(px.pie(pvo, names="tag", values="amount"), use_container_width=True)
                st.dataframe(pvo, use_container_width=True)

        st.markdown("### By party (who it's linked to)")
        party = reports.party_breakdown(f)
        if party.empty:
            st.caption("No transactions tagged to a party yet — add names in the Review & Categorize tab.")
        else:
            st.plotly_chart(px.bar(party, x="party", y="total"), use_container_width=True)
            st.dataframe(party, use_container_width=True)

        st.markdown("### Income analysis")
        inc = reports.income_analysis(f)
        if inc.empty:
            st.caption("No income (credit) transactions in this range.")
        else:
            st.plotly_chart(px.bar(inc, x="month", y="amount", color="category"), use_container_width=True)
            st.dataframe(inc, use_container_width=True)

        # ---- Portfolio value (mark-to-market from investment snapshots) ----
        st.divider()
        st.markdown("### 💼 Portfolio Value (mark-to-market from 💹 Investments tab)")
        st.caption(
            "⚠️ **This is NOT live Dhan/5paisa data.** It uses the snapshots you manually record "
            "in the 💹 Investments tab (ULIP/MF fund NAVs, Dhan equity holdings value, "
            "Dhan ledger/margin balance). The 'Equity (Dhan)' and 'Ledger/Margin (Dhan)' rows "
            "below come from those snapshots' policy labels — they do NOT include Dhan's "
            "real-time 'Available Balance / Blocked Payout / Collateral / SOD / Receivable / "
            "Utilized / Withdrawable' ledger breakdown. Those are margin-account sub-balances, "
            "not fund values, and are already reflected in the ledger balance snapshot."
        )
        use_snapshots = st.toggle("Use Investment snapshots for current value", value=True, key="rep_use_inv")
        if use_snapshots:
            try:
                with get_conn() as _conn:
                    with _conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as _cur:
                        _cur.execute("""
                            SELECT DISTINCT ON (p.key)
                                   p.key, p.label, p.insurer, p.policy_type,
                                   p.total_invested, s.as_of_date, s.total_value, s.source
                            FROM investment_policies p
                            JOIN investment_value_snapshots s ON s.policy_key = p.key
                            ORDER BY p.key, s.as_of_date DESC
                        """)
                        latest_snaps = _cur.fetchall()
            except Exception as e:
                st.error(f"Couldn't load investment snapshots: {e}")
                latest_snaps = []

            if not latest_snaps:
                st.info("No investment snapshots recorded yet — add one in the 💹 Investments tab.")
            else:
                inv_df = pd.DataFrame(latest_snaps)
                for col in ("total_invested", "total_value"):
                    inv_df[col] = pd.to_numeric(inv_df[col], errors="coerce").fillna(0.0)

                def bucket(policy_type: str, label: str) -> str:
                    t = (policy_type or "").lower()
                    l = label.lower()
                    if "equity" in l or "etf" in l or "holdings" in l:
                        return "Equity (Dhan)"
                    if "ledger" in l or "margin" in l:
                        return "Ledger / Margin Balance (Dhan)"
                    if "pf" in l:
                        return "Provident Fund"
                    if "ulip" in t or "life" in t:
                        return "ULIP / Insurance"
                    return "Other"

                inv_df["Bucket"] = inv_df.apply(
                    lambda r: bucket(r.get("policy_type"), r.get("label") or ""), axis=1
                )
                inv_df["Gain"] = inv_df["total_value"] - inv_df["total_invested"]

                # Headline numbers per bucket
                by_bucket = inv_df.groupby("Bucket").agg(
                    value=("total_value", "sum"), invested=("total_invested", "sum"),
                ).reset_index()
                by_bucket["Gain"] = by_bucket["value"] - by_bucket["invested"]

                k1, k2, k3, k4 = st.columns(4)
                eq_row = by_bucket[by_bucket["Bucket"].str.contains("Equity", case=False, na=False)]
                led_row = by_bucket[by_bucket["Bucket"].str.contains("Ledger", case=False, na=False)]
                k1.metric("Total Portfolio", f"₹{inv_df['total_value'].sum():,.0f}")
                k2.metric("Equity (Dhan)", f"₹{(eq_row['value'].sum() if not eq_row.empty else 0):,.0f}")
                k3.metric("Ledger / Margin (Dhan)", f"₹{(led_row['value'].sum() if not led_row.empty else 0):,.0f}")
                k4.metric("Unrealised Gain", f"₹{inv_df['Gain'].sum():,.0f}")

                st.markdown("#### Latest snapshot per policy")
                show_df = inv_df[["label", "insurer", "policy_type", "Bucket",
                                  "total_invested", "total_value", "Gain", "as_of_date", "source"]].rename(columns={
                    "label": "Policy", "insurer": "Insurer", "policy_type": "Type",
                    "total_invested": "Invested", "total_value": "Current Value",
                    "as_of_date": "As of", "source": "Source",
                }).sort_values("Bucket")
                st.dataframe(
                    show_df, use_container_width=True, hide_index=True,
                    column_config={
                        "Invested": st.column_config.NumberColumn("Invested", format="₹{:,.0f}"),
                        "Current Value": st.column_config.NumberColumn("Current Value", format="₹{:,.0f}"),
                        "Gain": st.column_config.NumberColumn("Gain", format="₹{:,.0f}"),
                        "As of": st.column_config.DateColumn("As of"),
                    },
                )

                st.markdown("#### By bucket")
                bb = by_bucket.rename(columns={"value": "Current Value", "invested": "Invested"})
                st.dataframe(
                    bb, use_container_width=True, hide_index=True,
                    column_config={
                        "Current Value": st.column_config.NumberColumn("Current Value", format="₹{:,.0f}"),
                        "Invested": st.column_config.NumberColumn("Invested", format="₹{:,.0f}"),
                        "Gain": st.column_config.NumberColumn("Gain", format="₹{:,.0f}"),
                    },
                )
        else:
            st.caption("Toggle is off — showing cash-flow reports only (transactions table).")

# -------------------------------------------------------- Trading tab -----
if _active == "📈 Trading":
    df = load_df()
    trades = df[df["source"] == "contract_note"] if not df.empty else df
    if trades.empty:
        st.info("No contract notes uploaded yet.")
    else:
        st.markdown("### Trade summary by scrip")
        st.dataframe(reports.trading_summary(df), use_container_width=True)
        st.markdown("### All trade rows")
        st.dataframe(
            trades[["date", "scrip", "direction", "quantity", "price", "amount", "bank", "source_file"]],
            use_container_width=True,
        )

# --------------------------------------------------- Reconciliation tab ---
if _active == "🔗 Reconciliation":
    df = load_df()
    if df.empty:
        st.info("No transactions yet.")
    else:
        st.caption("Statement entries with no matching tagged SMS within 2 days / exact amount — "
                   "these are transactions you haven't Office/Personal-tagged, grouped by account "
                   "so you can see which account still needs SMS forwarded+tagged for it.")
        unmatched = reports.unmatched_between_sms_and_statement(df)
        if unmatched.empty:
            st.success("Nothing to flag (or you haven't uploaded both SMS and statement data yet).")
        else:
            st.markdown("### By account")
            by_account = (
                unmatched.groupby("account", dropna=False)["amount"]
                .agg(total="sum", count="count")
                .reset_index()
                .sort_values("total", ascending=False)
            )
            st.dataframe(by_account, use_container_width=True)
            st.markdown("### Detail")
            st.dataframe(unmatched[["date", "amount", "direction", "description", "account", "bank"]],
                        use_container_width=True)

# ------------------------------------------------------- Dhan Recon tab ---
if _active == "🪙 Dhan Recon":
    st.caption(
        "Dhan reconciliation: Trade History (CSV) + Ledger (Excel) — matches daily trade P&L to ledger, "
        "tracks open positions from buy/sell history, and reconciles fund deposits/withdrawals. "
        "If you don't have Trade History CSV, you can use P&L (.xls) + Tax P&L (.xls) as a fallback "
        "(Equity trades from Tax P&L have dates; F&O from P&L gives positions & realized P&L)."
    )
    
    st.markdown("#### Option 1: Trade History CSV + Ledger Excel (preferred)")
    c1, c2 = st.columns(2)
    with c1:
        trades_file = st.file_uploader("Trade History CSV", type=["csv"], key="dhan_trades_file")
    with c2:
        ledger_file = st.file_uploader("Ledger Statement (Excel)", type=["xls", "xlsx"], key="dhan_ledger_file")
    
    if st.button("Run Trade History Reconciliation", key="dhan_trades_run") and trades_file and ledger_file:
        # Parse files from uploaded bytes
        trades_bytes = trades_file.getvalue()
        ledger_bytes = ledger_file.getvalue()
        
        # Save to temp files for parsing (parsers expect file paths)
        import tempfile
        with tempfile.NamedTemporaryFile(suffix='.csv', delete=False) as tf:
            tf.write(trades_bytes)
            trades_path = tf.name
        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as lf:
            lf.write(ledger_bytes)
            ledger_path = lf.name
        
        try:
            from core.dhan_reconcile import run_dhan_reconciliation
            result = run_dhan_reconciliation(
                trades_path=trades_path,
                ledger_path=ledger_path,
            )
            st.session_state["dhan_trades_results"] = result
        finally:
            import os
            os.unlink(trades_path)
            os.unlink(ledger_path)
    
    st.divider()
    
    st.markdown("#### Option 2: P&L (.xls) + Tax P&L (.xls) + Ledger Excel (fallback)")
    st.caption(
        "Upload Dhan P&L (.xls) for F&O positions/realized P&L, "
        "Tax P&L (.xls) for Equity trades with dates, and Ledger Excel for fund movements. "
        "Note: P&L F&O data has no per-trade dates — uses contract info; "
        "Tax P&L equity trades have buy/sell dates."
    )
    c3, c4, c5 = st.columns(3)
    with c3:
        pnl_file = st.file_uploader("P&L Statement (.xls)", type=["xls"], key="dhan_pnl_file")
    with c4:
        tax_pnl_file = st.file_uploader("Tax P&L Statement (.xls)", type=["xls"], key="dhan_tax_pnl_file")
    with c5:
        ledger_file2 = st.file_uploader("Ledger Statement (Excel)", type=["xls", "xlsx"], key="dhan_ledger_file2")
    
    if st.button("Run Recon from P&L/Tax P&L", key="dhan_pnl_run") and ledger_file2:
        import tempfile
        ledger_bytes = ledger_file2.getvalue()
        with tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False) as lf:
            lf.write(ledger_bytes)
            ledger_path = lf.name
        
        # Parse P&L and Tax P&L if provided
        trades_list = []
        if pnl_file:
            with tempfile.NamedTemporaryFile(suffix='.xls', delete=False) as pf:
                pf.write(pnl_file.getvalue())
                pnl_path = pf.name
            pnl_result = parse_dhan_pnl(pnl_path)
            trades_list.append(pnl_to_standard_trades(pnl_result))
            os.unlink(pnl_path)
        
        if tax_pnl_file:
            with tempfile.NamedTemporaryFile(suffix='.xls', delete=False) as tf:
                tf.write(tax_pnl_file.getvalue())
                tax_path = tf.name
            tax_result = parse_dhan_tax_pnl(tax_path)
            trades_list.append(tax_pnl_to_standard_trades(tax_result))
            os.unlink(tax_path)
        
        if trades_list:
            import pandas as pd
            trades_df = pd.concat(trades_list, ignore_index=True)
            with tempfile.NamedTemporaryFile(suffix='.csv', delete=False) as tf:
                trades_df.to_csv(tf.name, index=False)
                trades_path = tf.name
            
            try:
                from core.dhan_reconcile import run_dhan_reconciliation
                result = run_dhan_reconciliation(
                    trades_path=trades_path,
                    ledger_path=ledger_path,
                )
                st.session_state["dhan_trades_results"] = result
                st.success(f"Reconciliation complete using P&L/Tax P&L data ({len(trades_df)} trades).")
            finally:
                import os
                os.unlink(trades_path)
                os.unlink(ledger_path)
        else:
            st.error("Provide at least one of P&L or Tax P&L file.")
            os.unlink(ledger_path)
    
    # Display results
    if "dhan_trades_results" in st.session_state:
        result = st.session_state["dhan_trades_results"]
        s = result.summary
        
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Ledger Date Range", s["ledger_date_range"])
        m2.metric("Trades Date Range", s["trades_date_range"])
        m3.metric("Total Trades", s["total_trades"])
        m4.metric("Open Positions", s["open_positions"])
        
        m5, m6, m7, m8 = st.columns(4)
        m5.metric("Trade-Ledger Matched", s["trade_ledger_matched"])
        m6.metric("In Ledger Only", s["trade_ledger_in_ledger_only"])
        m7.metric("Equity Matches", s["equity_matches"])
        m8.metric("Derivative Matches", s["derivative_matches"])
        
        m9, m10, m11, m12 = st.columns(4)
        m9.metric("Fund Deposits", s["total_fund_deposits"])
        m10.metric("Fund Withdrawals", s["total_fund_withdrawals"])
        m11.metric("Total Deposited", f"₹{s['total_deposited']:,.2f}")
        m12.metric("Total Withdrawn", f"₹{s['total_withdrawn']:,.2f}")
        
        st.markdown("### Trade vs Ledger Match (Daily)")
        match_df = result.trade_ledger_match
        st.dataframe(
            match_df.style.map(
                lambda v: "background-color:#4caf5033" if v == "MATCHED"
                else ("background-color:#f4433633" if v == "IN LEDGER ONLY" else ""),
                subset=["match_status"]
            ),
            use_container_width=True,
        )
        
        # Show mismatches
        mismatches = match_df[
            (match_df['match_status'] == 'MATCHED') & (~match_df['amount_match'])
        ]
        if len(mismatches) > 0:
            st.markdown("### Amount Mismatches (within ₹1 tolerance)")
            st.dataframe(mismatches[['date', 'segment', 'net_value', 'ledger_net', 'diff']], use_container_width=True)
        
        st.markdown("### Fund Movements (Funds Deposited / Withdrawn only)")
        st.caption("This shows only 'Funds Deposited' and 'Funds Withdrawal' rows from the Dhan ledger. "
                   "It does NOT include Dhan's margin sub-balances (Available Balance, Blocked Payout, "
                   "Collateral, SOD, Receivable, Utilized, Withdrawable) — those are ledger accounting "
                   "breakdowns, not cash movements.")
        st.dataframe(result.fund_movements, use_container_width=True)
        
        st.markdown("### Current Open Positions")
        st.dataframe(result.positions, use_container_width=True)
        
        st.markdown("### DP Charges")
        st.dataframe(result.dp_charges, use_container_width=True)

# ---------------------------------------------------- 5paisa Recon tab ---
if _active == "🏦 5paisa Recon":
    st.caption(
        "Upload a batch of 5paisa contract note PDFs + the 5paisa ledger statement (xlsx). "
        "Checks every day's contract note total (equity/F&O + commodity summed) against the "
        "ledger's Bill-FNO/Bill-Cash/Bill-Commodities rows, and chains B/F opening prices to "
        "the prior note day's closing price. A sign anomaly means the note's Net Amount line "
        "disagrees with its own Payin/Payout Obligation line (which matches the ledger)."
    )

    # Two 5paisa accounts: HUF (52598262) and Individual (54069875)
    fp_account = st.radio("5paisa account", ["HUF (52598262)", "Individual (54069875)"], key="fp_account", horizontal=True)

    # Choose input method
    fp_mode = st.radio("Input method", ["Upload files", "Use archived files (Supabase)"], key="fp_mode", horizontal=True)

    fp_pw_saved = get_pdf_passwords()
    pw_options = ["-- type a new password --"] + [p["label"] for p in fp_pw_saved]
    pw_choice = st.selectbox("Contract note password", pw_options, key="fp_pw_choice")
    if pw_choice != "-- type a new password --":
        fp_password = next(p["password"] for p in fp_pw_saved if p["label"] == pw_choice)
    else:
        pw_label = "HUF PAN (AAHHH2655H)" if fp_account.startswith("HUF") else "Individual PAN"
        fp_password = st.text_input(f"Password ({pw_label})", type="password", key="fp_pw_typed")
        save_label = st.text_input("Save as label for next time (optional)", key="fp_pw_label")
        if save_label and fp_password:
            save_statement_profile(save_label, password=fp_password)

    if fp_mode == "Upload files":
        c1, c2 = st.columns(2)
        with c1:
            fp_cn_files = st.file_uploader(
                "Contract note PDFs (select all at once — includes CommodityContract_*.pdf)",
                type=["pdf"], accept_multiple_files=True, key="fp_cn_files",
            )
        with c2:
            fp_ledger_file = st.file_uploader("Ledger statement (.xlsx)", type=["xlsx"], key="fp_ledger_file")

        run_disabled = not (fp_cn_files and fp_ledger_file and fp_password)
        run_label = "Run reconciliation"
    else:
        # Use archived files
        st.info("Using contract notes already uploaded to Supabase Storage. "
                "The ledger file still needs to be uploaded (not archived yet).")
        fp_ledger_file = st.file_uploader("Ledger statement (.xlsx)", type=["xlsx"], key="fp_ledger_file_archive")
        
        # Show what's available in archive
        if storage_cfg():
            from core.storage import get_upload_batches
            batches = get_upload_batches()
            archive_batches = [b for b in batches if b.get("source_type", "").startswith("contract_note_archive:")]
            huf_count = sum(1 for b in archive_batches if "5paisa_huf" in b.get("source_type", "") or "5paisa" in b.get("source_file", "").lower())
            ind_count = sum(1 for b in archive_batches if "5paisa_ind" in b.get("source_type", ""))
            account_label = "5paisa_huf" if fp_account.startswith("HUF") else "5paisa_ind"
            relevant = [b for b in archive_batches if account_label in b.get("source_type", "")]
            st.caption(f"📦 Archive has **{len(relevant)} batch(es)** for {fp_account} (contract notes)")
            with st.expander("Show archive batches"):
                for b in relevant[:20]:
                    st.write(f"- {b.get('source_file')} — {b.get('file_storage_path')} ({b.get('uploaded_at')})")
        
        run_disabled = not (fp_ledger_file and fp_password)
        run_label = "Run reconciliation from archive"

    if st.button(run_label, key="fp_run", disabled=run_disabled) and fp_password:
            from parsers import fivepaisa_parser as fp_parser
            from core import fivepaisa_reconcile as fp_recon
            notes: dict[str, list[dict]] = {}
            parse_errors = []

            if fp_mode == "Upload files":
                # Parse uploaded files (use parse_contract_notes for multi-note PDFs)
                for f in fp_cn_files:
                    try:
                        notes_list = fp_parser.parse_contract_notes(f.getvalue(), password=fp_password)
                    except fp_parser.PasswordRequired:
                        parse_errors.append(f"{f.name}: wrong password")
                        continue
                    if not notes_list:
                        parse_errors.append(f"{f.name}: no contract notes found")
                        continue
                    for note in notes_list:
                        if not note["trade_date"]:
                            parse_errors.append(f"{f.name}: couldn't find a trade date — skipped")
                            continue
                        notes.setdefault(note["trade_date"], []).append(note)
            else:
                # Download and parse from Supabase archive
                if not storage_cfg():
                    st.error("Supabase Storage not configured.")
                    notes = {}
                else:
                    from core.storage import get_upload_batches
                    from core import file_storage
                    storage = storage_cfg()
                    batches = get_upload_batches()
                    account_label = "5paisa_huf" if fp_account.startswith("HUF") else "5paisa_ind"
                    archive_batches = [
                        b for b in batches 
                        if b.get("source_type", "").startswith("contract_note_archive:") 
                        and account_label in b.get("source_type", "")
                    ]
                    if not archive_batches:
                        st.error(f"No archived contract notes found for {fp_account}.")
                    else:
                        progress = st.progress(0, text="Downloading & parsing archived notes...")
                        total_files = 0
                        for i, batch in enumerate(archive_batches):
                            folder_path = b.get("file_storage_path", "")
                            if not folder_path:
                                continue
                            # List files in this folder - we need to get all files under this prefix
                            # For now, we'll use the fact that each batch represents one day's files
                            # and the batch was uploaded with a folder path
                            pass  # We'll implement file listing below
                        
                        # Actually, we need a different approach - list all files in the contract_notes/5paisa_huf/ prefix
                        import requests
                        from urllib.parse import quote
                        
                        def _headers(service_key):
                            return {"Authorization": f"Bearer {service_key}", "apikey": service_key}
                        
                        prefix = f"contract_notes/{account_label}/"
                        try:
                            resp = requests.get(
                                f"{storage['url']}/storage/v1/object/list/{file_storage.BUCKET}",
                                headers={**_headers(storage['service_role_key']), "Content-Type": "application/json"},
                                json={"prefix": prefix, "limit": 10000},
                                timeout=30,
                            )
                            if resp.status_code == 200:
                                files = resp.json()
                                total_files = len(files)
                                for idx, f in enumerate(files):
                                    path = f.get("name", "")
                                    if not path or not path.endswith(".pdf"):
                                        continue
                                    progress.progress((idx + 1) / total_files, text=f"Parsing {path} ({idx+1}/{total_files})")
                                    data = file_storage.download_file(storage['url'], storage['service_role_key'], path)
                                    if data:
                                        try:
                                            notes_list = fp_parser.parse_contract_notes(data, password=fp_password)
                                            for note in notes_list:
                                                if note["trade_date"]:
                                                    notes.setdefault(note["trade_date"], []).append(note)
                                        except fp_parser.PasswordRequired:
                                            parse_errors.append(f"{path}: wrong password")
                                        except Exception as e:
                                            parse_errors.append(f"{path}: {type(e).__name__}")
                            else:
                                st.error(f"Failed to list archive files: {resp.text}")
                        except Exception as e:
                            st.error(f"Archive access error: {e}")
                        progress.empty()

                    if parse_errors:
                        st.warning("Some files had issues:\n" + "\n".join(f"- {e}" for e in parse_errors[:20]))

                    if notes:
                        # The archive has a few `_alt_` downloads of the same note; counting
                        # both doubles that day's total and looks like a ledger mismatch.
                        before = sum(len(v) for v in notes.values())
                        notes = fp_recon.dedupe_notes(notes)
                        after = sum(len(v) for v in notes.values())
                        if after < before:
                            st.caption(f"Ignored {before - after} duplicate copy/copies of the same contract note.")
                        ledger_df = fp_parser.parse_ledger(fp_ledger_file.getvalue())
                        ledger_table = fp_recon.ledger_match_table(notes, ledger_df)
                        continuity_table = fp_recon.bfcf_continuity_table(notes)
                        closed_position_table = fp_recon.closed_position_table(notes)
                        summary = fp_recon.summarize(ledger_table, continuity_table, closed_position_table)

                        st.session_state["fp_results"] = {
                            "ledger_table": ledger_table, "continuity_table": continuity_table,
                            "closed_position_table": closed_position_table, "summary": summary,
                        }

    results = st.session_state.get("fp_results")
    if results:
        s = results["summary"]
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Days checked", s["days_checked"])
        m2.metric("Ledger mismatches", s["ledger_mismatches"], delta=f"+{s['sign_anomalies']} sign anomalies"
                   if s["sign_anomalies"] else None)
        m3.metric("B/F continuity links", s["continuity_links_checked"])
        m4.metric("B/F breaks", s["continuity_breaks"])
        m5, m6 = st.columns(2)
        m5.metric("Closed positions", s["closed_positions"], delta=f"-{s['closed_positions_unmatched']} unmatched"
                   if s["closed_positions_unmatched"] else None)
        m6.metric("Expired", s["closed_positions_expired"])

        st.markdown("### Contract note vs ledger, day by day")
        lt = results["ledger_table"]
        # Pagination for performance
        lt_page_size = 50
        lt_total = len(lt)
        lt_n_pages = (lt_total + lt_page_size - 1) // lt_page_size
        lt_page = st.number_input("Ledger page", 1, max(1, lt_n_pages), 1, key="lt_page") - 1
        lt_start = lt_page * lt_page_size
        lt_end = min(lt_start + lt_page_size, lt_total)
        lt_display = lt.iloc[lt_start:lt_end]
        st.caption(f"Showing {lt_start+1}-{lt_end} of {lt_total} rows")
        st.dataframe(
            lt_display.style.map(lambda v: "background-color:#4caf5033" if v == "OK"
                                 else ("background-color:#ff980033" if v == "SIGN ANOMALY"
                                       else "background-color:#f4433633" if v == "MISMATCH" else ""),
                                  subset=["status"]),
            use_container_width=True,
            height=400,
        )

        st.markdown("### B/F price continuity")
        ct = results["continuity_table"]
        if ct.empty:
            st.info("No continuing F&O positions found to check (or only one trading day uploaded).")
        else:
            breaks = ct[ct["status"] != "OK"]
            if breaks.empty:
                st.success(f"All {len(ct)} B/F links match exactly -- no dividend adjustments or errors detected.")
            else:
                st.error(f"{len(breaks)} break(s) found -- check against an actual corporate-action announcement "
                         "before assuming it's an error:")
                # Pagination for breaks
                b_page_size = 20
                b_total = len(breaks)
                b_n_pages = max(1, (b_total + b_page_size - 1) // b_page_size)
                b_page = st.number_input("Breaks page", 1, b_n_pages, 1, key="b_page") - 1
                b_start = b_page * b_page_size
                b_end = min(b_start + b_page_size, b_total)
                st.caption(f"Showing {b_start+1}-{b_end} of {b_total} breaks")
                st.dataframe(breaks.iloc[b_start:b_end], use_container_width=True)
            with st.expander("Show all links checked"):
                # Pagination for all links
                ct_page_size = 50
                ct_total = len(ct)
                ct_n_pages = max(1, (ct_total + ct_page_size - 1) // ct_page_size)
                ct_page = st.number_input("All links page", 1, ct_n_pages, 1, key="ct_page") - 1
                ct_start = ct_page * ct_page_size
                ct_end = min(ct_start + ct_page_size, ct_total)
                st.caption(f"Showing {ct_start+1}-{ct_end} of {ct_total} links")
                st.dataframe(ct.iloc[ct_start:ct_end], use_container_width=True, height=400)

        st.markdown("### Closed F&O positions — explained by a trade or expiry?")
        cpt = results["closed_position_table"]
        if cpt.empty:
            st.info("No carried F&O positions closed in this batch.")
        else:
            # Categorize
            closed_by_trade = cpt[cpt["status"].str.contains("matched to trade", na=False)]
            expired = cpt[cpt["status"].str.contains("expired", na=False)]
            unexplained = cpt[cpt["status"] == "NO CLOSING TRADE FOUND"]

            m1, m2, m3 = st.columns(3)
            m1.metric("✅ Closed by trade", len(closed_by_trade))
            m2.metric("📅 Expired (auto square-off)", len(expired))
            m3.metric("❓ Unexplained (no trade, no expiry)", len(unexplained), delta="investigate" if len(unexplained) else None)

            # Tabs for each category
            tab_trade, tab_expired, tab_unexplained, tab_all = st.tabs([
                f"✅ Closed by Trade ({len(closed_by_trade)})",
                f"📅 Expired ({len(expired)})",
                f"❓ Unexplained ({len(unexplained)})",
                f"All ({len(cpt)})",
            ])

            with tab_trade:
                if closed_by_trade.empty:
                    st.info("No positions closed by an explicit trade.")
                else:
                    st.caption("Positions that disappeared because a closing trade (SELL for long, BUY for short) appeared on the contract note.")
                    st.dataframe(closed_by_trade, use_container_width=True, hide_index=True,
                        column_config={
                            "prev_date": "Carried From",
                            "date": "Disappeared On",
                            "contract": "Contract",
                            "side": "Side",
                            "qty": "Qty",
                            "matched_trade": "Closing Trade",
                            "status": "Status",
                        })

            with tab_expired:
                if expired.empty:
                    st.info("No positions expired (reached expiry date while still carried).")
                else:
                    st.caption("Positions that reached their expiry date while still carried (B/F). Auto square-off by exchange.")
                    st.dataframe(expired, use_container_width=True, hide_index=True,
                        column_config={
                            "prev_date": "Carried From",
                            "date": "Expiry Date",
                            "contract": "Contract",
                            "side": "Side",
                            "qty": "Qty",
                            "matched_trade": "Closing Trade",
                            "status": "Status",
                        })

            with tab_unexplained:
                if unexplained.empty:
                    st.success("All closed positions are explained — no mysteries!")
                else:
                    st.error(f"{len(unexplained)} position(s) vanished without a closing trade on the note AND before expiry. "
                             "Likely the closing trade's contract note wasn't downloaded/emailed.")
                    st.dataframe(unexplained, use_container_width=True, hide_index=True,
                        column_config={
                            "prev_date": "Carried From",
                            "date": "Disappeared On",
                            "contract": "Contract",
                            "side": "Side",
                            "qty": "Qty",
                            "matched_trade": "Closing Trade",
                            "status": "Status",
                        })

            with tab_all:
                st.dataframe(cpt, use_container_width=True, hide_index=True,
                    column_config={
                        "prev_date": "Carried From",
                        "date": "Disappeared On",
                        "contract": "Contract",
                        "side": "Side",
                        "qty": "Qty",
                        "matched_trade": "Closing Trade",
                        "status": "Status",
                    })

        # ---- DAY-WISE P&L FROM TRADES ----
        st.divider()
        st.markdown("### 📈 Day-wise P&L (from contract note trades)")
        st.caption("Calculated from the Annexure trades in each contract note. "
                   "BUY = negative cashflow, SELL = positive cashflow. "
                   "Compare with note_net (settlement) and note_obligation (ledger-matching line).")

        # Build day-wise P&L from notes in results (or re-parse if needed)
        if "fp_notes_cache" not in st.session_state:
            # Re-parse quickly for P&L
            from parsers import fivepaisa_parser as fp_parser
            notes_for_pl = {}
            for f in fp_cn_files or []:
                try:
                    note = fp_parser.parse_contract_note(f.getvalue(), password=fp_password)
                except fp_parser.PasswordRequired:
                    continue
                if note["trade_date"]:
                    notes_for_pl.setdefault(note["trade_date"], []).append(note)
            notes_for_pl = fp_recon.dedupe_notes(notes_for_pl)
            st.session_state["fp_notes_cache"] = notes_for_pl
        else:
            notes_for_pl = st.session_state["fp_notes_cache"]

        day_pl_rows = []
        for d in sorted(notes_for_pl):
            day_notes = notes_for_pl[d]
            total_pl = 0.0
            total_trades = 0
            total_net = 0.0
            total_obligation = 0.0
            for n in day_notes:
                total_net += n.get("net_amount") or 0.0
                total_obligation += n.get("obligation") or 0.0
                for t in n.get("trades") or []:
                    total_trades += 1
                    side = t.get("side", "")
                    qty = t.get("quantity", 0)
                    price = t.get("price", 0)
                    if side == "BUY":
                        total_pl -= qty * price
                    elif side == "SELL":
                        total_pl += qty * price
            if total_trades > 0 or total_net != 0:
                day_pl_rows.append({
                    "date": d,
                    "notes": len(day_notes),
                    "trades": total_trades,
                    "note_net": round(total_net, 2),
                    "note_obligation": round(total_obligation, 2) if total_obligation else None,
                    "trade_pl": round(total_pl, 2),
                })

        if day_pl_rows:
            pl_df = pd.DataFrame(day_pl_rows)
            pl_df["date"] = pd.to_datetime(pl_df["date"])
            pl_df = pl_df.sort_values("date")

            # Date filter
            c1, c2 = st.columns(2)
            min_d, max_d = pl_df["date"].min(), pl_df["date"].max()
            d1 = c1.date_input("From", min_d, key="pl_from")
            d2 = c2.date_input("To", max_d, key="pl_to")
            mask = (pl_df["date"] >= pd.Timestamp(d1)) & (pl_df["date"] <= pd.Timestamp(d2))
            view = pl_df[mask].copy()
            view["date"] = view["date"].dt.strftime("%Y-%m-%d")

            # Metrics
            m1, m2, m3 = st.columns(3)
            m1.metric("Days in range", len(view))
            m2.metric("Total Trade P&L", f"{view['trade_pl'].sum():,.2f}")
            m3.metric("Total Note Net", f"{view['note_net'].sum():,.2f}")

            # Color-code P&L
            def pl_color(v):
                if v > 0:
                    return "color:green"
                elif v < 0:
                    return "color:red"
                return ""

            st.dataframe(
                view.style.map(pl_color, subset=["trade_pl"])
                         .map(lambda v: "color:red" if v is not None and v < 0 else ("color:green" if v is not None and v > 0 else ""), subset=["note_net"]),
                use_container_width=True, hide_index=True,
                column_config={
                    "date": "Date",
                    "notes": "Notes",
                    "trades": "Trades",
                    "note_net": st.column_config.NumberColumn("Note Net", format="%.2f"),
                    "note_obligation": st.column_config.NumberColumn("Note Obligation", format="%.2f"),
                    "trade_pl": st.column_config.NumberColumn("Trade P&L", format="%.2f"),
                }
            )

            # Download button
            csv = view.to_csv(index=False).encode("utf-8")
            st.download_button(
                "📥 Download day-wise P&L (CSV)",
                csv,
                file_name=f"5paisa_daywise_pl_{d1}_to_{d2}.csv",
                mime="text/csv",
            )
        else:
            st.info("No trades found in the uploaded notes to calculate P&L.")

        # ---- MISSING CONTRACT NOTES (from note coverage) ----
        st.divider()
        st.markdown("### 📋 Missing / Pending Contract Notes")
        st.caption("Based on the note coverage scan: trading days where 5paisa had activity but no note is on disk.")
        st.info(
            "📌 **Note:** 2024-11-15 (Friday) and 2024-11-20 (Wednesday) were **regular trading days**, "
            "not holidays. The missing Equity/F&O ContractNote PDFs for these dates are still pending "
            "from 5paisa. The Nov-22 annexure proves all 8 positions rolled over to Dec-26 expiry "
            "(BANDHANBNK 28Nov→26Dec @ 2800→170.80; MANAPPURAM 28Nov→26Dec @ 3000→152.25). "
            "Once 5paisa provides those two notes, the 16 'unexplained' closures will resolve."
        )
        # This would come from the note_coverage scan; for now show the known pending
        from config import note_archive
        pending = note_archive.KNOWN_PENDING.get("5paisa_huf", "")
        if pending:
            st.warning(f"⚠️ **Known pending:** {pending}")
        else:
            st.success("No known pending notes from coverage scan.")

# ------------------------------------------------------ Fund Flow Recon ---
if _active == "💸 Fund Flow Recon":
    st.caption(
        "Cross-check money movement between the 5paisa ledger, your IndusInd HUF bank "
        "statement and the CAS mutual-fund transactions. First upload the IndusInd "
        "statement in the 📥 Upload tab (so its rows are in the app database), then "
        "upload the 5paisa ledger and CAS PDF here."
    )

    ff_account = st.radio("5paisa account", ["HUF (52598262)", "Individual (54069875)"], key="ff_account", horizontal=True)

    from core import fund_flow as ff
    from parsers.cas_parser import parse_cas_transactions
    from parsers import fivepaisa_parser as fp

    c1, c2 = st.columns(2)
    with c1:
        ff_ledger = st.file_uploader("5paisa ledger (.xlsx)", type=["xlsx"], key="ff_ledger")
    with c2:
        ff_cas = st.file_uploader("CAS PDF (CDSL/NSDL)", type=["pdf"], key="ff_cas")
        cas_pw_label = "HUF PAN (AAHHH2655H)" if ff_account.startswith("HUF") else "Individual PAN"
        ff_cas_pw = st.text_input(f"CAS password ({cas_pw_label})", type="password", key="ff_cas_pw")

    # Bank rows come from the transactions table (source='statement'), so the
    # same password/column-mapping flow already used in the Upload tab applies.
    txns = fetch_all()
    bank_df = pd.DataFrame([dict(r) for r in txns if r.get("source") == "statement"])
    if bank_df.empty:
        st.warning("No bank-statement transactions in the app database yet. "
                   "Upload the IndusInd HUF PDF in the 📥 Upload tab first.")
    else:
        st.success(f"{len(bank_df)} bank-statement transaction(s) loaded from the database.")
        with st.expander("Latest bank rows"):
            st.dataframe(
                bank_df[["date", "amount", "direction", "description", "account"]].tail(20),
                use_container_width=True, hide_index=True,
            )

    with st.expander("Or upload the IndusInd bank statement here"):
        ff_bank = st.file_uploader("IndusInd statement PDF", type=["pdf"], key="ff_bank")
        if ff_bank:
            ff_raw = ff_bank.getvalue()
            ff_saved_pw = get_pdf_passwords()
            df_bank = handle_password_protected_pdf(
                ff_bank,
                lambda pw: extract_bank_table(ff_raw, password=pw),
                ff_saved_pw,
            )
            if df_bank is not None and not df_bank.empty:
                st.caption(f"Extracted {len(df_bank)} row(s).")
                st.dataframe(one_indexed(df_bank), use_container_width=True, height=260)
                guess = statement_parser.guess_column_mapping(df_bank)
                cols = ["-- none --"] + list(df_bank.columns)

                def _idx(field):
                    v = guess.get(field)
                    return cols.index(v) if v in cols else 0

                b1, b2, b3, b4 = st.columns(4)
                b_date = b1.selectbox("Date column", cols, index=_idx("date"), key="ff_b_date")
                b_desc = b2.selectbox("Description column", cols, index=_idx("description"), key="ff_b_desc")
                b_debit = b3.selectbox("Debit column", cols, index=_idx("debit"), key="ff_b_debit")
                b_credit = b4.selectbox("Credit column", cols, index=_idx("credit"), key="ff_b_credit")
                b5, b6 = st.columns(2)
                b_amount = b5.selectbox("...or single amount column", cols, index=_idx("amount"), key="ff_b_amount")
                b_default = b6.selectbox("Unsigned amount means", ["debit", "credit"], key="ff_b_default")
                if st.button("Use these bank rows for matching", key="ff_b_use"):
                    mapping = {"date": b_date, "description": b_desc}
                    if b_debit != "-- none --":
                        mapping["debit"] = b_debit
                    if b_credit != "-- none --":
                        mapping["credit"] = b_credit
                    if b_amount != "-- none --":
                        mapping["amount"] = b_amount
                    rows = statement_parser.normalize_table(
                        df_bank, mapping, "IndusInd", "HUF XX6259", ff_bank.name,
                        default_direction=b_default,
                    )
                    st.session_state["ff_bank_df"] = pd.DataFrame(rows)
                    st.success(f"Using {len(rows)} bank row(s) from {ff_bank.name} for matching.")
                    st.rerun()

    bank_df = st.session_state.get("ff_bank_df", bank_df)

    if st.button("Run fund flow reconciliation", key="ff_run"):
        if not ff_ledger:
            st.error("Upload the 5paisa ledger first.")
        elif not ff_cas or not ff_cas_pw:
            st.error("Upload the CAS PDF and enter its password.")
        else:
            ledger_df = fp.parse_ledger(ff_ledger.getvalue())
            cas_df = parse_cas_transactions(ff_cas.getvalue(), password=ff_cas_pw)
            fund_match = ff.match_fund_transfers_to_bank(ledger_df, bank_df)
            bank_unmatched = ff.unmatched_bank_fivepaisa(bank_df, ledger_df)
            cas_match = ff.match_bank_to_cas(bank_df, cas_df)
            st.session_state["fund_flow_results"] = {
                "fund_match": fund_match,
                "bank_unmatched": bank_unmatched,
                "cas_match": cas_match,
                "cas_rows": cas_df,
            }

    ff_results = st.session_state.get("fund_flow_results")
    if ff_results:
        s = ff.summary(ff_results["fund_match"], ff_results["bank_unmatched"], ff_results["cas_match"])
        m1, m2, m3 = st.columns(3)
        m1.metric("5paisa transfers matched", f"{s['fund_transfers_matched']}/{s['fund_transfers']}")
        m2.metric("Bank 5paisa rows without ledger", s["bank_5paisa_unmatched"])
        m3.metric("Bank↔CAS matches", f"{s['cas_matched']}/{s['cas_rows']}")

        st.markdown("### 5paisa Funds Added / Withdrawn ↔ Bank")
        fm = ff_results["fund_match"]
        if fm.empty:
            st.info("No Funds Added / Withdrawn rows found in the ledger.")
        else:
            bad = fm[fm["status"] != "MATCHED"]
            if bad.empty:
                st.success(f"All {len(fm)} fund transfers matched a bank transaction.")
            else:
                st.error(f"{len(bad)} transfer(s) not matched exactly:")
                st.dataframe(bad, use_container_width=True, hide_index=True)
            with st.expander("Show all fund-transfer matches"):
                st.dataframe(fm, use_container_width=True, hide_index=True)

        st.markdown("### Bank rows that look like 5paisa but have no ledger entry")
        bu = ff_results["bank_unmatched"]
        if bu.empty:
            st.success("None found.")
        else:
            st.dataframe(bu, use_container_width=True, hide_index=True)

        st.markdown("### Bank (AMC-named) ↔ CAS unit transactions")
        cm = ff_results["cas_match"]
        if cm.empty:
            st.info("No bank rows with a mutual-fund/AMC description were found.")
        else:
            bad_cm = cm[cm["status"] != "MATCHED"]
            if bad_cm.empty:
                st.success(f"All {len(cm)} AMC-named bank rows matched a CAS transaction.")
            else:
                st.warning(f"{len(bad_cm)} AMC-named bank row(s) without a nearby CAS transaction:")
                st.dataframe(bad_cm, use_container_width=True, hide_index=True)
            with st.expander("Show all Bank↔CAS matches"):
                st.dataframe(cm, use_container_width=True, hide_index=True)
            st.caption("CAS carries units, not rupee amounts, so this is a date/fund match, "
                       "not an amount check.")

        with st.expander("CAS transactions parsed"):
            st.dataframe(ff_results["cas_rows"], use_container_width=True, hide_index=True)

        fp_results = st.session_state.get("fp_results")
        if fp_results:
            st.markdown("### 5paisa contract-note checks (from the 5paisa Recon tab)")
            fps = fp_results["summary"]
            c1, c2, c3 = st.columns(3)
            c1.metric("Days checked", fps["days_checked"])
            c2.metric("Ledger mismatches", fps["ledger_mismatches"])
            c3.metric("B/F breaks", fps["continuity_breaks"])

        # ---- Fund Flow Recon Excel Export ----
        if ff_results:
            import io
            import openpyxl
            from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()
            header_font = Font(bold=True, color="FFFFFF")
            header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
            header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
            thin_border = Border(left=Side(style='thin'), right=Side(style='thin'),
                                 top=Side(style='thin'), bottom=Side(style='thin'))

            def style_header(ws, row, max_col):
                for col in range(1, max_col + 1):
                    cell = ws.cell(row=row, column=col)
                    cell.font = header_font; cell.fill = header_fill
                    cell.alignment = header_align; cell.border = thin_border

            def style_data(ws, start_row, end_row, max_col):
                for r in range(start_row, end_row + 1):
                    for c in range(1, max_col + 1):
                        cell = ws.cell(row=r, column=c)
                        cell.border = thin_border; cell.alignment = Alignment(horizontal="center", vertical="center")

            def auto_width(ws, min_w=10, max_w=40):
                for col in ws.columns:
                    max_len = 0; cl = get_column_letter(col[0].column)
                    for cell in col:
                        try:
                            if cell.value: max_len = max(max_len, len(str(cell.value)))
                        except: pass
                    ws.column_dimensions[cl].width = min(max(max_len + 2, min_w), max_w)

            # Sheet 1: Summary
            ws1 = wb.active; ws1.title = "Summary"
            for c, h in enumerate(["Metric", "Value"], 1): ws1.cell(row=1, column=c, value=h)
            style_header(ws1, 1, 2)
            s = ff.summary(ff_results["fund_match"], ff_results["bank_unmatched"], ff_results["cas_match"])
            for r, (k, v) in enumerate(s.items(), 2):
                ws1.cell(row=r, column=1, value=k.replace("_", " ").title())
                ws1.cell(row=r, column=2, value=v)
            style_data(ws1, 2, len(s)+1, 2); auto_width(ws1)

            # Sheet 2: Fund Transfers ↔ Bank (clean columns only)
            ws2 = wb.create_sheet("Fund Transfers vs Bank")
            fm = ff_results["fund_match"]
            if not fm.empty:
                clean_cols = [c for c in fm.columns if c not in ("index",)]
                for c, h in enumerate(clean_cols, 1): ws2.cell(row=1, column=c, value=h)
                style_header(ws2, 1, len(clean_cols))
                for r, (_, row) in enumerate(fm.iterrows(), 2):
                    for c, col in enumerate(clean_cols, 1):
                        ws2.cell(row=r, column=c, value=row[col])
                style_data(ws2, 2, len(fm)+1, len(clean_cols))
            auto_width(ws2)

            # Sheet 3: Bank 5paisa Rows Without Ledger Match
            ws3 = wb.create_sheet("Bank Unmatched 5paisa")
            bu = ff_results["bank_unmatched"]
            if not bu.empty:
                clean_cols = [c for c in bu.columns if c not in ("index",)]
                for c, h in enumerate(clean_cols, 1): ws3.cell(row=1, column=c, value=h)
                style_header(ws3, 1, len(clean_cols))
                for r, (_, row) in enumerate(bu.iterrows(), 2):
                    for c, col in enumerate(clean_cols, 1):
                        ws3.cell(row=r, column=c, value=row[col])
                style_data(ws3, 2, len(bu)+1, len(clean_cols))
            auto_width(ws3)

            # Sheet 4: Bank (AMC) ↔ CAS Matches
            ws4 = wb.create_sheet("Bank AMC vs CAS")
            cm = ff_results["cas_match"]
            if not cm.empty:
                clean_cols = [c for c in cm.columns if c not in ("index",)]
                for c, h in enumerate(clean_cols, 1): ws4.cell(row=1, column=c, value=h)
                style_header(ws4, 1, len(clean_cols))
                for r, (_, row) in enumerate(cm.iterrows(), 2):
                    for c, col in enumerate(clean_cols, 1):
                        ws4.cell(row=r, column=c, value=row[col])
                style_data(ws4, 2, len(cm)+1, len(clean_cols))
            auto_width(ws4)

            # Sheet 5: CAS Transactions (clean)
            ws5 = wb.create_sheet("CAS Transactions")
            cas = ff_results["cas_rows"]
            if not cas.empty:
                clean_cols = [c for c in cas.columns if c not in ("index",)]
                for c, h in enumerate(clean_cols, 1): ws5.cell(row=1, column=c, value=h)
                style_header(ws5, 1, len(clean_cols))
                for r, (_, row) in enumerate(cas.iterrows(), 2):
                    for c, col in enumerate(clean_cols, 1):
                        ws5.cell(row=r, column=c, value=row[col])
                style_data(ws5, 2, len(cas)+1, len(clean_cols))
            auto_width(ws5)

            output = io.BytesIO()
            wb.save(output)
            output.seek(0)
            xlsx_bytes = output.read()

            st.download_button(
                label="📥 Export Fund Flow Recon to Excel (5 sheets)",
                data=xlsx_bytes,
                file_name=f"fund_flow_recon_{date.today().isoformat()}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )

# --------------------------------------------------------- Investments ---
if _active == "💹 Investments":
    st.caption("Track ULIP/investment policies that live outside bank statements — fund value is a "
               "point-in-time snapshot you (or another tool via API) check and record periodically, "
               "not something derived from transactions.")

    # Defaults so the "Add policy" / "Record snapshot" forms below never hit an
    # undefined name while the data hasn't been loaded yet.
    policies = []
    policy_options = {}
    snap_data = []

    # Initialize session state
    if "inv_policies" not in st.session_state:
        st.session_state.inv_policies = None
    if "inv_snapshots" not in st.session_state:
        st.session_state.inv_snapshots = None
    if "inv_policies_loaded" not in st.session_state:
        st.session_state.inv_policies_loaded = False
    if "inv_snapshots_loaded" not in st.session_state:
        st.session_state.inv_snapshots_loaded = False

    # ----- Load Policies (on demand) -----
    if not st.session_state.inv_policies_loaded:
        st.info("👆 Click **'Load Policies'** to fetch your policies from the database.")
        if st.button("📋 Load Policies", type="primary", use_container_width=True):
            with st.spinner("Loading policies..."):
                try:
                    with get_conn() as _conn:
                        with _conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as _cur:
                            _cur.execute("SELECT * FROM investment_policies ORDER BY label")
                            st.session_state.inv_policies = _cur.fetchall()
                    st.session_state.inv_policies_loaded = True
                except Exception as e:
                    st.error(f"Database error: {e}")
                st.rerun()
    else:
        policies = st.session_state.inv_policies
        policy_options = {p["label"]: p["key"] for p in policies}

        # Show policies
        st.markdown("### 📋 Your Policies")
        for p in policies:
            with st.expander(f"{p['label']} ({p.get('insurer','')})"):
                c1, c2 = st.columns(2)
                c1.write(f"**Type:** {p.get('policy_type','-')}")
                c1.write(f"**Policy No:** {p.get('policy_no','-')}")
                # Amount fields can be NULL in the DB, so coerce before formatting.
                c1.write(f"**Premium:** ₹{(p.get('premium_amount') or 0):,.0f}/{p.get('premium_frequency') or '-'}")
                c1.write(f"**Next Due:** {p.get('next_premium_due') or '-'}")
                c2.write(f"**Sum Assured:** ₹{(p.get('sum_assured') or 0):,.0f}")
                c2.write(f"**Total Invested:** ₹{(p.get('total_invested') or 0):,.0f}")
                c2.write(f"**Premiums Paid:** {p.get('premiums_paid') or 0}/{p.get('total_premiums') or 0}")
                c2.write(f"**Maturity:** {p.get('maturity_date','-')}")

        st.divider()

        # ----- Load Snapshots (on demand) -----
        if not st.session_state.inv_snapshots_loaded:
            st.info("👆 Click **'Load Snapshots'** to fetch investment snapshots from the database.")
            if st.button("🔄 Load Snapshots", type="primary", use_container_width=True):
                with st.spinner("Loading investment snapshots..."):
                    try:
                        with get_conn() as _conn:
                            # RealDictCursor so rows are dicts — the snapshot form
                            # below (and the exports) index them by column name.
                            with _conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as _cur:
                                _cur.execute("""
                                    SELECT s.id, p.label, s.as_of_date, s.total_value, s.source,
                                           f.fund_name, f.units, f.nav, f.value
                                    FROM investment_value_snapshots s
                                    JOIN investment_policies p ON p.key = s.policy_key
                                    LEFT JOIN investment_value_funds f ON f.snapshot_id = s.id
                                    ORDER BY p.label, s.as_of_date, f.fund_name
                                """)
                                snap_data = _cur.fetchall()
                                _cur.execute("SELECT * FROM investment_policies ORDER BY label")
                                pol_data = _cur.fetchall()
                        st.session_state.inv_snapshots = snap_data
                        st.session_state.inv_policies = pol_data  # refresh policies too
                        st.session_state.inv_snapshots_loaded = True
                    except Exception as e:
                        st.error(f"Database error: {e}")
                    st.rerun()
        else:
            # Show loaded data
            snap_data = st.session_state.inv_snapshots
            policies = st.session_state.inv_policies
            
            if not snap_data:
                st.info("No investment snapshots found. Add a policy and snapshot first using the forms below.")
            else:
                hist_df = pd.DataFrame(snap_data, columns=["id", "label", "as_of_date", "total_value", "source",
                                                             "fund_name", "units", "nav", "value"])
                hist_df["as_of_date"] = pd.to_datetime(hist_df["as_of_date"])
                hist_df["total_value"] = hist_df["total_value"].astype(float)

                # Date range selector
                min_date = hist_df["as_of_date"].min().date()
                max_date = hist_df["as_of_date"].max().date()
                c1, c2 = st.columns(2)
                start_date = c1.date_input("Start Date", min_date, min_value=min_date, max_value=max_date, key="inv_start_date")
                end_date = c2.date_input("End Date", max_date, min_value=min_date, max_value=max_date, key="inv_end_date")

                # Filter data by date range
                mask = (hist_df["as_of_date"].dt.date >= start_date) & (hist_df["as_of_date"].dt.date <= end_date)
                filtered_df = hist_df[mask].copy()

                # ---- Date Range Comparison View ----
                st.markdown("#### 📊 Date Range Comparison")
                if len(filtered_df) > 0:
                    # Policy-wise comparison
                    policy_comparison = filtered_df.groupby("label").agg(
                        first_date=("as_of_date", "min"),
                        last_date=("as_of_date", "max"),
                        first_value=("total_value", "first"),
                        last_value=("total_value", "last"),
                        snapshots=("total_value", "count"),
                    ).reset_index()
                    policy_comparison["change"] = policy_comparison["last_value"] - policy_comparison["first_value"]
                    policy_comparison["change_pct"] = (
                        (policy_comparison["change"] / policy_comparison["first_value"]) * 100
                    ).round(2)

                    st.dataframe(
                        policy_comparison,
                        use_container_width=True, hide_index=True,
                        column_config={
                            "label": "Policy",
                            "first_date": st.column_config.DateColumn("First Date"),
                            "last_date": st.column_config.DateColumn("Last Date"),
                            "first_value": st.column_config.NumberColumn("First Value", format="₹{:,.2f}"),
                            "last_value": st.column_config.NumberColumn("Last Value", format="₹{:,.2f}"),
                            "snapshots": "Snapshots",
                            "change": st.column_config.NumberColumn("Change (₹)", format="₹{:,.2f}"),
                            "change_pct": st.column_config.NumberColumn("Change (%)", format="{:+.2f}%"),
                        }
                    )

                    # Combined portfolio comparison
                    st.markdown("#### 📈 Combined Portfolio Comparison")
                    wide = filtered_df.pivot_table(
                        index="as_of_date", columns="label", values="total_value", aggfunc="sum"
                    ).sort_index()
                    filled = wide.ffill()
                    combined = filled.sum(axis=1).rename("combined_total").reset_index()
                    combined.columns = ["Date", "Combined Value"]
                    combined["Change"] = combined["Combined Value"].diff()
                    combined["Change %"] = combined["Combined Value"].pct_change() * 100

                    st.line_chart(
                        combined.set_index("Date")["Combined Value"],
                        use_container_width=True,
                    )
                    st.dataframe(
                        combined,
                        use_container_width=True, hide_index=True,
                        column_config={
                            "Date": st.column_config.DateColumn("Date"),
                            "Combined Value": st.column_config.NumberColumn("Combined Value", format="₹{:,.2f}"),
                            "Change": st.column_config.NumberColumn("Change (₹)", format="₹{:,.2f}"),
                            "Change %": st.column_config.NumberColumn("Change (%)", format="{:+.2f}%"),
                        }
                    )

                    # Fund-level comparison
                    st.markdown("#### 💰 Fund-Level Comparison")
                    fund_comparison = filtered_df[filtered_df["fund_name"].notna()].groupby(
                        ["label", "fund_name"]
                    ).agg(
                        first_date=("as_of_date", "min"),
                        last_date=("as_of_date", "max"),
                        first_value=("value", "first"),
                        last_value=("value", "last"),
                        first_units=("units", "first"),
                        last_units=("units", "last"),
                        first_nav=("nav", "first"),
                        last_nav=("nav", "last"),
                    ).reset_index()
                    fund_comparison["value_change"] = fund_comparison["last_value"] - fund_comparison["first_value"]
                    fund_comparison["units_change"] = fund_comparison["last_units"] - fund_comparison["first_units"]
                    fund_comparison["nav_change"] = fund_comparison["last_nav"] - fund_comparison["first_nav"]

                    st.dataframe(
                        fund_comparison,
                        use_container_width=True, hide_index=True,
                        column_config={
                            "label": "Policy",
                            "fund_name": "Fund",
                            "first_date": st.column_config.DateColumn("First Date"),
                            "last_date": st.column_config.DateColumn("Last Date"),
                            "first_value": st.column_config.NumberColumn("First Value", format="₹{:,.2f}"),
                            "last_value": st.column_config.NumberColumn("Last Value", format="₹{:,.2f}"),
                            "value_change": st.column_config.NumberColumn("Value Change (₹)", format="₹{:,.2f}"),
                            "first_units": st.column_config.NumberColumn("First Units", format="{:,.4f}"),
                            "last_units": st.column_config.NumberColumn("Last Units", format="{:,.4f}"),
                            "units_change": st.column_config.NumberColumn("Units Change", format="{:+.4f}"),
                            "first_nav": st.column_config.NumberColumn("First NAV", format="{:.4f}"),
                            "last_nav": st.column_config.NumberColumn("Last NAV", format="{:.4f}"),
                            "nav_change": st.column_config.NumberColumn("NAV Change", format="{:+.4f}"),
                        }
                    )

                # ----- Excel Export (all data, multi-sheet) -----
                if policies:
                    import io
                    import openpyxl
                    from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
                    from openpyxl.utils import get_column_letter

                    wb = openpyxl.Workbook()

                    # Style helpers
                    header_font = Font(bold=True, color="FFFFFF")
                    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
                    header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
                    thin_border = Border(
                        left=Side(style='thin'), right=Side(style='thin'),
                        top=Side(style='thin'), bottom=Side(style='thin')
                    )
                    currency_fmt = '#,##0.00'
                    pct_fmt = '0.00%'

                    def style_header(ws, row, max_col):
                        for col in range(1, max_col + 1):
                            cell = ws.cell(row=row, column=col)
                            cell.font = header_font
                            cell.fill = header_fill
                            cell.alignment = header_align
                            cell.border = thin_border

                    def style_data(ws, start_row, end_row, max_col):
                        for r in range(start_row, end_row + 1):
                            for c in range(1, max_col + 1):
                                cell = ws.cell(row=r, column=c)
                                cell.border = thin_border
                                cell.alignment = Alignment(horizontal="center", vertical="center")

                    def auto_width(ws, min_width=10, max_width=40):
                        for col in ws.columns:
                            max_len = 0
                            col_letter = get_column_letter(col[0].column)
                            for cell in col:
                                try:
                                    if cell.value:
                                        max_len = max(max_len, len(str(cell.value)))
                                except:
                                    pass
                            ws.column_dimensions[col_letter].width = min(max(max_len + 2, min_width), max_width)

                    # ---- Sheet 1: Policies Master ----
                    ws1 = wb.active
                    ws1.title = "Policies Master"
                    headers1 = ["Key", "Label", "Insurer", "Policy No.", "Type", "Premium (₹)", "Frequency",
                                "Next Premium Due", "Sum Assured (₹)", "Total Invested (₹)",
                                "Premiums Paid", "Total Premiums", "Maturity Date",
                                "Auto-debit Set Up", "Policy Holder", "Nominee"]
                    for c, h in enumerate(headers1, 1):
                        ws1.cell(row=1, column=c, value=h)
                    style_header(ws1, 1, len(headers1))
                    for r, p in enumerate(policies, 2):
                        ws1.cell(row=r, column=1, value=p["key"])
                        ws1.cell(row=r, column=2, value=p["label"])
                        ws1.cell(row=r, column=3, value=p["insurer"])
                        ws1.cell(row=r, column=4, value=p["policy_no"])
                        ws1.cell(row=r, column=5, value=p["policy_type"])
                        ws1.cell(row=r, column=6, value=p["premium_amount"])
                        ws1.cell(row=r, column=7, value=p["premium_frequency"])
                        ws1.cell(row=r, column=8, value=p["next_premium_due"])
                        ws1.cell(row=r, column=9, value=p["sum_assured"])
                        ws1.cell(row=r, column=10, value=p["total_invested"])
                        ws1.cell(row=r, column=11, value=p["premiums_paid"])
                        ws1.cell(row=r, column=12, value=p["total_premiums"])
                        ws1.cell(row=r, column=13, value=p["maturity_date"])
                        auto_debit_map = {True: "Yes", False: "No", None: "Unknown"}
                        ws1.cell(row=r, column=14, value=auto_debit_map.get(p["auto_debit_set_up"]))
                        ws1.cell(row=r, column=15, value=p["policy_holder"])
                        ws1.cell(row=r, column=16, value=p["nominee"])
                    style_data(ws1, 2, len(policies) + 1, len(headers1))
                    auto_width(ws1)

                    # ---- Sheet 2: All Snapshots (raw) ----
                    ws2 = wb.create_sheet("All Snapshots")
                    headers2 = ["Snapshot ID", "Policy", "As of Date", "Total Value (₹)", "Source",
                                "Fund Name", "Units", "NAV", "Fund Value (₹)"]
                    for c, h in enumerate(headers2, 1):
                        ws2.cell(row=1, column=c, value=h)
                    style_header(ws2, 1, len(headers2))
                    for r, snap in enumerate(snap_data, 2):
                        ws2.cell(row=r, column=1, value=snap["id"])
                        ws2.cell(row=r, column=2, value=snap["label"])
                        ws2.cell(row=r, column=3, value=snap["as_of_date"])
                        ws2.cell(row=r, column=4, value=snap["total_value"])
                        ws2.cell(row=r, column=5, value=snap["source"])
                        ws2.cell(row=r, column=6, value=snap["fund_name"])
                        ws2.cell(row=r, column=7, value=snap["units"])
                        ws2.cell(row=r, column=8, value=snap["nav"])
                        ws2.cell(row=r, column=9, value=snap["value"])
                    style_data(ws2, 2, len(snap_data) + 1, len(headers2))
                    auto_width(ws2)

                    # ---- Sheet 3: Policy-wise History ----
                    ws3 = wb.create_sheet("Policy History")
                    headers3 = ["Policy", "As of Date", "Total Value (₹)", "Source", "# Funds Updated"]
                    for c, h in enumerate(headers3, 1):
                        ws3.cell(row=1, column=c, value=h)
                    style_header(ws3, 1, len(headers3))
                    
                    policy_hist = {}
                    for snap in snap_data:
                        label = snap["label"]
                        policy_hist.setdefault(label, []).append(snap)
                    
                    row = 2
                    for label in sorted(policy_hist):
                        snaps = policy_hist[label]
                        snaps.sort(key=lambda x: x["as_of_date"])
                        for s in snaps:
                            fund_count = sum(1 for x in snap_data if x["id"] == s["id"] and x["fund_name"])
                            ws3.cell(row=row, column=1, value=label)
                            ws3.cell(row=row, column=2, value=s["as_of_date"])
                            ws3.cell(row=row, column=3, value=s["total_value"])
                            ws3.cell(row=row, column=4, value=s["source"])
                            ws3.cell(row=row, column=5, value=fund_count)
                            row += 1
                    style_data(ws3, 2, row - 1, len(headers3))
                    auto_width(ws3)

                    # ---- Sheet 4: Latest Fund Breakdown ----
                    ws4 = wb.create_sheet("Latest Fund Breakdown")
                    headers4 = ["Policy", "As of Date", "Fund Name", "Units", "NAV", "Value (₹)"]
                    for c, h in enumerate(headers4, 1):
                        ws4.cell(row=1, column=c, value=h)
                    style_header(ws4, 1, len(headers4))
                    
                    latest_snaps = {}
                    for snap in snap_data:
                        label = snap["label"]
                        if label not in latest_snaps or snap["as_of_date"] > latest_snaps[label]["as_of_date"]:
                            latest_snaps[label] = snap
                    
                    row = 2
                    for label in sorted(latest_snaps):
                        latest = latest_snaps[label]
                        for f in [x for x in snap_data if x["id"] == latest["id"] and x["fund_name"]]:
                            ws4.cell(row=row, column=1, value=label)
                            ws4.cell(row=row, column=2, value=latest["as_of_date"])
                            ws4.cell(row=row, column=3, value=f["fund_name"])
                            ws4.cell(row=row, column=4, value=f["units"])
                            ws4.cell(row=row, column=5, value=f["nav"])
                            ws4.cell(row=row, column=6, value=f["value"])
                            row += 1
                    style_data(ws4, 2, row - 1, len(headers4))
                    auto_width(ws4)

                    # ---- Sheet 5: Combined Portfolio Timeline ----
                    ws5 = wb.create_sheet("Combined Portfolio")
                    headers5 = ["As of Date", "Combined Total (₹)", "Policies Updated", "Policies Total", "Change (₹)", "Change %"]
                    for c, h in enumerate(headers5, 1):
                        ws5.cell(row=1, column=c, value=h)
                    style_header(ws5, 1, len(headers5))
                    
                    import pandas as pd
                    hist_df = pd.DataFrame(snap_data, columns=["id", "label", "as_of_date", "total_value", "source",
                                                                "fund_name", "units", "nav", "value"])
                    hist_df["as_of_date"] = pd.to_datetime(hist_df["as_of_date"])
                    hist_df["total_value"] = hist_df["total_value"].astype(float)
                    
                    wide = hist_df.pivot_table(
                        index="as_of_date", columns="label", values="total_value", aggfunc="sum",
                    ).sort_index()
                    filled = wide.ffill()
                    updated_counts = hist_df.groupby("as_of_date")["label"].nunique()
                    combined = filled.sum(axis=1).rename("combined_total").reset_index()
                    combined["policies_updated"] = (
                        combined["as_of_date"].map(updated_counts).fillna(0).astype(int)
                    )
                    combined["policies_total"] = filled.notna().sum(axis=1).values
                    combined["change"] = combined["combined_total"].diff()
                    combined["change_pct"] = combined["combined_total"].pct_change() * 100

                    for r, (_, row_data) in enumerate(combined.iterrows(), 2):
                        ws5.cell(row=r, column=1, value=row_data["as_of_date"])
                        ws5.cell(row=r, column=2, value=round(row_data["combined_total"], 2))
                        ws5.cell(row=r, column=3, value=row_data["policies_updated"])
                        ws5.cell(row=r, column=4, value=row_data["policies_total"])
                        ws5.cell(row=r, column=5, value=round(row_data["change"], 2) if pd.notna(row_data["change"]) else "")
                        ws5.cell(row=r, column=6, value=row_data["change_pct"] / 100 if pd.notna(row_data["change_pct"]) else "")
                        ws5.cell(row=r, column=6).number_format = pct_fmt
                    style_data(ws5, 2, len(combined) + 1, len(headers5))
                    auto_width(ws5)

                    # ---- Sheet 6: Policy Gains ----
                    ws6 = wb.create_sheet("Policy Gains")
                    headers6 = ["Policy", "Total Invested (₹)", "Current Value (₹)", "Gain (₹)", "Gain %", "As of Date"]
                    for c, h in enumerate(headers6, 1):
                        ws6.cell(row=1, column=c, value=h)
                    style_header(ws6, 1, len(headers6))
                    
                    row = 2
                    for p in policies:
                        p_snaps = [x for x in snap_data if x["label"] == p["label"]]
                        if p_snaps:
                            latest = max(p_snaps, key=lambda x: x["as_of_date"])
                            invested = p.get("total_invested") or 0
                            gain = latest["total_value"] - invested
                            gain_pct = (gain / invested) if invested else None
                            ws6.cell(row=row, column=1, value=p["label"])
                            ws6.cell(row=row, column=2, value=invested)
                            ws6.cell(row=row, column=3, value=latest["total_value"])
                            ws6.cell(row=row, column=4, value=round(gain, 2))
                            if gain_pct is not None:
                                ws6.cell(row=row, column=5, value=round(gain_pct, 4))
                                ws6.cell(row=row, column=5).number_format = pct_fmt
                            ws6.cell(row=row, column=6, value=latest["as_of_date"])
                            row += 1
                    style_data(ws6, 2, row - 1, len(headers6))
                    auto_width(ws6)

                    # Save to bytes
                    output = io.BytesIO()
                    wb.save(output)
                    output.seek(0)
                    xlsx_bytes = output.read()

                    # Download button
                    st.download_button(
                        label="📥 Export All Investment Data to Excel (6 sheets)",
                        data=xlsx_bytes,
                        file_name=f"investments_export_{date.today().isoformat()}.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        use_container_width=True,
                    )
                    st.caption("Sheets: Policies Master | All Snapshots (raw) | Policy History | Latest Fund Breakdown | Combined Portfolio | Policy Gains")

    # --- Forms for adding policies/snapshots ---
    st.divider()
    
    with st.expander("➕ Add / update a policy", expanded=not policies):
        c1, c2, c3 = st.columns(3)
        p_label = c1.text_input("Label", placeholder="e.g. IndusInd Nippon Life Premier (ULIP)")
        p_insurer = c2.text_input("Insurer", placeholder="e.g. IndusInd Nippon")
        p_policy_no = c3.text_input("Policy No.")
        c4, c5, c6, c7 = st.columns(4)
        p_type = c4.text_input("Type", value="ULIP")
        p_premium = c5.number_input("Premium (₹)", min_value=0.0, step=1000.0)
        p_freq = c6.selectbox("Premium frequency", ["Yearly", "Half-Yearly", "Quarterly", "Monthly"])
        p_due = c7.date_input("Next premium due", value=None)
        c8, c9, c10, c11 = st.columns(4)
        p_sum_assured = c8.number_input("Sum assured (₹)", min_value=0.0, step=10000.0)
        p_total_invested = c9.number_input("Total invested so far (₹)", min_value=0.0, step=10000.0)
        p_premiums_paid = c10.number_input("Premiums paid", min_value=0, step=1)
        p_total_premiums = c11.number_input("Total premiums (policy term)", min_value=0, step=1)
        c12, c13, c14, c15 = st.columns(4)
        p_maturity = c12.date_input("Maturity date", value=None)
        p_auto_debit = c13.selectbox("Auto-debit (SI/ECS) set up?", ["Unknown", "Yes", "No"])
        p_holder = c14.text_input("Policy holder", placeholder="e.g. Hitesh Rajpal")
        p_nominee = c15.text_input("Nominee", placeholder="e.g. Manisha Rajpal")
        if st.button("Save policy"):
            if not p_label:
                st.error("Give it a label first.")
            else:
                key = re.sub(r"[^a-z0-9]+", "_", p_label.lower()).strip("_")
                save_investment_policy(
                    key, p_label, insurer=p_insurer or None, policy_no=p_policy_no or None,
                    policy_type=p_type or None, premium_amount=p_premium or None,
                    premium_frequency=p_freq, next_premium_due=p_due.isoformat() if p_due else None,
                    sum_assured=p_sum_assured or None, total_invested=p_total_invested or None,
                    premiums_paid=p_premiums_paid or None, total_premiums=p_total_premiums or None,
                    maturity_date=p_maturity.isoformat() if p_maturity else None,
                    auto_debit_set_up={"Yes": True, "No": False, "Unknown": None}[p_auto_debit],
                    policy_holder=p_holder or None, nominee=p_nominee or None,
                )
                st.success(f"Saved '{p_label}'.")
                st.session_state.inv_policies_loaded = False
                st.rerun()

    if policies:
        st.divider()
        st.markdown("### 📝 Record a new snapshot")
        policy_label = st.selectbox("Policy", list(policy_options.keys()), key="inv_snap_policy")
        key = policy_options[policy_label]
        s_date = st.date_input("As of date", value=date.today(), key="inv_snap_date")
        st.caption("Enter each fund's units & NAV — total will be computed.")
        
        # Get latest snapshot for this policy to pre-fill
        latest_snap = None
        if snap_data:
            p_snaps = [x for x in snap_data if x["label"] == policy_label]
            if p_snaps:
                latest_snap = max(p_snaps, key=lambda x: x["as_of_date"])
        
        funds = []
        if latest_snap and latest_snap["fund_name"]:
            # Pre-fill from latest snapshot
            for f in [x for x in snap_data if x["id"] == latest_snap["id"] and x["fund_name"]]:
                with st.expander(f"Fund: {f['fund_name']}", expanded=True):
                    c1, c2, c3 = st.columns(3)
                    fname = c1.text_input("Fund name", value=f["fund_name"], key=f"fund_name_{f['fund_name']}")
                    units = c2.number_input("Units", value=float(f["units"]) if f["units"] else 0.0, step=0.001, format="%.4f", key=f"fund_units_{f['fund_name']}")
                    nav = c3.number_input("NAV", value=float(f["nav"]) if f["nav"] else 0.0, step=0.01, format="%.2f", key=f"fund_nav_{f['fund_name']}")
                    funds.append({"fund_name": fname, "units": units, "nav": nav, "value": units * nav})
        else:
            # Empty fund row
            with st.expander("Add Fund", expanded=True):
                c1, c2, c3 = st.columns(3)
                fname = c1.text_input("Fund name", key="fund_name_new")
                units = c2.number_input("Units", min_value=0.0, step=0.001, format="%.4f", key="fund_units_new")
                nav = c3.number_input("NAV", min_value=0.0, step=0.01, format="%.2f", key="fund_nav_new")
                if fname:
                    funds.append({"fund_name": fname, "units": units, "nav": nav, "value": units * nav})
        
        total_entered = sum(f["value"] for f in funds)
        st.caption(f"Total of funds entered: ₹{total_entered:,.2f}")
        if st.button("Save snapshot"):
            if not funds:
                st.error("Enter at least one fund with a value.")
            else:
                save_investment_snapshot(key, s_date.isoformat(), total_entered, funds, source="manual")
                st.success(f"Saved snapshot as of {s_date} — total ₹{total_entered:,.2f}")
                st.session_state.inv_snapshots_loaded = False
                st.rerun()

        if snap_data:
            st.markdown("### History")
            hist_df = pd.DataFrame(snap_data)[["as_of_date", "total_value", "source"]]
            st.dataframe(hist_df, use_container_width=True)
            with st.expander("Fund breakdown for latest snapshot"):
                st.dataframe(pd.DataFrame([x for x in snap_data if x["id"] == latest_snap["id"] and x["fund_name"]]), use_container_width=True)

# ------------------------------------------------- Expected & Cross-Check -
def _is_axis_home_loan_debit(description: str, amount: float) -> bool:
    """Kotak narration for the Axis home-loan instalment. The user's statement
    shows it as 'NACH-10-DR-TP ACH ABL-...' (later 'NACH-10-DR-AXIS BANK-')
    for Rs 50,991. Other Axis UPI rows are not the loan."""
    text = (description or "").upper()
    if "ACH ABL" in text or "NACH-10-DR-AXIS" in text or "CLG TO AXIS BANK LTD" in text:
        return True
    return "NACH" in text and "AXIS" in text and 30000 <= float(amount or 0) <= 60000


AXIS_HL_EMI = 50_991.0
AXIS_HL_DISBURSED = 5_872_500.0
AXIS_HL_PREEMI_RATE = 6.80
AXIS_HL_FIRST_DUE = date(2021, 8, 10)
AXIS_HL_FIRST_EMI = date(2024, 2, 10)
AXIS_HL_PREEMI_MONTHS = 30
_AXIS_HL_LINE = re.compile(r"NACH-10-DR-(?:TP ACH ABL|AXIS BANK)|CLG TO AXIS BANK", re.I)
_AXIS_HL_AMOUNT = re.compile(r"(-?\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?)(\(Dr\)|\(Cr\))?")


def _axis_hl_add_month(d: date, n: int = 1) -> date:
    m = d.month - 1 + n
    return date(d.year + m // 12, m % 12 + 1, d.day)


def _axis_hl_schedule(upto: date) -> pd.DataFrame:
    """What the loan file says should have been paid: 30 interest-only
    pre-EMIs at the original 6.80% on the disbursed Rs 58,72,500, then the
    Rs 50,991 instalment Axis actually charged from 10-Feb-2024."""
    rows = []
    prev = date(2021, 7, 10)
    for i in range(AXIS_HL_PREEMI_MONTHS):
        due = _axis_hl_add_month(AXIS_HL_FIRST_DUE, i)
        days = (due - prev).days
        rows.append({
            "Instalment": len(rows) + 1, "Due": due, "Days": days, "Type": "Pre-EMI (interest only)",
            "Expected": round(AXIS_HL_DISBURSED * AXIS_HL_PREEMI_RATE / 100 * days / 365),
        })
        prev = due
    due = AXIS_HL_FIRST_EMI
    while due <= upto:
        rows.append({
            "Instalment": len(rows) + 1, "Due": due, "Days": None, "Type": "EMI (principal + interest)",
            "Expected": AXIS_HL_EMI,
        })
        due = _axis_hl_add_month(due)
    return pd.DataFrame(rows)


@st.cache_data(show_spinner=False, max_entries=50)
def _axis_hl_scan_pdf(data: bytes, name: str, password: str | None) -> list[dict]:
    """Pull the Axis loan rows out of one Kotak statement PDF."""
    import pdfplumber
    out: list[dict] = []
    with pdfplumber.open(io.BytesIO(data), password=password) as pdf:
        for page in pdf.pages:
            for line in (page.extract_text() or "").splitlines():
                if not _AXIS_HL_LINE.search(line):
                    continue
                when = None
                for pat in (r"(\d{1,2}[-/ ]\w{3}[-/ ,]{1,2}\d{2,4})", r"(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})"):
                    m = re.search(pat, line)
                    if m:
                        try:
                            when = pd.to_datetime(m.group(1).replace(",", " ").replace("  ", " "), dayfirst=True).date()
                            break
                        except Exception:
                            when = None
                if when is None:
                    continue
                amounts = [(m.group(1), m.group(2)) for m in _AXIS_HL_AMOUNT.finditer(line)]
                if not amounts:
                    continue
                debits = [a for a, tag in amounts if tag and tag.lower() == "(dr)"]
                raw = debits[0] if debits else amounts[0][0]
                try:
                    amount = abs(float(raw.replace(",", "")))
                except ValueError:
                    continue
                if not 1000 <= amount <= 200000:
                    continue
                out.append({"date": when, "amount": amount, "narration": line.strip(), "file": name})
    return out


def _axis_hl_match(bank_rows: list[dict], upto: date | None = None) -> pd.DataFrame:
    upto = upto or max([r["date"] for r in bank_rows] + [date.today()])
    schedule = _axis_hl_schedule(max(upto, max(r["date"] for r in bank_rows)))
    rows = []
    for _, s in schedule.iterrows():
        due = s["Due"]
        same_month = [
            r for r in bank_rows
            if r["date"].year == due.year and r["date"].month == due.month
        ]
        if s["Type"].startswith("EMI"):
            hit = next((r for r in same_month if abs(r["amount"] - AXIS_HL_EMI) <= 1), same_month[0] if same_month else None)
        else:
            hit = min(same_month, key=lambda r: abs(r["date"] - due)) if same_month else None
        if not hit:
            status = "Not in uploaded statements"
            rows.append({
                "Instalment": s["Instalment"], "Due": due, "Type": s["Type"], "Expected": s["Expected"],
                "Bank date": None, "Bank amount": None, "Difference": None, "Status": status, "Narration": "",
            })
            continue
        diff = round(hit["amount"] - s["Expected"], 2)
        if s["Type"].startswith("EMI"):
            status = "MATCHED" if abs(diff) <= 1 else "AMOUNT DIFFERS"
            if diff > 1:
                status = "PAID ABOVE EXPECTED"
        else:
            status = "MATCHED" if abs(diff) <= 1 else ("PAID ABOVE 6.80% SCHEDULE" if diff > 1 else "PAID BELOW 6.80% SCHEDULE")
        rows.append({
            "Instalment": s["Instalment"], "Due": due, "Type": s["Type"], "Expected": s["Expected"],
            "Bank date": hit["date"], "Bank amount": hit["amount"], "Difference": diff,
            "Status": status, "Narration": hit["narration"][:90],
        })
    return pd.DataFrame(rows)


def _axis_hl_row_style(row):
    status = str(row.get("Status", ""))
    if status == "MATCHED":
        css = "background-color: #C6EFCE"
    elif status.startswith("PAID"):
        css = "background-color: #FFF2CC"
    else:
        css = "background-color: #F2F2F2; color: #777"
    return [css] * len(row)


def _axis_hl_excel(match: pd.DataFrame) -> bytes:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        match.to_excel(xw, sheet_name="Monthly vs Kotak", index=False)
        pd.DataFrame([
            ("Sanctioned", 6_900_000), ("Disbursed / principal", AXIS_HL_DISBURSED),
            ("Pre-EMI months", AXIS_HL_PREEMI_MONTHS), ("Pre-EMI rate on file", AXIS_HL_PREEMI_RATE),
            ("EMI since 10-Feb-2024", AXIS_HL_EMI),
            ("Rate 13-Jul-2021", 6.80), ("Rate 27-Jan-2024", 8.50), ("Rate 25-Dec-2025", 7.25),
        ], columns=["Item", "Value"]).to_excel(xw, sheet_name="Loan and rates", index=False)
        sheet = xw.sheets["Monthly vs Kotak"]
        width = [11, 12, 26, 12, 12, 12, 11, 30, 60]
        for i, w in enumerate(width, 1):
            sheet.column_dimensions[get_column_letter(i)].width = w
        head = PatternFill("solid", fgColor="1F4E79")
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = head
            cell.alignment = Alignment(wrap_text=True)
        for r in range(2, sheet.max_row + 1):
            status = sheet.cell(r, 8).value or ""
            fill = "C6EFCE" if status == "MATCHED" else ("FFF2CC" if str(status).startswith("PAID") else "F2F2F2")
            for c in (1, 2, 4, 5, 6, 7, 8):
                sheet.cell(r, c).fill = PatternFill("solid", fgColor=fill)
            sheet.cell(r, 2).number_format = "DD-MMM-YYYY"
            sheet.cell(r, 5).number_format = "DD-MMM-YYYY"
            for c in (4, 6, 7):
                sheet.cell(r, c).number_format = "#,##0"
        sheet.freeze_panes = "A2"
    return buf.getvalue()


if _active == "🎯 Expected & Cross-Check":
    with st.expander("🏠 Axis home loan PHR065206289041 — match Kotak NACH to the schedule", expanded=False):
        st.caption(
            "EMI in the Kotak statement looks like `10 Aug 2024 NACH-10-DR-TP ACH ABL-... -50,991.00`. "
            "From 2025 the same debit is worded `NACH-10-DR-AXIS BANK`. "
            "The generic Loan EMI rule below refixes the EMI when the rate changes. Axis did not: "
            "EMI stayed ₹50,991 and the rate cut went into principal. Use this panel for that loan."
        )
        st.markdown(
            "**Data source:** the table below reads Axis home-loan NACH debits **from the database** "
            "(saved via the one-click **Extract & save Axis HL NACH debits** button in the 📥 Upload tab). "
            "If the database is empty, upload PDFs here as a fallback."
        )

        # First, try to load from database
        hl_df = load_df()
        hl_rows = []
        if not hl_df.empty:
            db_debits = hl_df[hl_df["direction"] == "debit"]
            for _, r in db_debits.iterrows():
                desc = str(r.get("description") or "")
                amt = float(r.get("amount") or 0)
                if _is_axis_home_loan_debit(desc, amt):
                    hl_rows.append({"date": pd.to_datetime(r["date"]).date(), "amount": amt,
                                    "narration": desc, "file": "app database"})

        # Fallback: manual PDF upload if DB is empty or user wants to supplement
        if not hl_rows:
            st.info("No Axis HL NACH debits found in the database yet. Upload PDFs below or use the one-click import in the 📥 Upload tab.")
            hl_pw_saved = get_pdf_passwords()
            hl_pw_options = ["-- type a new password --"] + [p["label"] for p in hl_pw_saved]
            hl_pw_choice = st.selectbox("Statement password", hl_pw_options, key="axis_hl_pw_choice")
            if hl_pw_choice != "-- type a new password --":
                hl_pw = next(p["password"] for p in hl_pw_saved if p["label"] == hl_pw_choice)
            else:
                hl_pw = st.text_input("PDF password (Kotak statements)", type="password", key="axis_hl_pw_typed")
            hl_files = st.file_uploader(
                "Kotak savings statement PDFs (fallback)", type=["pdf"], accept_multiple_files=True, key="axis_hl_pdfs"
            )
            if st.button("Match uploaded statements", key="axis_hl_scan", type="primary"):
                hl_rows_scan: list[dict] = []
                hl_errs: list[str] = []
                for f in hl_files or []:
                    try:
                        hl_rows_scan.extend(_axis_hl_scan_pdf(f.getvalue(), f.name, hl_pw or None))
                    except Exception as exc:
                        hl_errs.append(f"{f.name}: {type(exc).__name__}")
                for msg in hl_errs:
                    st.warning(f"Could not read {msg}. Check the password for that file.")
                hl_rows.extend(hl_rows_scan)
                st.session_state.axis_hl_rows = hl_rows_scan  # cache for this session
            else:
                # Use cached rows from session state if available
                hl_rows.extend(st.session_state.get("axis_hl_rows") or [])
        else:
            st.success(f"Loaded {len(hl_rows)} Axis HL NACH debits from the database.")

        seen: set = set()
        uniq_rows = []
        for r in hl_rows:
            key = (r["date"], round(float(r["amount"]), 2))
            if key in seen:
                continue
            seen.add(key)
            uniq_rows.append(r)

        if not uniq_rows:
            st.info(
                "Upload the Kotak PDFs above, or import the statements in the Upload tab. "
                "Without statements there is nothing to compare. "
                "The same match is already in Axis_HomeLoan_BankMatch_PHR065206289041.xlsx."
            )
        else:
            hl_match = _axis_hl_match(uniq_rows)
            st.dataframe(
                hl_match.style.apply(_axis_hl_row_style, axis=1),
                use_container_width=True, hide_index=True,
            )
            matched_n = int((hl_match["Status"] == "MATCHED").sum())
            higher_n = int(hl_match["Status"].str.startswith("PAID").sum())
            missing_n = int(hl_match["Status"].str.startswith("Not in").sum())
            st.caption(
                f"{len(hl_match)} instalments: {matched_n} matched, {higher_n} paid above the 6.80% pre-EMI schedule, "
                f"{missing_n} not in the uploaded statements."
            )
            st.download_button(
                "⬇️ Download this match (Excel)",
                _axis_hl_excel(hl_match),
                file_name=f"Axis_HomeLoan_Match_{date.today().isoformat()}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="axis_hl_dl",
            )
            if st.button("Import this loan into Expected rules", key="import_axis_hl"):
                rule_id = fr.make_rule_id("Axis Home Loan PHR065206289041", "Loan EMI")
                save_rule({
                    "id": rule_id,
                    "name": "Axis Home Loan PHR065206289041",
                    "rule_type": "Loan EMI",
                    "counterparty_type": "Bank",
                    "counterparty_name": "Axis Bank",
                    "account_key": None,
                    "match_category": "Home Loan EMI",
                    "principal": 5872500,
                    "annual_rate": 7.70,
                    "tenure_months": 210,
                    "start_date": date(2024, 2, 10),
                    "frequency": "Monthly",
                    "active": True,
                })
                for eff, rate in (
                    (date(2025, 12, 25), 7.25),
                ):
                    save_rate_change({
                        "id": uuid.uuid4().hex[:16],
                        "rule_id": rule_id,
                        "effective_date": eff,
                        "new_annual_rate": rate,
                    })
                st.success(
                    "Saved. EMI stays ₹50,991 when the rate changes, matching Axis. "
                    "Rate history from bank letters: 6.80% (sanction), 8.50% (27-Jan-2024), 7.25% (25-Dec-2025). "
                    "Upload Kotak statements to match each NACH-10-DR-TP ACH ABL / NACH-10-DR-AXIS BANK debit."
                )
                st.rerun()

    st.caption(
        "Define what you EXPECT — savings interest at a rate, credit-card cashback at a rate, "
        "a loan on its own amortization schedule, or any other fixed recurring transfer with a "
        "bank, institute, your office, or a relative — then check whether the real transactions "
        "actually match, are missing, or differ."
    )

    masters = get_account_master()
    account_options = {m["label"]: m["key"] for m in masters}

    with st.expander("➕ Add a rule", expanded=not get_rules()):
        name = st.text_input("Name", placeholder="e.g. Axis savings interest, Kotak IOC cashback, HDFC home loan")
        c1, c2, c3 = st.columns(3)
        rule_type = c1.selectbox("Type", fr.RULE_TYPES, key="new_rule_type")
        counterparty_type = c2.selectbox("Counterparty", fr.COUNTERPARTY_TYPES)
        counterparty_name = c3.text_input("Counterparty name (optional)", placeholder="e.g. Axis Bank, Rahul")

        account_label = st.selectbox(
            "Account this applies to", ["-- none --"] + list(account_options.keys()),
            help="Add the account first in the Accounts tab if it's not listed yet.",
        )
        account_key = account_options.get(account_label)

        rule = {"name": name, "rule_type": rule_type, "counterparty_type": counterparty_type,
                "counterparty_name": counterparty_name or None, "account_key": account_key}

        if rule_type == "Interest":
            c1, c2, c3 = st.columns(3)
            rule["rate_percent"] = c1.number_input("Annual interest rate %", min_value=0.0, step=0.1, format="%.2f")
            rule["basis_amount"] = c2.number_input("Balance this rate applies to (₹)", min_value=0.0, step=1000.0)
            rule["frequency"] = c3.selectbox("Credited", fr.FREQUENCIES)
            rule["match_category"] = st.text_input("Category actual credits should have",
                                                     value="Bank Interest Income")
        elif rule_type == "Cashback":
            c1, c2, c3 = st.columns(3)
            rule["rate_percent"] = c1.number_input("Cashback rate %", min_value=0.0, step=0.1, format="%.2f")
            rule["basis_category"] = c2.text_input("Spend category it applies to (blank = all spend)",
                                                     placeholder="e.g. Fuel")
            rule["frequency"] = c3.selectbox("Credited", fr.FREQUENCIES, key="cb_freq")
            rule["match_category"] = st.text_input("Category actual credits should have",
                                                     value="Cashback/Rewards")
        elif rule_type == "Loan EMI":
            c1, c2, c3 = st.columns(3)
            rule["principal"] = c1.number_input("Loan principal (₹)", min_value=0.0, step=10000.0)
            rule["annual_rate"] = c2.number_input("Annual interest rate %", min_value=0.0, step=0.1, format="%.2f")
            rule["tenure_months"] = int(c3.number_input("Tenure (months)", min_value=1, step=1, value=60))
            rule["start_date"] = st.date_input("First EMI date")
            rule["match_category"] = st.text_input("Category actual debits should have",
                                                     value="Home Loan EMI" if counterparty_type != "Relative" else "Personal Loan EMI")
        else:  # Recurring
            c1, c2, c3 = st.columns(3)
            rule["expected_amount"] = c1.number_input("Expected amount (₹)", min_value=0.0, step=100.0)
            rule["due_day"] = int(c2.number_input("Roughly which day of month", min_value=1, max_value=31, step=1, value=1))
            rule["direction"] = c3.selectbox("Direction", ["credit", "debit"])
            rule["match_category"] = st.text_input("Category actual transactions should have (optional)")

        if st.button("Save rule"):
            if not name:
                st.error("Give it a name first.")
            else:
                rule["id"] = fr.make_rule_id(name, rule_type)
                save_rule(rule)
                st.success(f"Saved rule '{name}'.")
                st.rerun()

    st.divider()
    rules = get_rules()
    if not rules:
        st.info("No rules yet — add one above.")
    else:
        target_month = st.date_input("Check the period containing", value=date.today(), key="rules_period")
        df = load_df()

        account_labels = {m["key"]: m["label"] for m in masters}
        rows_out = []
        for rule in rules:
            period_start, period_end = fr.period_bounds(rule.get("frequency") or "Monthly", target_month)
            rc = None
            if rule["rule_type"] == "Loan EMI" and rule.get("start_date"):
                stored_changes = get_rate_changes(rule["id"])
                if stored_changes:
                    rc = fr.rate_changes_for_schedule(rule["start_date"], stored_changes)
            # Axis kept the EMI at Rs 50,991 when the rate fell. Other loans still refix.
            keep_emi = "PHR065206289041" in (rule.get("name") or "")
            result = fr.cross_check(rule, df, period_start, period_end, rate_changes=rc, refix_emi=not keep_emi)
            rows_out.append({
                "Name": rule["name"],
                "Type": rule["rule_type"],
                "Counterparty": f"{rule.get('counterparty_type') or ''} {rule.get('counterparty_name') or ''}".strip(),
                "Account": account_labels.get(rule.get("account_key"), rule.get("account_key")),
                "Period": f"{period_start.date()} to {period_end.date()}",
                "Expected": result["expected"],
                "Actual": result["actual"],
                "Status": result["status"],
                "_id": rule["id"],
            })
        result_df = pd.DataFrame(rows_out)

        def _status_color(val):
            base = "color: white; font-weight: 600; "
            return base + {
                "Matched": "background-color: #1e7a34",
                "Mismatch": "background-color: #b06a1a",
                "Missing": "background-color: #b02a2a",
            }.get(val, "background-color: #555; ")

        st.dataframe(
            result_df.drop(columns=["_id"]).style.map(_status_color, subset=["Status"]),
            use_container_width=True,
        )

        for rule in rules:
            if rule["rule_type"] == "Loan EMI" and rule.get("principal") and rule.get("tenure_months"):
                with st.expander(f"📐 Amortization schedule — {rule['name']}"):
                    stored_changes = get_rate_changes(rule["id"])
                    if stored_changes:
                        st.markdown("**Rate changes on record:**")
                        for c in stored_changes:
                            cc1, cc2 = st.columns([5, 1])
                            cc1.write(f"{c['effective_date']}: → {c['new_annual_rate']}%")
                            if cc2.button("Remove", key=f"rm_rate_{c['id']}"):
                                delete_rate_change(c["id"])
                                st.rerun()
                    with st.form(key=f"add_rate_change_{rule['id']}"):
                        st.caption("Record a floating-rate reset — the EMI recalculates on the balance "
                                   "at that date for whatever tenure remains, keeping the original payoff date.")
                        c1, c2 = st.columns(2)
                        eff_date = c1.date_input("Effective from", key=f"eff_date_{rule['id']}")
                        new_rate = c2.number_input("New annual rate %", min_value=0.0, step=0.1,
                                                    format="%.2f", key=f"new_rate_{rule['id']}")
                        if st.form_submit_button("Add rate change"):
                            save_rate_change({
                                "id": uuid.uuid4().hex[:16], "rule_id": rule["id"],
                                "effective_date": eff_date, "new_annual_rate": new_rate,
                            })
                            st.rerun()

                    rc = fr.rate_changes_for_schedule(rule["start_date"], stored_changes) if stored_changes else None
                    schedule = fr.amortization_schedule(
                        rule["principal"], rule.get("annual_rate") or 0,
                        int(rule["tenure_months"]), rule["start_date"], rate_changes=rc,
                        refix_emi="PHR065206289041" not in (rule.get("name") or ""),
                    )
                    st.dataframe(schedule, use_container_width=True, height=250)

        del_name = st.selectbox("Delete a rule", ["-- none --"] + [r["name"] for r in rules])
        if del_name != "-- none --" and st.button("Delete selected rule"):
            match = next(r for r in rules if r["name"] == del_name)
            delete_rule(match["id"])
            st.success(f"Deleted '{del_name}'.")
            st.rerun()

# -------------------------------------------------- Bulk Archive Upload tab -
if _active == "📦 Bulk Archive Upload":
    st.caption(
        "Upload the entire local contract-note archive (Dhan + 5paisa) to Supabase Storage, "
        "so the app can parse/reconcile them. Files already uploaded are skipped. "
        "The Note Coverage tab shows what's on disk; this tab makes those files available in the cloud."
    )

    ROOT = Path(__file__).resolve().parent

    # --- Helper for real-time upload process ---
    def run_bulk_upload(brokers_to_upload=None):
        from core.archive_utils import find_archive_files
        from core.file_storage import upload_file, ensure_bucket
        from core.storage import get_upload_batches, save_upload_batch
        from config import note_archive
        import uuid

        storage_cfg = {
            "url": st.secrets["supabase_storage"]["url"],
            "service_role_key": st.secrets["supabase_storage"]["service_role_key"],
        }
        ensure_bucket(storage_cfg["url"], storage_cfg["service_role_key"])
        
        already = {b.get("file_storage_path") for b in get_upload_batches() 
                   if b.get("file_storage_path") and b["file_storage_path"].startswith("contract_notes/")}

        target_brokers = brokers_to_upload or list(note_archive.BROKERS)
        all_files_to_upload = []
        for b in target_brokers:
            all_files_to_upload.extend(find_archive_files(b, str(ROOT)))

        if not all_files_to_upload:
            st.info("No contract notes found to upload.")
            return

        # Group by date for batching
        from collections import defaultdict
        by_date = defaultdict(list)
        for f in all_files_to_upload:
            by_date[f["date"]].append(f)

        sorted_dates = sorted(by_date.keys())
        total_files = len(all_files_to_upload)
        
        progress_bar = st.progress(0)
        status_text = st.empty()
        
        uploaded_count = 0
        failed_count = 0
        
        for idx, date_str in enumerate(sorted_dates):
            day_files = by_date[date_str]
            batch_path = f"contract_notes/{day_files[0]['broker']}/{date_str}/"
            
            to_upload_now = []
            for f in day_files:
                s_path = batch_path + f["filename"]
                if s_path not in already:
                    to_upload_now.append((f, s_path))
            
            if to_upload_now:
                batch_id = uuid.uuid4().hex[:16]
                uploaded_in_batch = []
                for f, s_path in to_upload_now:
                    status_text.text(f"Uploading {f['filename']}...")
                    with open(f["local_path"], "rb") as pdf:
                        ok, msg = upload_file(storage_cfg["url"], storage_cfg["service_role_key"], s_path, pdf.read(), "application/pdf")
                    if ok:
                        uploaded_in_batch.append(s_path)
                    else:
                        failed_count += 1
                
                if uploaded_in_batch:
                    save_upload_batch({
                        "id": batch_id,
                        "source_file": f"{day_files[0]['broker']} contract notes {date_str}",
                        "source_type": f"contract_note_archive:{day_files[0]['broker']}",
                        "parsed_count": 0, "saved_count": 0, "skipped_count": 0,
                        "file_storage_path": batch_path,
                    })
                uploaded_count += len(uploaded_in_batch)

            # Update progress bar based on dates processed
            progress = (idx + 1) / len(sorted_dates)
            progress_bar.progress(progress)
            status_text.text(f"Processed {date_str} ({idx+1}/{len(sorted_dates)} days)")

        status_text.empty()
        progress_bar.empty()
        st.success(f"Upload complete. {uploaded_count} files uploaded, {failed_count} failed.")
        st.rerun()

    if st.button("Scan local archive (dry-run)", key="archive_scan"):
        import subprocess, sys
        result = subprocess.run(
            [sys.executable, "scripts/bulk_upload_archive.py", "--dry-run"],
            capture_output=True, text=True, cwd=ROOT,
        )
        st.text(result.stdout)
        if result.stderr:
            st.error(result.stderr)

    st.divider()

    c1, c2 = st.columns(2)
    with c1:
        if st.button("Upload Dhan contract notes", key="archive_upload_dhan"):
            run_bulk_upload(["Dhan"])
    with c2:
        if st.button("Upload 5paisa contract notes", key="archive_upload_5paisa"):
            run_bulk_upload(["5paisa"])

    if st.button("Upload all contract notes (Dhan + 5paisa)", key="archive_upload_all"):
        run_bulk_upload()

    st.divider()
    st.markdown("### Uploaded batches (contract notes)")

    batches = [b for b in get_upload_batches()
               if b.get("source_type", "").startswith("contract_note_archive")]
    if not batches:
        st.info("No contract-note archive batches uploaded yet.")
    else:
        st.dataframe(
            pd.DataFrame([{
                "Date": b["uploaded_at"],
                "Broker": b["source_type"].split(":")[-1],
                "Label": b["source_file"],
                "Storage folder": b["file_storage_path"],
                "Batch ID": b["id"][:8],
            } for b in batches]),
            use_container_width=True, hide_index=True,
        )


