#!/usr/bin/env python3
"""
Certificate Generator + Email Delivery Program.

Each run:
  1. Scans all CSV grade files for new completers
  2. Generates a certificate PDF for each new completer
  3. Looks up their email (derived from name; overrides file for edge cases)
  4. Sends the PDF as an email attachment
  5. Records everything in certificate_registry.json (no duplicates ever)

Usage:
    python3 generate_certificates.py              # full run
    python3 generate_certificates.py --dry-run    # preview emails, don't send
    python3 generate_certificates.py --email-only # send to those with cert but not yet emailed
"""

import csv
import json
import os
import glob
import re
import sys
import smtplib
import unicodedata
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
import fitz  # PyMuPDF

# ──────────────────────────── CONFIG ────────────────────────────────────────

TEMPLATE_PDF     = "certificate_template.pdf"
OUTPUT_DIR       = "certificates"
REGISTRY_FILE    = "certificate_registry.json"
SUMMARY_FILE     = "completion_summary.txt"
EMAIL_CONFIG     = "email_config.json"
EMAIL_OVERRIDES  = "email_overrides.json"

REQUIRED_COLS = [6, 7, 8, 9, 10]   # Module 1-3, Hands-on, Final Reflection

NAME_COLOR    = (0x23/255, 0x1f/255, 0x20/255)
NAME_FONT     = "helv"
MAX_FONT_SIZE = 33.0
MIN_FONT_SIZE = 16.0
NAME_CENTER_X = 396.0
NAME_Y_TOP    = 290.39
NAME_Y_BOT    = 338.01

# ──────────────────────────── REGISTRY ──────────────────────────────────────

def load_registry(path: str) -> dict:
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"issued": {}}


def save_registry(registry: dict, path: str):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(registry, f, indent=2, ensure_ascii=False)


def already_issued(registry: dict, name: str) -> bool:
    return name in registry["issued"]


def already_emailed(registry: dict, name: str) -> bool:
    """Only True for successfully delivered emails — failures get retried."""
    entry = registry["issued"].get(name, {})
    return entry.get("email_status") == "delivered"


def record_issued(registry: dict, name: str, pdf_path: str):
    registry["issued"][name] = {
        "issued_at":    datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "pdf_file":     pdf_path,
        "email_status": "pending",
    }


def record_emailed(registry: dict, name: str, email: str):
    registry["issued"][name]["email_status"]  = "delivered"
    registry["issued"][name]["emailed_at"]    = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    registry["issued"][name]["email_address"] = email


def record_email_failed(registry: dict, name: str, email: str, error: str):
    registry["issued"][name]["email_status"]   = "failed"
    registry["issued"][name]["email_failed_at"]= datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    registry["issued"][name]["email_address"]  = email
    registry["issued"][name]["email_error"]    = error

# ──────────────────────────── EMAIL LOOKUP ──────────────────────────────────

def load_email_config(path: str) -> dict | None:
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    # Check if credentials have been filled in
    if "YOUR_EMAIL" in cfg.get("smtp_user", "") or "YOUR_APP_PASSWORD" in cfg.get("smtp_password", ""):
        return None
    return cfg


def load_overrides(path: str) -> dict:
    """Return name → email mapping from email_overrides.json."""
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {name: info["email"] for name, info in data.get("overrides", {}).items()
            if info.get("email")}


def derive_email(name: str) -> tuple[str, bool]:
    """
    Derive email (first.last@example.com) from a 'First Last' name.

    Handles:
      - Accent stripping: é→e, ñ→n, etc.
      - Hyphens preserved within name parts (e.g. Hernandez-Barron)
      - Multi-word names: uses first word as first name, last word as surname
        (marked low-confidence so the overrides file can correct them)

    Returns (email, is_high_confidence).
    """
    # Strip accents via NFKD normalisation
    nfkd = unicodedata.normalize("NFKD", name)
    ascii_name = "".join(c for c in nfkd if not unicodedata.combining(c))
    # Keep only letters, spaces, and hyphens; lowercase
    cleaned = re.sub(r"[^a-zA-Z \-]", "", ascii_name).strip().lower()
    parts = cleaned.split()

    if len(parts) < 2:
        return (None, False)

    first = parts[0]
    last  = parts[-1]
    high_confidence = (len(parts) == 2)
    return (f"{first}.{last}@example.com", high_confidence)


def resolve_email(name: str, overrides: dict) -> tuple[str | None, str]:
    """
    Return (email_address, source) for a student name.
    source is one of: 'override', 'derived_high', 'derived_low', 'unknown'
    """
    # 1. Check overrides file first (manual corrections take priority)
    if name in overrides:
        return (overrides[name], "override")

    # 2. Derive from name
    email, high = derive_email(name)
    if email:
        source = "derived_high" if high else "derived_low"
        return (email, source)

    return (None, "unknown")

# ──────────────────────────── CERTIFICATE PDF ───────────────────────────────

def fit_font_size(text: str, max_width: float,
                  max_size: float, min_size: float) -> float:
    size = max_size
    while size >= min_size:
        if fitz.get_text_length(text, fontname=NAME_FONT, fontsize=size) <= max_width:
            return size
        size -= 0.5
    return min_size


def make_certificate(template_path: str, student_name: str, out_path: str):
    doc  = fitz.open(template_path)
    page = doc[0]
    name_rect = fitz.Rect(200, NAME_Y_TOP - 2, 595, NAME_Y_BOT + 4)
    page.add_redact_annot(name_rect, fill=(1, 1, 1))
    page.apply_redactions()
    max_w     = name_rect.width - 10
    font_size = fit_font_size(student_name, max_w, MAX_FONT_SIZE, MIN_FONT_SIZE)
    tw        = fitz.get_text_length(student_name, fontname=NAME_FONT, fontsize=font_size)
    x         = NAME_CENTER_X - tw / 2
    y         = NAME_Y_BOT - 2
    page.insert_text(fitz.Point(x, y), student_name,
                     fontname=NAME_FONT, fontsize=font_size, color=NAME_COLOR)
    doc.save(out_path, garbage=4, deflate=True)
    doc.close()

# ──────────────────────────── EMAIL SENDING ─────────────────────────────────

def build_email(cfg: dict, to_name: str, to_email: str, pdf_path: str) -> MIMEMultipart:
    first_name = to_name.split()[0].title()
    msg = MIMEMultipart()
    msg["From"]    = f"{cfg['from_name']} <{cfg['from_address']}>"
    msg["To"]      = to_email
    msg["Subject"] = cfg["email_subject"]

    body_text = cfg["email_body"].format(first_name=first_name)
    msg.attach(MIMEText(body_text, "plain"))

    with open(pdf_path, "rb") as f:
        pdf_data = f.read()
    attachment = MIMEApplication(pdf_data, _subtype="pdf")
    attachment.add_header("Content-Disposition", "attachment",
                          filename=os.path.basename(pdf_path))
    msg.attach(attachment)
    return msg


def send_email(cfg: dict, msg: MIMEMultipart) -> None:
    with smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"]) as server:
        server.ehlo()
        server.starttls()
        server.login(cfg["smtp_user"], cfg["smtp_password"])
        server.send_message(msg)

# ──────────────────────────── CSV HELPERS ───────────────────────────────────

def parse_name(raw: str) -> str:
    raw = raw.strip().strip('"')
    if "," in raw:
        last, first = raw.split(",", 1)
        return f"{first.strip()} {last.strip()}"
    return raw.strip()


def is_complete(row: list) -> bool:
    for idx in REQUIRED_COLS:
        if idx >= len(row):
            return False
        val = row[idx].strip()
        if not val or val.lower() == "n/a":
            return False
        try:
            if float(val) <= 0:
                return False
        except ValueError:
            return False
    return True


def safe_filename(name: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|]', '_', name)
    return safe.replace(" ", "_")

# ──────────────────────────── MAIN ──────────────────────────────────────────

def main():
    dry_run    = "--dry-run"    in sys.argv
    email_only = "--email-only" in sys.argv

    script_dir    = os.path.dirname(os.path.abspath(__file__))
    template      = os.path.join(script_dir, TEMPLATE_PDF)
    out_dir       = os.path.join(script_dir, OUTPUT_DIR)
    registry_path = os.path.join(script_dir, REGISTRY_FILE)
    summary_path  = os.path.join(script_dir, SUMMARY_FILE)
    config_path   = os.path.join(script_dir, EMAIL_CONFIG)
    overrides_path= os.path.join(script_dir, EMAIL_OVERRIDES)

    os.makedirs(out_dir, exist_ok=True)

    if dry_run:
        print("🔍 DRY-RUN MODE — no emails will be sent, no registry changes saved.\n")

    # ── Load supporting files ─────────────────────────────────────────────────
    registry  = load_registry(registry_path)
    overrides = load_overrides(overrides_path)
    email_cfg = load_email_config(config_path)

    if email_cfg:
        print(f"📧 Email config loaded (sending from: {email_cfg['smtp_user']})")
    else:
        print("⚠️  Email config not set up — certificates will be generated but NOT emailed.")
        print(f"   → Fill in {EMAIL_CONFIG} with your SMTP credentials to enable email.\n")

    previously_issued = len(registry["issued"])
    print(f"📋 Registry: {previously_issued} certificate(s) on record.\n")

    # ── Phase 1: Scan CSVs (skip if --email-only) ────────────────────────────
    cert_succeeded, cert_failed = [], []

    if not email_only:
        if not os.path.exists(template):
            print(f"ERROR: Template not found: {template}")
            return

        csv_files = sorted(glob.glob(os.path.join(script_dir, "*.csv")))
        if not csv_files:
            print("No CSV files found.")
            return

        completers: set[str] = set()
        total_rows = 0
        print(f"Reading {len(csv_files)} CSV file(s)...")
        for csv_path in csv_files:
            print(f"  → {os.path.basename(csv_path)}")
            with open(csv_path, newline="", encoding="utf-8-sig") as f:
                rows = list(csv.reader(f))
            for row in rows[2:]:
                if not row or not row[0].strip():
                    continue
                total_rows += 1
                if is_complete(row):
                    completers.add(parse_name(row[0]))

        new_completers = sorted(n for n in completers if not already_issued(registry, n))
        already_done   = sorted(n for n in completers if already_issued(registry, n))

        print(f"\n{total_rows:,} rows scanned. {len(completers):,} total qualifiers.")
        print(f"  ↳ {len(already_done):,} already had certificates (skipped).")
        print(f"  ↳ {len(new_completers):,} new — generating now.\n")

        for name in new_completers:
            rel_path = os.path.join(OUTPUT_DIR, safe_filename(name) + ".pdf")
            out_path = os.path.join(script_dir, rel_path)
            try:
                make_certificate(template, name, out_path)
                record_issued(registry, name, rel_path)
                cert_succeeded.append(name)
                print(f"  ✓ cert  {name}")
            except Exception as e:
                cert_failed.append((name, str(e)))
                print(f"  ✗ cert  {name}  ERROR: {e}")
    else:
        print("📬 --email-only mode: skipping certificate generation.\n")

    # ── Phase 2: Send emails ─────────────────────────────────────────────────
    # Send to: (a) certs just generated + (b) anyone with cert but not yet emailed
    to_email = sorted(
        name for name in registry["issued"]
        if not already_emailed(registry, name)
    )

    email_succeeded, email_failed, email_skipped = [], [], []

    if to_email:
        print(f"\n{'[DRY-RUN] ' if dry_run else ''}📧 Emailing {len(to_email)} student(s)...\n")
        for name in to_email:
            email_addr, source = resolve_email(name, overrides)
            if not email_addr:
                email_skipped.append((name, "could not derive email"))
                print(f"  ⚠  skip   {name}  (no email found)")
                continue

            confidence_tag = "" if source in ("override", "derived_high") else " [LOW CONFIDENCE]"
            pdf_rel  = registry["issued"][name].get("pdf_file", "")
            pdf_path = os.path.join(script_dir, pdf_rel) if pdf_rel else None

            if not pdf_path or not os.path.exists(pdf_path):
                email_skipped.append((name, f"PDF not found: {pdf_path}"))
                print(f"  ⚠  skip   {name}  (PDF missing)")
                continue

            if dry_run:
                print(f"  ✉  would send → {email_addr}{confidence_tag}   [{source}]  ({name})")
                email_succeeded.append((name, email_addr))
                continue

            try:
                msg = build_email(email_cfg, name, email_addr, pdf_path)
                send_email(email_cfg, msg)
                record_emailed(registry, name, email_addr)
                email_succeeded.append((name, email_addr))
                print(f"  ✓ email  {name} → {email_addr}{confidence_tag}")
            except Exception as e:
                record_email_failed(registry, name, email_addr, str(e))
                email_failed.append((name, email_addr, str(e)))
                print(f"  ✗ email  {name} → {email_addr}  ERROR: {e}")
    else:
        print("\n✅ No new emails to send.")

    # ── Save registry ─────────────────────────────────────────────────────────
    if not dry_run:
        save_registry(registry, registry_path)
        print(f"\n💾 Registry saved ({len(registry['issued'])} total entries)")

    # ── Write summary ─────────────────────────────────────────────────────────
    run_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(summary_path, "w", encoding="utf-8") as f:
        tag = " [DRY-RUN]" if dry_run else ""
        f.write(f"CERTIFICATE + EMAIL RUN SUMMARY{tag}  ({run_time})\n{'='*60}\n\n")

        f.write(f"New certs generated : {len(cert_succeeded)}\n")
        f.write(f"Cert errors         : {len(cert_failed)}\n")
        f.write(f"Emails sent         : {len(email_succeeded)}\n")
        f.write(f"Email errors        : {len(email_failed)}\n")
        f.write(f"Email skipped       : {len(email_skipped)}\n\n")

        if cert_succeeded:
            f.write("NEW CERTIFICATES:\n")
            for n in cert_succeeded: f.write(f"  {n}\n")
            f.write("\n")

        if email_succeeded:
            f.write("EMAILS SENT:\n")
            for n, addr in email_succeeded: f.write(f"  {n} → {addr}\n")
            f.write("\n")

        if email_skipped:
            f.write("EMAILS SKIPPED (check email_overrides.json):\n")
            for n, reason in email_skipped: f.write(f"  {n}: {reason}\n")
            f.write("\n")

        if email_failed:
            f.write("EMAIL ERRORS:\n")
            for n, addr, err in email_failed: f.write(f"  {n} → {addr}: {err}\n")
            f.write("\n")

        if cert_failed:
            f.write("CERT ERRORS:\n")
            for n, err in cert_failed: f.write(f"  {n}: {err}\n")

    print(f"📄 Summary → {SUMMARY_FILE}")
    if dry_run:
        print("\n💡 This was a dry run. To send for real, remove --dry-run.")
    if not email_cfg and to_email:
        print(f"\n💡 Fill in {EMAIL_CONFIG} with your SMTP credentials to enable emailing.")


if __name__ == "__main__":
    main()
