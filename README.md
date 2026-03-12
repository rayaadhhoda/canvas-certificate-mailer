# Certificate Generator

Automated certificate generation and email delivery pipeline for course completion programs.

Reads Canvas LMS gradebook exports (CSV), identifies students who completed all required assignments, generates personalized PDF certificates, and emails them — tracking everything in a persistent registry to prevent duplicates.

---

## Features

- **Automatic completion detection** — reads one or more Canvas gradebook CSVs; configurable required assignment columns
- **PDF generation** — replaces a name placeholder in a template PDF using [PyMuPDF](https://pymupdf.readthedocs.io/), auto-scales font for long names
- **Email delivery** — sends certificate as PDF attachment via SMTP (Gmail / Google Workspace / any SMTP relay)
- **Persistent registry** — `certificate_registry.json` tracks every certificate issued and every email sent; re-runs never produce duplicates
- **Delivery status tracking** — each entry carries `email_status`: `pending` / `delivered` / `failed`; failed sends are automatically retried on the next run
- **Edge case handling** — strips accents, preserves hyphens, supports manual email overrides for names that don't map cleanly to `first.last@institution.edu`
- **Dry-run mode** — preview exactly who would be emailed and to what address before sending anything

---

## Setup

### 1. Prerequisites

```bash
python3 -m venv venv
source venv/bin/activate
pip install pymupdf
```

### 2. Place your files

Put the following in the same folder as `generate_certificates.py`:

| File | Description |
|---|---|
| `certificate_template.pdf` | Your PDF template (must contain the text `NAME HERE`) |
| `*.csv` | Canvas gradebook exports (any number) |

### 3. Configure credentials

```bash
cp email_config.example.json email_config.json
```

Edit `email_config.json` with your SMTP credentials. For Gmail, generate an [App Password](https://myaccount.google.com/apppasswords) (requires 2-Step Verification).

### 4. (Optional) Fix email edge cases

```bash
cp email_overrides.example.json email_overrides.json
```

Add entries for students whose names don't cleanly map to `first.last@institution.edu`.

---

## Usage

```bash
# Full run: generate new certs + email new completers
python3 generate_certificates.py

# Preview emails without sending anything
python3 generate_certificates.py --dry-run

# Send emails only (skip certificate generation)
python3 generate_certificates.py --email-only
```

---

## How completion is determined

A student is considered a completer if **all 5 required assignment columns** have a score > 0:

| Column index | Assignment |
|---|---|
| 6 | Module 1 Quiz |
| 7 | Module 2 Quiz |
| 8 | Module 3 Quiz |
| 9 | Hands-on AI Action |
| 10 | Final Course Reflection |

Edit `REQUIRED_COLS` in the script to match your course structure.

---

## Registry schema

```json
{
  "issued": {
    "First Last": {
      "issued_at":     "2026-03-03T12:00:00",
      "pdf_file":      "certificates/First_Last.pdf",
      "email_status":  "delivered",
      "emailed_at":    "2026-03-03T12:05:00",
      "email_address": "first.last@institution.edu"
    }
  }
}
```

---

## Security & Privacy

- **Never commit** `email_config.json`, `email_overrides.json`, `certificate_registry.json`, or any `.csv` files — all are in `.gitignore`
- The registry and CSVs contain student PII — store them locally and handle per your institution's data policies (e.g. FERPA)
- Revoke your App Password and API tokens if they are ever exposed
