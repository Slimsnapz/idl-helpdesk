import csv
from datetime import datetime, time as dt_time, timedelta
from email.message import EmailMessage
from functools import wraps
import io
import json
import mimetypes
import os
import secrets
import smtplib
import sqlite3
import threading
import time
from dotenv import load_dotenv
from flask import Flask, Response, flash, g, redirect, render_template, request, session, url_for
import requests
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

IDL_LOCATIONS = [
    "Jos - Head Office",
    "Jos - Vom",
    "Abuja - Maitama",
    "Abuja - Gwagwalada",
    "Lagos - Ajuwon",
]

IDL_DEPARTMENTS = [
    "Agribusiness & Consulting",
    "Chairman's Office",
    "Facilities",
    "Finance",
    "Human Resources",
    "IT Department",
    "Internal Audit & Control",
    "Logistics & Distribution",
    "MD Suite",
    "MD's/COO's Office",
    "Processing",
    "Procurement",
    "Quality Assurance",
    "Sales & Marketing",
    "Store",
    "Technical Services",
]

APPROVAL_DEPENDENCIES = [
    "Finance Department (Payment / Fund Release)",
    "Procurement Department (Vendor Quote / LPO)",
    "MD / COO / Executive Management Approval",
    "Departmental HOD Approval",
    "IT Manager Approval",
    "External Vendor / Spare Parts Delivery",
]

# --- OFFICIAL IDL WORKING HOURS (07:30 AM - 04:00 PM, MON-FRI = 8.5 hrs / 510 mins per business day) ---
WORK_START = dt_time(7, 30)
WORK_END = dt_time(16, 0)
BUSINESS_DAY_HOURS = 8.5

PMC_CATEGORY_SLAS = {
    "Network & Connectivity": {
        "ack_mins": 30,
        "res_hours": 4.0,
        "escalation_hours": 1.0,
        "pmc_area": "Network & Connectivity Support (30m Ack / 4h Working Restore)",
    },
    "Odoo & Business Applications": {
        "ack_mins": 60,
        "res_hours": 8.5,
        "escalation_hours": 8.5,
        "pmc_area": "Odoo & Business App Support (1h Ack / 1 Business Day Cybrosis Escalation)",
    },
    "Google Workspace / Email / Cloud Apps": {
        "ack_mins": 60,
        "res_hours": 8.5,
        "escalation_hours": 8.5,
        "pmc_area": "Cloud & Productivity Apps (1h Ack / 1 Business Day Resolve)",
    },
    "Website & Digital Platforms (IDL / FarmFresh)": {
        "ack_mins": 30,
        "res_hours": 4.0,
        "escalation_hours": 1.0,
        "pmc_area": "Website & Digital Platform Support (30m Report / 1h Investigate)",
    },
    "Hardware & Software Troubleshooting": {
        "ack_mins": 120,
        "res_hours": 17.0,
        "escalation_hours": 8.5,
        "pmc_area": "Hardware & Software Troubleshooting (2h Ack / 2 Business Days Routine Resolve)",
    },
    "User Onboarding & Offboarding": {
        "ack_mins": 120,
        "res_hours": 17.0,
        "escalation_hours": 8.5,
        "pmc_area": "User Onboarding & Offboarding (Pre-Resumption / Last Working Day)",
    },
    "Work Tools & Device Deployment": {
        "ack_mins": 120,
        "res_hours": 17.0,
        "escalation_hours": 8.5,
        "pmc_area": "Work Tools Configuration & Deployment (2 Business Days)",
    },
    "Security & Access Control": {
        "ack_mins": 30,
        "res_hours": 8.5,
        "escalation_hours": 1.0,
        "pmc_area": "Preventive Maintenance & Security (Immediate Escalation)",
    },
    "General IT Support": {
        "ack_mins": 120,
        "res_hours": 8.5,
        "escalation_hours": 8.5,
        "pmc_area": "Helpdesk & User Support (2h Ack / Routine Resolution)",
    },
}

IDL_CATEGORIES = list(PMC_CATEGORY_SLAS.keys())

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

app = Flask(__name__)
app.secret_key = os.environ.get(
    "SECRET_KEY", "idl-integrated-dairies-secret-2026"
)

DATABASE = os.path.join(BASE_DIR, "idl_helpdesk.db")
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "pdf"}

ENFORCE_IDL_DOMAIN = (
    os.environ.get("ENFORCE_IDL_DOMAIN", "True").lower() == "true"
)
BOOTSTRAP_ADMIN_EMAIL = os.environ.get(
    "BOOTSTRAP_ADMIN_EMAIL", "ssaleem@idlgroup.com.ng"
).lower()
BOOTSTRAP_ADMIN_NAME = os.environ.get("BOOTSTRAP_ADMIN_NAME", "Sani Saleem")
BOOTSTRAP_ADMIN_PASS = os.environ.get("BOOTSTRAP_ADMIN_PASS", "")

# --- SNIPE-IT REST API CONFIGURATION ---
SNIPEIT_URL = os.environ.get("SNIPEIT_URL", "").rstrip("/")
SNIPEIT_API_TOKEN = os.environ.get("SNIPEIT_API_TOKEN", "")
SNIPEIT_REPAIR_STATUS_ID = os.environ.get("SNIPEIT_REPAIR_STATUS_ID", "").strip()
SNIPEIT_READY_STATUS_ID = os.environ.get("SNIPEIT_READY_STATUS_ID", "").strip()

# --- EMAIL / SMTP CONFIGURATION ---
MAIL_ENABLED = os.environ.get("MAIL_ENABLED", "False").lower() == "true"
SMTP_SERVER = os.environ.get("SMTP_SERVER", "smtp.gmail.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
IT_ALERT_EMAIL = os.environ.get("IT_ALERT_EMAIL", "")


def get_sla_rule(category):
  return PMC_CATEGORY_SLAS.get(
      category,
      {
          "ack_mins": 120,
          "res_hours": 8.5,
          "escalation_hours": 8.5,
          "pmc_area": "Helpdesk & User Support (2h Ack / 1 Business Day Resolve)",
      },
  )


def ticket_thread_headers(ticket_code, category, is_reply=False):
  """Ensures Gmail groups every message for a ticket into ONE single conversation thread."""
  base_subject = f"[{ticket_code}] IDL IT Support — {category}"
  subject = f"Re: {base_subject}" if is_reply else base_subject
  root_msg_id = f"<ticket-{ticket_code.lower()}@idlgroup.com.ng>"
  return subject, root_msg_id


def _format_idl_subject(ticket_code, subject_text):
  prefix = f"[{ticket_code}]" if ticket_code else ""
  text = (subject_text or "").strip()
  if prefix and not text.startswith(prefix):
    return f"{prefix} {text}".strip()
  return text


_SNIPEIT_SESSION = requests.Session()
_SNIPEIT_ASSET_CACHE = {}
_SNIPEIT_CACHE_TTL = 60


def snipeit_headers():
  return {
      "Authorization": f"Bearer {SNIPEIT_API_TOKEN}",
      "Accept": "application/json",
      "User-Agent": "Mozilla/5.0 (IDL-Helpdesk/1.0)",
      "Content-Type": "application/json",
  }


def fetch_staff_snipeit_assets(staff_email, branch_location=""):
  """Fetches personal devices checked out to staff_email AND shared devices assigned to their branch Location in Snipe-IT."""
  cache_key = (
      (staff_email or "").strip().lower(),
      (branch_location or "").strip().lower(),
  )
  cached = _SNIPEIT_ASSET_CACHE.get(cache_key)
  if cached and (time.time() - cached[0]) < _SNIPEIT_CACHE_TTL:
    return cached[1]
  result = {"personal": [], "shared": []}
  if not SNIPEIT_URL or not SNIPEIT_API_TOKEN:
    _SNIPEIT_ASSET_CACHE[cache_key] = (time.time(), result)
    return result

  def _format_asset(item):
    tag = item.get("asset_tag") or ""
    serial = item.get("serial") or ""
    model_name = (item.get("model") or {}).get("name") or "Device"
    cat_name = (item.get("category") or {}).get("name") or "Hardware"
    identifier = tag or serial
    label = (
        f"[{cat_name}] {model_name} — Tag: {tag or 'N/A'} | SN:"
        f" {serial or 'N/A'}"
    )
    return {
        "id": item.get("id"),
        "identifier": identifier,
        "tag": tag,
        "serial": serial,
        "model": model_name,
        "category": cat_name,
        "label": label,
    }

  try:
    if staff_email:
      u_resp = _SNIPEIT_SESSION.get(
          f"{SNIPEIT_URL}/api/v1/users",
          headers=snipeit_headers(),
          params={"search": staff_email, "limit": 5},
          timeout=10,
      )
      if u_resp.status_code == 200:
        matched_user = next(
            (
                u
                for u in u_resp.json().get("rows", [])
                if (u.get("email") or "").strip().lower()
                == staff_email.lower()
            ),
            None,
        )
        if matched_user:
          a_resp = _SNIPEIT_SESSION.get(
              f"{SNIPEIT_URL}/api/v1/users/{matched_user['id']}/assets",
              headers=snipeit_headers(),
              timeout=10,
          )
          if a_resp.status_code == 200:
            result["personal"] = [
                _format_asset(item)
                for item in a_resp.json().get("rows", [])
            ]

    if branch_location:
      loc_resp = _SNIPEIT_SESSION.get(
          f"{SNIPEIT_URL}/api/v1/locations",
          headers=snipeit_headers(),
          params={"search": branch_location, "limit": 5},
          timeout=10,
      )
      if loc_resp.status_code == 200:
        matched_loc = next(
            (
                loc
                for loc in loc_resp.json().get("rows", [])
                if (loc.get("name") or "").strip().lower()
                == branch_location.lower()
            ),
            None,
        )
        if matched_loc:
          hw_resp = _SNIPEIT_SESSION.get(
              f"{SNIPEIT_URL}/api/v1/hardware",
              headers=snipeit_headers(),
              params={"location_id": matched_loc["id"], "limit": 25},
              timeout=10,
          )
          if hw_resp.status_code == 200:
            personal_ids = {p["id"] for p in result["personal"]}
            for item in hw_resp.json().get("rows", []):
              assigned_to = item.get("assigned_to") or {}
              if (
                  item.get("id") not in personal_ids
                  and assigned_to.get("type") == "location"
              ):
                result["shared"].append(_format_asset(item))
  except Exception as e:
    print(f"[Snipe-IT Lookup Skipped] {e}")

  _SNIPEIT_ASSET_CACHE[cache_key] = (time.time(), result)
  return result


def log_snipeit_maintenance(asset_tag_or_serial, title, notes, start_date):
  """Creates a Maintenance audit entry on the matching asset inside Snipe-IT."""
  if not SNIPEIT_URL or not SNIPEIT_API_TOKEN or not asset_tag_or_serial:
    return False, "Snipe-IT API not configured in .env"
  try:
    search_resp = _SNIPEIT_SESSION.get(
        f"{SNIPEIT_URL}/api/v1/hardware",
        headers=snipeit_headers(),
        params={"search": asset_tag_or_serial, "limit": 5},
        timeout=11,
    )
    rows = (
        search_resp.json().get("rows", [])
        if search_resp.status_code == 200
        else []
    )
    if not rows:
      return False, f"No Snipe-IT asset matched '{asset_tag_or_serial}'"

    asset_id = rows[0]["id"]
    maint_resp = _SNIPEIT_SESSION.post(
        f"{SNIPEIT_URL}/api/v1/maintenances",
        headers=snipeit_headers(),
        json={
            "asset_id": asset_id,
            "asset_maintenance_type": "Maintenance",
            "title": title[:100],
            "start_date": start_date,
            "completion_date": start_date,
            "notes": notes,
        },
        timeout=11,
    )
    if maint_resp.status_code in (200, 201):
      return True, f"Logged maintenance on Snipe-IT asset #{asset_id}"
    return False, f"Snipe-IT returned status {maint_resp.status_code}"
  except Exception as e:
    return False, str(e)


def update_snipeit_asset_status(asset_tag_or_serial, status_id_str):
  """Updates an asset's status label in Snipe-IT (e.g. In Repair vs Ready to Deploy)."""
  if (
      not SNIPEIT_URL
      or not SNIPEIT_API_TOKEN
      or not asset_tag_or_serial
      or not status_id_str.isdigit()
  ):
    return False
  try:
    search_resp = _SNIPEIT_SESSION.get(
        f"{SNIPEIT_URL}/api/v1/hardware",
        headers=snipeit_headers(),
        params={"search": asset_tag_or_serial, "limit": 5},
        timeout=11,
    )
    rows = (
        search_resp.json().get("rows", [])
        if search_resp.status_code == 200
        else []
    )
    if not rows:
      return False
    asset_id = rows[0]["id"]
    patch_resp = _SNIPEIT_SESSION.patch(
        f"{SNIPEIT_URL}/api/v1/hardware/{asset_id}",
        headers=snipeit_headers(),
        json={"status_id": int(status_id_str)},
        timeout=11,
    )
    return patch_resp.status_code in (200, 201)
  except Exception as e:
    print(f"[Snipe-IT Status Sync Skipped] {e}")
    return False


def parse_dt(dt_str):
  if not dt_str:
    return None
  for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
    try:
      return datetime.strptime(dt_str.strip(), fmt)
    except ValueError:
      continue
  return None


def is_within_working_hours(dt):
  if dt.weekday() >= 5:
    return False
  return WORK_START <= dt.time() <= WORK_END


def business_minutes_between(start_dt, end_dt):
  """Counts ONLY working minutes between Mon-Fri 07:30 and 16:00."""
  if not start_dt or not end_dt or end_dt <= start_dt:
    return 0.0
  total_mins = 0.0
  cur_date = start_dt.date()
  end_date = end_dt.date()
  while cur_date <= end_date:
    if cur_date.weekday() < 5:
      day_start = datetime.combine(cur_date, WORK_START)
      day_end = datetime.combine(cur_date, WORK_END)
      seg_start = max(start_dt, day_start)
      seg_end = min(end_dt, day_end)
      if seg_end > seg_start:
        total_mins += (seg_end - seg_start).total_seconds() / 60.0
    cur_date += timedelta(days=1)
  return total_mins


def format_working_hours(avg_hours):
  if avg_hours is None:
    return "N/A"
  mins = avg_hours * 60.0
  if mins < 60:
    return f"{int(round(mins))} working mins"
  return f"{round(avg_hours, 1)} working hrs"


def allowed_file(filename):
  return (
      "." in filename
      and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
  )


def save_uploaded_file(file_storage, prefix=""):
  if not file_storage or file_storage.filename == "":
    return "", None
  if not allowed_file(file_storage.filename):
    return None, None
  clean_name = secure_filename(file_storage.filename)
  timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
  saved_name = f"{prefix}{timestamp}_{clean_name}"
  saved_path = os.path.join(app.config["UPLOAD_FOLDER"], saved_name)
  file_storage.save(saved_path)
  return saved_name, saved_path


def build_email_message(
    to_email,
    subject,
    text_body,
    html_body=None,
    attachment_path=None,
    reply_to=None,
    message_id=None,
    in_reply_to=None,
):
  msg = EmailMessage()
  msg["Subject"] = subject
  msg["From"] = f"IDL IT Support <{SMTP_USER}>"
  msg["To"] = to_email
  if reply_to:
    msg["Reply-To"] = reply_to
  if message_id:
    msg["Message-ID"] = message_id
  if in_reply_to:
    msg["In-Reply-To"] = in_reply_to
    msg["References"] = in_reply_to
  msg.set_content(text_body)
  if html_body:
    msg.add_alternative(html_body, subtype="html")
  if attachment_path and os.path.exists(attachment_path):
    mime_type, _ = mimetypes.guess_type(attachment_path)
    maintype, subtype = (
        mime_type.split("/", 1) if mime_type else ("application", "octet-stream")
    )
    with open(attachment_path, "rb") as f:
      msg.add_attachment(
          f.read(),
          maintype=maintype,
          subtype=subtype,
          filename=os.path.basename(attachment_path),
      )
  return msg


def send_email_sync(
    to_email,
    subject,
    text_body,
    html_body=None,
    attachment_path=None,
    reply_to=None,
    message_id=None,
    in_reply_to=None,
):
  msg = build_email_message(
      to_email,
      subject,
      text_body,
      html_body=html_body,
      attachment_path=attachment_path,
      reply_to=reply_to,
      message_id=message_id,
      in_reply_to=in_reply_to,
  )
  with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=15) as server:
    server.starttls()
    server.login(SMTP_USER, SMTP_PASSWORD)
    server.send_message(msg)


def send_email_async(
    to_email,
    subject,
    text_body,
    html_body=None,
    attachment_path=None,
    reply_to=None,
    message_id=None,
    in_reply_to=None,
):
  if not MAIL_ENABLED or not to_email or not SMTP_USER or not SMTP_PASSWORD:
    return

  def _send():
    try:
      send_email_sync(
          to_email,
          subject,
          text_body,
          html_body=html_body,
          attachment_path=attachment_path,
          reply_to=reply_to,
          message_id=message_id,
          in_reply_to=in_reply_to,
      )
    except Exception as e:
      print(f"[Email Error] Failed to send to {to_email}: {e}")

  threading.Thread(target=_send, daemon=True).start()


def get_db():
  db = getattr(g, "_database", None)
  if db is None:
    db = g._database = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
  return db


@app.teardown_appcontext
def close_connection(exception):
  db = getattr(g, "_database", None)
  if db is not None:
    db.close()


def init_db():
  with app.app_context():
    db = get_db()
    db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                phone TEXT DEFAULT '',
                password_hash TEXT NOT NULL,
                location TEXT NOT NULL,
                department TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'staff',
                is_active INTEGER NOT NULL DEFAULT 1,
                has_seen_tutorial INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)
    db.execute("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_code TEXT UNIQUE,
                staff_name TEXT NOT NULL,
                staff_email TEXT NOT NULL,
                staff_phone TEXT DEFAULT '',
                location TEXT NOT NULL,
                department TEXT NOT NULL,
                asset_tag TEXT,
                device_summary TEXT DEFAULT '',
                is_device_return INTEGER DEFAULT 0,
                intake_condition TEXT DEFAULT '',
                charger_returned TEXT DEFAULT '',
                loaner_asset_tag TEXT DEFAULT '',
                bench_root_cause TEXT DEFAULT '',
                category TEXT NOT NULL,
                priority TEXT NOT NULL,
                description TEXT NOT NULL,
                attachment TEXT DEFAULT '',
                status TEXT DEFAULT 'Open',
                resolution_notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                resolved_at TEXT DEFAULT '',
                acknowledged_at TEXT DEFAULT '',
                acknowledged_by_name TEXT DEFAULT '',
                acknowledged_by_email TEXT DEFAULT '',
                handled_by_name TEXT DEFAULT '',
                handled_by_email TEXT DEFAULT '',
                logged_after_hours INTEGER DEFAULT 0,
                submitted_ip TEXT DEFAULT '',
                escalated_to TEXT DEFAULT '',
                escalated_at TEXT DEFAULT '',
                escalation_target_date TEXT DEFAULT '',
                last_followup_at TEXT DEFAULT '',
                is_routine INTEGER DEFAULT 1,
                hold_started_at TEXT DEFAULT '',
                total_hold_mins REAL DEFAULT 0.0,
                approval_dependency TEXT DEFAULT '',
                approval_ref TEXT DEFAULT '',
                approval_proof TEXT DEFAULT '',
                request_type TEXT DEFAULT 'ticket',
                payload_json TEXT DEFAULT ''
            )
        """)
    db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                sender_role TEXT NOT NULL,
                sender_name TEXT NOT NULL,
                sender_email TEXT DEFAULT '',
                message TEXT NOT NULL,
                status_change TEXT DEFAULT '',
                proof_file TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (ticket_id) REFERENCES tickets (id)
            )
        """)
    db.execute("""
            CREATE TABLE IF NOT EXISTS ticket_holds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                ticket_code TEXT NOT NULL,
                dependency_type TEXT NOT NULL,
                reference_note TEXT NOT NULL,
                proof_file TEXT DEFAULT '',
                paused_at TEXT NOT NULL,
                resumed_at TEXT DEFAULT '',
                working_mins_held REAL DEFAULT 0.0,
                paused_by_name TEXT NOT NULL,
                paused_by_email TEXT NOT NULL,
                resumed_by_name TEXT DEFAULT '',
                resumed_by_email TEXT DEFAULT '',
                FOREIGN KEY (ticket_id) REFERENCES tickets (id)
            )
        """)
    db.execute("""
            CREATE TABLE IF NOT EXISTS ops_checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                check_type TEXT NOT NULL,
                target_name TEXT NOT NULL,
                location TEXT NOT NULL,
                status TEXT NOT NULL,
                findings TEXT DEFAULT '',
                action_taken TEXT DEFAULT '',
                checked_by_name TEXT DEFAULT '',
                checked_by_email TEXT DEFAULT '',
                checked_at TEXT NOT NULL
            )
        """)
    db.execute("""
            CREATE TABLE IF NOT EXISTS pm_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month_label TEXT NOT NULL,
                location TEXT NOT NULL,
                scheduled_count INTEGER DEFAULT 0,
                completed_count INTEGER DEFAULT 0,
                deferred_count INTEGER DEFAULT 0,
                deferral_reason TEXT DEFAULT '',
                revised_date TEXT DEFAULT '',
                endpoint_av_verified INTEGER DEFAULT 1,
                docs_audited INTEGER DEFAULT 1,
                notes TEXT DEFAULT '',
                recorded_by_name TEXT DEFAULT '',
                recorded_by_email TEXT DEFAULT '',
                recorded_at TEXT NOT NULL
            )
        """)
    db.execute("""
            CREATE TABLE IF NOT EXISTS vendor_issues (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_name TEXT NOT NULL,
                ticket_code TEXT DEFAULT '',
                issue_summary TEXT NOT NULL,
                agreed_action TEXT DEFAULT '',
                target_date TEXT NOT NULL,
                status TEXT DEFAULT 'Open',
                last_followup_at TEXT NOT NULL,
                escalated_to_manager INTEGER DEFAULT 0,
                notes TEXT DEFAULT '',
                logged_by_name TEXT DEFAULT '',
                logged_by_email TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
        """)

    # Safe schema migrations for existing SQLite databases
    existing_u = [
        r["name"] for r in db.execute("PRAGMA table_info(users)").fetchall()
    ]
    if "phone" not in existing_u:
      db.execute("ALTER TABLE users ADD COLUMN phone TEXT DEFAULT ''")
    if "has_seen_tutorial" not in existing_u:
      db.execute(
          "ALTER TABLE users ADD COLUMN has_seen_tutorial INTEGER NOT NULL"
          " DEFAULT 0"
      )

    ticket_cols = {
        "staff_phone": "TEXT DEFAULT ''",
        "device_summary": "TEXT DEFAULT ''",
        "is_device_return": "INTEGER DEFAULT 0",
        "intake_condition": "TEXT DEFAULT ''",
        "charger_returned": "TEXT DEFAULT ''",
        "loaner_asset_tag": "TEXT DEFAULT ''",
        "bench_root_cause": "TEXT DEFAULT ''",
        "resolved_at": "TEXT DEFAULT ''",
        "attachment": "TEXT DEFAULT ''",
        "acknowledged_at": "TEXT DEFAULT ''",
        "acknowledged_by_name": "TEXT DEFAULT ''",
        "acknowledged_by_email": "TEXT DEFAULT ''",
        "handled_by_name": "TEXT DEFAULT ''",
        "handled_by_email": "TEXT DEFAULT ''",
        "logged_after_hours": "INTEGER DEFAULT 0",
        "submitted_ip": "TEXT DEFAULT ''",
        "escalated_to": "TEXT DEFAULT ''",
        "escalated_at": "TEXT DEFAULT ''",
        "escalation_target_date": "TEXT DEFAULT ''",
        "last_followup_at": "TEXT DEFAULT ''",
        "is_routine": "INTEGER DEFAULT 1",
        "hold_started_at": "TEXT DEFAULT ''",
        "total_hold_mins": "REAL DEFAULT 0.0",
        "approval_dependency": "TEXT DEFAULT ''",
        "approval_ref": "TEXT DEFAULT ''",
        "approval_proof": "TEXT DEFAULT ''",
        "request_type": "TEXT DEFAULT 'ticket'",
        "payload_json": "TEXT DEFAULT ''",
    }
    existing_t = [
        r["name"] for r in db.execute("PRAGMA table_info(tickets)").fetchall()
    ]
    for col, col_def in ticket_cols.items():
      if col not in existing_t:
        db.execute(f"ALTER TABLE tickets ADD COLUMN {col} {col_def}")

    existing_m = [
        r["name"]
        for r in db.execute("PRAGMA table_info(ticket_messages)").fetchall()
    ]
    if "sender_email" not in existing_m:
      db.execute(
          "ALTER TABLE ticket_messages ADD COLUMN sender_email TEXT DEFAULT ''"
      )
    if "proof_file" not in existing_m:
      db.execute(
          "ALTER TABLE ticket_messages ADD COLUMN proof_file TEXT DEFAULT ''"
      )

    for tbl, cols in [
        ("ops_checks", ["checked_by_name", "checked_by_email"]),
        ("pm_records", ["recorded_by_name", "recorded_by_email"]),
        ("vendor_issues", ["logged_by_name", "logged_by_email"]),
    ]:
      ex = [r["name"] for r in db.execute(f"PRAGMA table_info({tbl})").fetchall()]
      for c in cols:
        if c not in ex:
          db.execute(f"ALTER TABLE {tbl} ADD COLUMN {c} TEXT DEFAULT ''")

    has_super = db.execute(
        "SELECT id FROM users WHERE role = 'super_admin' LIMIT 1"
    ).fetchone()
    if not has_super and BOOTSTRAP_ADMIN_PASS:
      now = datetime.now().strftime("%Y-%m-%d %H:%M")
      db.execute(
          """
              INSERT OR IGNORE INTO users (
                  full_name, email, phone, password_hash, location, department, role, is_active, created_at
              ) VALUES (?, ?, '', ?, 'Jos - Vom', 'IT Department', 'super_admin', 1, ?)
          """,
          (
              BOOTSTRAP_ADMIN_NAME,
              BOOTSTRAP_ADMIN_EMAIL,
              generate_password_hash(BOOTSTRAP_ADMIN_PASS),
              now,
          ),
      )

    db.commit()


def current_user():
  uid = session.get("user_id")
  if not uid:
    return None
  db = get_db()
  user = db.execute(
      "SELECT * FROM users WHERE id = ? AND is_active = 1", (uid,)
  ).fetchone()
  return dict(user) if user else None


ALLOWED_HR_ROLES = {"it_staff", "it support", "super_admin", "super admin"}
HR_DEPARTMENTS = {"Human Resources"}


def _can_manage_hr_requests():
  u = current_user()
  if not u:
    return False
  role = (u.get("role") or "").strip().lower()
  dept = (u.get("department") or "").strip()
  return (role in ALLOWED_HR_ROLES) or (dept in HR_DEPARTMENTS)


def login_required(f):
  @wraps(f)
  def decorated_function(*args, **kwargs):
    if not current_user():
      flash("Please sign in to access the IDL IT Helpdesk.", "warning")
      return redirect(url_for("login"))
    return f(*args, **kwargs)
  return decorated_function


def it_staff_required(f):
  @wraps(f)
  def decorated_function(*args, **kwargs):
    u = current_user()
    if not u or u["role"] not in ("it_staff", "super_admin"):
      flash("Access restricted to authorized IT Support personnel.", "danger")
      return redirect(url_for("login"))
    return f(*args, **kwargs)
  return decorated_function


def super_admin_required(f):
  @wraps(f)
  def decorated_function(*args, **kwargs):
    u = current_user()
    if not u or u["role"] != "super_admin":
      flash("Access restricted to Super Admin privileges.", "danger")
      return redirect(url_for("admin"))
    return f(*args, **kwargs)
  return decorated_function


def hr_access_required(f):
  @wraps(f)
  def decorated_function(*args, **kwargs):
    if not _can_manage_hr_requests():
      flash(
          "Access restricted to Human Resources, IT Support, or Super Admin.",
          "danger",
      )
      return redirect(url_for("index"))
    return f(*args, **kwargs)
  return decorated_function


@app.context_processor
def inject_portal_flags():
  show_tutorial = False
  u = current_user()
  if u:
    show_tutorial = (u.get("has_seen_tutorial") or 0) == 0
  return {
      "show_tutorial": show_tutorial,
      "can_manage_hr_requests": _can_manage_hr_requests(),
  }


@app.route("/api/tutorial-seen", methods=["POST"])
@login_required
def tutorial_seen():
  u = current_user()
  db = get_db()
  db.execute(
      "UPDATE users SET has_seen_tutorial = 1 WHERE id = ?", (u["id"],)
  )
  db.commit()
  return ("", 204)


@app.errorhandler(413)
def file_too_large(e):
  flash("File upload is too large. Maximum allowed size is 5 MB.", "danger")
  return redirect(request.referrer or url_for("index"))


# --- UNIFIED AUTHENTICATION (SIGN IN, SELF-REGISTRATION, PASSWORD RESET) ---


@app.route("/login", methods=["GET", "POST"])
def login():
  if request.method == "POST":
    email = request.form["email"].strip().lower()
    password = request.form["password"]

    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE email = ? AND is_active = 1", (email,)
    ).fetchone()

    if user and check_password_hash(user["password_hash"], password):
      session.clear()
      session["user_id"] = user["id"]
      session["is_admin"] = user["role"] in ("it_staff", "super_admin")
      session["admin_role"] = user["role"]
      session["admin_name"] = user["full_name"]
      session["admin_email"] = user["email"]

      if user["role"] in ("it_staff", "super_admin"):
        return redirect(url_for("admin"))
      return redirect(url_for("index"))

    flash("Invalid email address or password, or account inactive.", "danger")

  return render_template(
      "login.html",
      locations=IDL_LOCATIONS,
      departments=IDL_DEPARTMENTS,
      enforce_idl_domain=ENFORCE_IDL_DOMAIN,
  )


@app.route("/register", methods=["POST"])
def register_staff():
  full_name = request.form["full_name"].strip()
  email = request.form["email"].strip().lower()
  phone = request.form.get("phone", "").strip()
  password = request.form["password"]
  location = request.form["location"].strip()
  department = request.form["department"].strip()
  is_auxiliary = request.form.get("is_auxiliary") == "1"
  aux_id_or_tag = request.form.get("aux_id_or_tag", "").strip().upper()

  if not phone:
    flash(
        "Please enter your Phone / WhatsApp number so IT Support can reach you"
        " quickly.",
        "danger",
    )
    return redirect(url_for("login"))

  if ENFORCE_IDL_DOMAIN and not email.endswith("@idlgroup.com.ng"):
    if not is_auxiliary:
      flash(
          "Please register with your assigned @idlgroup.com.ng work email, or"
          " tick the Auxiliary Staff option if you have not been issued a"
          " company email.",
          "danger",
      )
      return redirect(url_for("login"))
    if not aux_id_or_tag:
      flash(
          "Auxiliary staff registering without an @idlgroup.com.ng email must"
          " provide their IDL Staff ID or assigned Device Tag (e.g."
          " IDL-0012).",
          "danger",
      )
      return redirect(url_for("login"))

  if len(password) < 6:
    flash("Please choose a password with at least 6 characters.", "danger")
    return redirect(url_for("login"))

  if location not in IDL_LOCATIONS or department not in IDL_DEPARTMENTS:
    flash("Please select a valid Branch Location and Department.", "danger")
    return redirect(url_for("login"))

  db = get_db()
  if db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
    flash(
        "An account with this email already exists. Please sign in.",
        "warning",
    )
    return redirect(url_for("login"))

  display_name = (
      f"{full_name} [Aux: {aux_id_or_tag}]"
      if (is_auxiliary and aux_id_or_tag)
      else full_name
  )
  now = datetime.now().strftime("%Y-%m-%d %H:%M")
  cur = db.execute(
      """
          INSERT INTO users (full_name, email, phone, password_hash, location, department, role, is_active, created_at)
          VALUES (?, ?, ?, ?, ?, ?, 'staff', 1, ?)
      """,
      (
          display_name,
          email,
          phone,
          generate_password_hash(password),
          location,
          department,
          now,
      ),
  )
  db.commit()

  session.clear()
  session["user_id"] = cur.lastrowid
  session["is_admin"] = False
  flash(
      f"Account created! Welcome to the IDL IT Helpdesk, {display_name}.",
      "success",
  )
  return redirect(url_for("index"))


@app.route("/logout")
def logout():
  session.clear()
  flash("Signed out successfully.", "info")
  return redirect(url_for("login"))


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
  if request.method == "POST":
    email = request.form["email"].strip().lower()
    db = get_db()
    user = db.execute(
        "SELECT * FROM users WHERE email = ? AND is_active = 1", (email,)
    ).fetchone()

    if user:
      token = secrets.token_urlsafe(24)
      expiry = (datetime.now() + timedelta(minutes=15)).strftime(
          "%Y-%m-%d %H:%M"
      )
      session["pw_reset"] = {
          "email": email,
          "token": token,
          "expires_at": expiry,
      }
      reset_url = url_for("reset_password", token=token, _external=True)

      if MAIL_ENABLED and SMTP_USER and SMTP_PASSWORD:
        send_email_async(
            email,
            "IDL IT Helpdesk — Password Reset Link",
            f"Hi {user['full_name']},\n\nClick the link below within 15 minutes"
            f" to reset your IDL IT Helpdesk password:\n{reset_url}\n\nIf you"
            " did not request this, ignore this email.",
        )
        flash(
            f"Password reset link sent to {email}. Check your inbox (valid"
            " for 15 minutes).",
            "success",
        )
      else:
        flash(
            f"Email sending is off in local mode. Reset link: {reset_url}",
            "info",
        )
    else:
      flash(
          "If that email is registered and active, a reset link has been"
          " issued.",
          "info",
      )
    return redirect(url_for("login"))

  return render_template("forgot_password.html")


@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
  reset_data = session.get("pw_reset")
  if not reset_data or reset_data.get("token") != token:
    flash("Invalid or expired password reset link.", "danger")
    return redirect(url_for("login"))

  exp_dt = parse_dt(reset_data.get("expires_at"))
  if not exp_dt or datetime.now() > exp_dt:
    session.pop("pw_reset", None)
    flash(
        "This password reset link has expired. Please request a new one.",
        "warning",
    )
    return redirect(url_for("forgot_password"))

  if request.method == "POST":
    new_pass = request.form["new_password"]
    if len(new_pass) < 6:
      flash("Password must be at least 6 characters.", "danger")
      return redirect(url_for("reset_password", token=token))

    db = get_db()
    db.execute(
        "UPDATE users SET password_hash = ? WHERE email = ?",
        (generate_password_hash(new_pass), reset_data["email"]),
    )
    db.commit()
    session.pop("pw_reset", None)
    flash(
        "Password updated! You can now sign in with your new password.",
        "success",
    )
    return redirect(url_for("login"))

  return render_template("reset_password.html", email=reset_data["email"])


# --- STAFF PORTAL & HR LIFECYCLE ROUTES ---


@app.route("/", methods=["GET", "POST"])
@login_required
def index():
  user = current_user()

  if request.method == "POST":
    staff_name = user["full_name"]
    staff_email = user["email"]
    staff_phone = request.form.get(
        "staff_phone", user.get("phone", "")
    ).strip()
    location = request.form.get("location", user["location"]).strip()
    department = request.form.get("department", user["department"]).strip()

    selected_device = request.form.get("selected_device", "").strip()
    manual_tag = request.form.get("asset_tag", "").strip().upper()
    is_device_return = 1 if request.form.get("is_device_return") == "1" else 0
    device_summary = ""

    if selected_device == "NON_DEVICE":
      asset_tag = ""
      device_summary = "Non-Device / Cloud / Software Issue"
      is_device_return = 0
    elif selected_device == "SHARED_UNLISTED":
      shared_type = request.form.get(
          "shared_device_type", "Shared Equipment"
      ).strip()
      asset_tag = manual_tag
      device_summary = (
          f"Shared ({shared_type}) — Tag: {asset_tag}"
          if asset_tag
          else f"Shared / Departmental ({shared_type})"
      )
      is_device_return = 0
    elif "||" in selected_device:
      asset_tag, device_summary = selected_device.split("||", 1)
      asset_tag = asset_tag.strip().upper()
      device_summary = device_summary.strip()
      if device_summary.startswith("Shared:"):
        is_device_return = 0
    else:
      asset_tag = manual_tag
      device_summary = (
          f"Manual Tag/SN: {asset_tag}" if asset_tag else "Unlisted Device"
      )

    category = request.form["category"]
    priority = request.form["priority"]
    description = request.form["description"].strip()
    now_dt = datetime.now()
    now = now_dt.strftime("%Y-%m-%d %H:%M")
    after_hours_flag = 0 if is_within_working_hours(now_dt) else 1
    client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "")

    request_type = "ticket"
    payload_data = {}
    if category == "User Onboarding & Offboarding" and _can_manage_hr_requests():
      hr_mode = request.form.get("hr_mode", "onboarding").strip().lower()
      request_type = "offboarding" if hr_mode == "offboarding" else "onboarding"
      if request_type == "onboarding":
        payload_data = {
            "personal_email": request.form.get("hr_personal_email", "").strip(),
            "odoo_reference_user": request.form.get("hr_odoo_ref", "").strip(),
            "hardware_items": request.form.getlist("hr_hardware"),
            "create_email": 1 if request.form.get("hr_create_email") else 0,
            "create_odoo": 1 if request.form.get("hr_create_odoo") else 0,
        }
      else:
        payload_data = {
            "work_email": request.form.get("hr_work_email", "").strip(),
            "hr_requester": request.form.get("hr_requester", "").strip(),
            "deactivate_email": 1 if request.form.get("hr_deact_email") else 0,
            "deactivate_odoo": 1 if request.form.get("hr_deact_odoo") else 0,
            "assets_checked_in": 1 if request.form.get("hr_assets_returned") else 0,
        }

    if location not in IDL_LOCATIONS or department not in IDL_DEPARTMENTS:
      flash("Please select a valid Location and Department.", "danger")
      return redirect(url_for("index"))

    attachment_filename, saved_filepath = save_uploaded_file(
        request.files.get("screenshot")
    )
    if attachment_filename is None:
      flash(
          "Unsupported file format. Please upload PNG, JPG, JPEG, GIF, WEBP,"
          " or PDF.",
          "danger",
      )
      return redirect(url_for("index"))

    db = get_db()
    if staff_phone and staff_phone != (user.get("phone") or ""):
      db.execute(
          "UPDATE users SET phone = ? WHERE id = ?",
          (staff_phone, user["id"]),
      )

    cursor = db.execute(
        """
            INSERT INTO tickets (
                staff_name, staff_email, staff_phone, location, department, asset_tag,
                device_summary, is_device_return, category, priority,
                description, attachment, status, created_at, updated_at,
                resolved_at, logged_after_hours, submitted_ip, request_type, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?, ?, '', ?, ?, ?, ?)
        """,
        (
            staff_name,
            staff_email,
            staff_phone,
            location,
            department,
            asset_tag,
            device_summary,
            is_device_return,
            category,
            priority,
            description,
            attachment_filename,
            now,
            now,
            after_hours_flag,
            client_ip,
            request_type,
            json.dumps(payload_data) if payload_data else "",
        ),
    )

    row_id = cursor.lastrowid
    ticket_code = f"IDL-{1000 + row_id}"
    db.execute(
        "UPDATE tickets SET ticket_code = ? WHERE id = ?",
        (ticket_code, row_id),
    )
    db.commit()

    if is_device_return and asset_tag:
      update_snipeit_asset_status(asset_tag, SNIPEIT_REPAIR_STATUS_ID)

    admin_url = url_for("admin", _external=True)
    subject, root_msg_id = ticket_thread_headers(
        ticket_code, category, is_reply=False
    )
    return_line = (
        "Device Handover: Staff is bringing/returning this device to IT\n"
        if is_device_return
        else ""
    )
    hr_line = (
        f"HR Payload: {json.dumps(payload_data)}\n" if payload_data else ""
    )

    it_text_body = (
        f"New IT Support Ticket: {ticket_code}\n"
        f"Staff: {staff_name} ({staff_email})\n"
        f"Phone / WhatsApp: {staff_phone or 'Not provided'}\n"
        f"Branch & Dept: {location} • {department}\n"
        f"Category: {category} | Urgency: {priority}\n"
        f"Device: {device_summary or asset_tag or 'Not Device-Specific'}\n"
        f"{return_line}{hr_line}\n"
        f"Issue Details:\n{description}\n\n"
        f"Manage Ticket: {admin_url}\n"
    )
    send_email_async(
        IT_ALERT_EMAIL,
        subject,
        it_text_body,
        attachment_path=saved_filepath,
        reply_to=staff_email,
        message_id=root_msg_id,
    )

    session["submitted_ticket"] = {
        "code": ticket_code,
        "email": staff_email,
        "after_hours": after_hours_flag,
    }
    return redirect(url_for("index"))

  submitted = session.pop("submitted_ticket", None)
  db = get_db()
  my_tickets = db.execute(
      "SELECT ticket_code, category, status, created_at, handled_by_name FROM"
      " tickets WHERE staff_email = ? ORDER BY id DESC LIMIT 5",
      (user["email"],),
  ).fetchall()

  snipeit_assets = fetch_staff_snipeit_assets(user["email"], user["location"])

  return render_template(
      "index.html",
      submitted_code=submitted["code"] if submitted else None,
      staff_email=submitted["email"] if submitted else user["email"],
      submitted_after_hours=submitted["after_hours"] if submitted else 0,
      staff_user={
          "name": user["full_name"],
          "email": user["email"],
          "phone": user.get("phone", ""),
          "location": user["location"],
          "department": user["department"],
          "role": user["role"],
      },
      personal_assets=snipeit_assets["personal"],
      shared_assets=snipeit_assets["shared"],
      my_tickets=my_tickets,
      locations=IDL_LOCATIONS,
      departments=IDL_DEPARTMENTS,
      categories=IDL_CATEGORIES,
  )


@app.route("/onboarding", methods=["GET", "POST"])
@login_required
@hr_access_required
def onboarding():
  if request.method == "POST":
    full_name = request.form.get("full_name", "").strip()
    department = request.form.get("department", "").strip()
    job_role = request.form.get("job_role", "").strip()
    employment_date = request.form.get("employment_date", "").strip()
    personal_email = request.form.get("personal_email", "").strip()
    phone = request.form.get("phone", "").strip()
    location = request.form.get("location", "").strip()
    odoo_ref = request.form.get("odoo_reference_user", "").strip()
    hw_items = request.form.getlist("hardware_items")
    hw_qty = request.form.get("hardware_qty", "0").strip()
    hw_notes = request.form.get("hardware_notes", "").strip()
    create_email = 1 if request.form.get("create_email") else 0
    create_odoo = 1 if request.form.get("create_odoo") else 0

    if not (
        full_name and department and job_role and employment_date and personal_email
    ):
      flash("Please fill in all required onboarding fields.", "danger")
      return redirect(url_for("onboarding"))

    payload = {
        "job_role": job_role,
        "employment_date": employment_date,
        "personal_email": personal_email,
        "odoo_reference_user": odoo_ref,
        "create_email": create_email,
        "create_odoo": create_odoo,
        "hardware_items": hw_items,
        "hardware_qty": hw_qty,
        "hardware_notes": hw_notes,
    }
    summary = (
        f"Role: {job_role} | Start: {employment_date} | Personal:"
        f" {personal_email} | Odoo Ref: {odoo_ref or 'N/A'} |"
        f" Email={create_email}, Odoo={create_odoo} | Hardware:"
        f" {', '.join(hw_items) if hw_items else 'None'} (Qty: {hw_qty}) |"
        f" {hw_notes}"
    )
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO tickets (ticket_code, staff_name, staff_email, staff_phone, location, department,
           category, priority, description, status, created_at, updated_at, request_type, payload_json)
           VALUES ('', ?, ?, ?, ?, ?, 'User Onboarding & Offboarding', 'Normal', ?, 'Open', ?, ?, 'onboarding', ?)""",
        (
            full_name,
            personal_email,
            phone,
            location,
            department,
            summary,
            now_str,
            now_str,
            json.dumps(payload),
        ),
    )
    row_id = cur.lastrowid
    code = f"IDL-{1000 + row_id}"
    conn.execute(
        "UPDATE tickets SET ticket_code = ? WHERE id = ?", (code, row_id)
    )
    conn.commit()

    subject = _format_idl_subject(
        code, f"Onboarding Request — {full_name} ({department})"
    )
    alert_to = IT_ALERT_EMAIL or SMTP_USER
    if alert_to:
      send_email_async(alert_to, subject, summary)
    flash(f"Onboarding request {code} submitted to IT Support.", "success")
    return redirect(url_for("track"))

  return render_template(
      "onboarding.html", locations=IDL_LOCATIONS, departments=IDL_DEPARTMENTS
  )


@app.route("/offboarding", methods=["GET", "POST"])
@login_required
@hr_access_required
def offboarding():
  if request.method == "POST":
    full_name = request.form.get("full_name", "").strip()
    work_email = request.form.get("work_email", "").strip()
    department = request.form.get("department", "").strip()
    last_day = request.form.get("last_working_day", "").strip()
    location = request.form.get("location", "").strip()
    hr_req = request.form.get("hr_requester", "").strip()
    deact_email = 1 if request.form.get("deactivate_email") else 0
    deact_odoo = 1 if request.form.get("deactivate_odoo") else 0
    checked_in = 1 if request.form.get("assets_checked_in") else 0
    notes = request.form.get("notes", "").strip()

    if not (full_name and work_email and department and last_day):
      flash("Please fill in all required offboarding fields.", "danger")
      return redirect(url_for("offboarding"))
    if not (deact_email or deact_odoo or checked_in or notes):
      flash(
          "Select at least one deactivation or asset recovery action.", "danger"
      )
      return redirect(url_for("offboarding"))

    payload = {
        "work_email": work_email,
        "last_working_day": last_day,
        "hr_requester": hr_req,
        "deactivate_email": deact_email,
        "deactivate_odoo": deact_odoo,
        "assets_checked_in": checked_in,
        "notes": notes,
    }
    summary = (
        f"Leaver: {full_name} ({work_email}) | Last Day: {last_day} | HR:"
        f" {hr_req or 'N/A'} | EmailOff={deact_email}, OdooOff={deact_odoo},"
        f" AssetsReturned={checked_in} | {notes}"
    )
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn = get_db()
    cur = conn.execute(
        """INSERT INTO tickets (ticket_code, staff_name, staff_email, staff_phone, location, department,
           category, priority, description, status, created_at, updated_at, request_type, payload_json)
           VALUES ('', ?, ?, '', ?, ?, 'User Onboarding & Offboarding', 'High', ?, 'Open', ?, ?, 'offboarding', ?)""",
        (
            full_name,
            work_email,
            location,
            department,
            summary,
            now_str,
            now_str,
            json.dumps(payload),
        ),
    )
    row_id = cur.lastrowid
    code = f"IDL-{1000 + row_id}"
    conn.execute(
        "UPDATE tickets SET ticket_code = ? WHERE id = ?", (code, row_id)
    )
    conn.commit()

    subject = _format_idl_subject(
        code, f"Offboarding & Deactivation — {full_name} ({work_email})"
    )
    alert_to = IT_ALERT_EMAIL or SMTP_USER
    if alert_to:
      send_email_async(alert_to, subject, summary)
    flash(f"Offboarding request {code} submitted to IT Support.", "success")
    return redirect(url_for("track"))

  return render_template(
      "offboarding.html", locations=IDL_LOCATIONS, departments=IDL_DEPARTMENTS
  )


@app.route("/track", methods=["GET", "POST"])
@login_required
def track():
  user = current_user()
  if request.method == "POST":
    ticket_code = request.form["ticket_code"].strip().upper()
    session["track_lookup"] = {"code": ticket_code, "email": user["email"]}
    return redirect(url_for("track"))

  ticket = None
  messages = []
  searched = False
  lookup = session.pop("track_lookup", None)

  if lookup:
    searched = True
    db = get_db()
    if user["role"] in ("it_staff", "super_admin"):
      ticket = db.execute(
          "SELECT * FROM tickets WHERE ticket_code = ?", (lookup["code"],)
      ).fetchone()
    else:
      ticket = db.execute(
          "SELECT * FROM tickets WHERE ticket_code = ? AND staff_email = ?",
          (lookup["code"], user["email"]),
      ).fetchone()

    if ticket:
      messages = db.execute(
          "SELECT * FROM ticket_messages WHERE ticket_id = ? ORDER BY id ASC",
          (ticket["id"],),
      ).fetchall()

  return render_template(
      "track.html",
      ticket=ticket,
      messages=messages,
      searched=searched,
      staff_user={"name": user["full_name"], "email": user["email"]},
  )


@app.route("/track/reply", methods=["POST"])
@login_required
def track_reply():
  user = current_user()
  ticket_code = request.form["ticket_code"].strip().upper()
  followup_note = request.form["followup_note"].strip()

  db = get_db()
  ticket = db.execute(
      "SELECT * FROM tickets WHERE ticket_code = ? AND staff_email = ?",
      (ticket_code, user["email"]),
  ).fetchone()

  if ticket and followup_note and ticket["status"] != "Resolved":
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    db.execute(
        """
            INSERT INTO ticket_messages (ticket_id, sender_role, sender_name, sender_email, message, status_change, created_at)
            VALUES (?, 'Staff', ?, ?, ?, '', ?)
        """,
        (ticket["id"], user["full_name"], user["email"], followup_note, now),
    )
    db.execute(
        "UPDATE tickets SET updated_at = ? WHERE id = ?", (now, ticket["id"])
    )
    db.commit()

    admin_url = url_for("admin", _external=True)
    subject, root_msg_id = ticket_thread_headers(
        ticket["ticket_code"], ticket["category"], is_reply=True
    )
    recipient = ticket["handled_by_email"] or IT_ALERT_EMAIL
    phone_line = (
        f"Phone / WhatsApp: {ticket['staff_phone']}\n"
        if ticket["staff_phone"]
        else ""
    )
    followup_body = (
        f"Staff Follow-Up on Ticket {ticket['ticket_code']}:\n\n"
        f"From: {user['full_name']} ({user['email']})\n"
        f"{phone_line}"
        f"Branch & Dept: {ticket['location']} • {ticket['department']}\n"
        f"Current Status: {ticket['status']}\n\n"
        f"Message:\n{followup_note}\n\n"
        f"Open Ticket in Command Center: {admin_url}\n"
    )
    send_email_async(
        recipient,
        subject,
        followup_body,
        reply_to=user["email"],
        in_reply_to=root_msg_id,
    )

    flash(
        "Your follow-up note has been added and IT has been notified.",
        "success",
    )
    session["track_lookup"] = {"code": ticket_code, "email": user["email"]}
    return redirect(url_for("track"))

  flash("Could not submit follow-up note.", "danger")
  return redirect(url_for("track"))


def evaluate_ticket_sla(row, now_dt):
  """Evaluates ticket SLAs strictly inside Mon-Fri 07:30-16:00 working hours, deducting verified Approval/Parts hold time."""
  t = dict(row)
  rule = get_sla_rule(t["category"])
  t["sla_rule"] = rule

  created_dt = parse_dt(t["created_at"])
  ack_dt = parse_dt(t.get("acknowledged_at"))
  res_dt = parse_dt(t.get("resolved_at"))

  end_ref_dt = res_dt if (t["status"] == "Resolved" and res_dt) else now_dt
  gross_working_mins = (
      business_minutes_between(created_dt, end_ref_dt) if created_dt else 0.0
  )

  hold_mins = float(t.get("total_hold_mins") or 0.0)
  hold_start_dt = parse_dt(t.get("hold_started_at"))
  if t["status"] == "Pending Approval / Parts" and hold_start_dt:
    hold_mins += business_minutes_between(hold_start_dt, now_dt)

  net_working_mins = max(gross_working_mins - hold_mins, 0.0)
  t["gross_hours"] = round(gross_working_mins / 60.0, 2)
  t["hold_hours"] = round(hold_mins / 60.0, 2)
  t["hours_open"] = round(net_working_mins / 60.0, 2)

  if ack_dt and created_dt:
    ack_mins_taken = round(business_minutes_between(created_dt, ack_dt), 1)
    t["ack_mins_taken"] = ack_mins_taken
    t["ack_sla_met"] = ack_mins_taken <= rule["ack_mins"]
    t["ack_status"] = "Met" if t["ack_sla_met"] else "Breached"
  else:
    t["ack_mins_taken"] = None
    t["ack_sla_met"] = None
    t["ack_status"] = (
        "Overdue Ack"
        if (
            t["status"] != "Resolved"
            and gross_working_mins > rule["ack_mins"]
        )
        else "Pending Ack"
    )

  if t["status"] == "Resolved" and res_dt and created_dt:
    res_hours_taken = round(net_working_mins / 60.0, 2)
    t["res_hours_taken"] = res_hours_taken
    t["res_sla_met"] = res_hours_taken <= rule["res_hours"]
    t["res_status"] = "Met" if t["res_sla_met"] else "Breached"
    t["is_overdue"] = False
  else:
    t["res_hours_taken"] = None
    t["res_sla_met"] = None
    t["is_overdue"] = (
        t["status"] not in ("Resolved", "Pending Approval / Parts")
        and t["hours_open"] > rule["res_hours"]
    )
    if t["status"] == "Pending Approval / Parts":
      t["res_status"] = "Paused (Approval/Parts)"
    elif t["is_overdue"]:
      t["res_status"] = "Overdue"
    else:
      t["res_status"] = "Within SLA"

  updated_dt = parse_dt(t.get("updated_at"))
  if t["status"] == "Resolved" and res_dt and updated_dt:
    doc_delay_hrs = business_minutes_between(res_dt, updated_dt) / 60.0
    t["doc_sla_met"] = doc_delay_hrs <= BUSINESS_DAY_HOURS and bool(
        (t.get("resolution_notes") or "").strip()
    )
  else:
    t["doc_sla_met"] = None

  return t


# --- UNIFIED IT COMMAND CENTER ---


@app.route("/admin")
@it_staff_required
def admin():
  user = current_user()
  is_super_admin = user["role"] == "super_admin"

  status_filter = request.args.get("status", "Active")
  location_filter = request.args.get("location", "All")
  department_filter = request.args.get("department", "All")
  category_filter = request.args.get("category", "All")
  handler_filter = request.args.get("handler", "All")

  db = get_db()
  query = "SELECT * FROM tickets WHERE 1=1"
  params = []

  if status_filter == "Active":
    query += " AND status != 'Resolved'"
  elif status_filter == "Escalated":
    query += " AND escalated_to != '' AND status != 'Resolved'"
  elif status_filter == "Overdue":
    query += " AND status NOT IN ('Resolved', 'Pending Approval / Parts')"
  elif status_filter != "All":
    query += " AND status = ?"
    params.append(status_filter)

  if location_filter != "All":
    query += " AND location = ?"
    params.append(location_filter)

  if department_filter != "All":
    query += " AND department = ?"
    params.append(department_filter)

  if category_filter != "All":
    query += " AND category = ?"
    params.append(category_filter)

  if handler_filter != "All":
    query += " AND (handled_by_email = ? OR acknowledged_by_email = ?)"
    params.extend([handler_filter, handler_filter])

  query += " ORDER BY id DESC"
  raw_tickets = db.execute(query, params).fetchall()

  now_dt = datetime.now()
  tickets = []
  for row in raw_tickets:
    t = evaluate_ticket_sla(row, now_dt)
    if status_filter == "Overdue" and not t["is_overdue"]:
      continue
    t["messages"] = []
    t["holds"] = []
    tickets.append(t)

  if tickets:
    ticket_ids = [t["id"] for t in tickets]
    placeholders = ",".join("?" for _ in ticket_ids)

    msg_rows = db.execute(
        f"SELECT * FROM ticket_messages WHERE ticket_id IN ({placeholders})"
        " ORDER BY id ASC",
        ticket_ids,
    ).fetchall()
    msgs_by_ticket = {}
    for m in msg_rows:
      msgs_by_ticket.setdefault(m["ticket_id"], []).append(dict(m))

    hold_rows = db.execute(
        f"SELECT * FROM ticket_holds WHERE ticket_id IN ({placeholders})"
        " ORDER BY id ASC",
        ticket_ids,
    ).fetchall()
    holds_by_ticket = {}
    for h in hold_rows:
      holds_by_ticket.setdefault(h["ticket_id"], []).append(dict(h))

    for t in tickets:
      t["messages"] = msgs_by_ticket.get(t["id"], [])
      t["holds"] = holds_by_ticket.get(t["id"], [])

  all_raw = db.execute("SELECT * FROM tickets").fetchall()
  all_evaluated = [evaluate_ticket_sla(r, now_dt) for r in all_raw]

  total_count = len(all_evaluated)
  open_count = sum(1 for t in all_evaluated if t["status"] == "Open")
  in_progress_count = sum(
      1 for t in all_evaluated if t["status"] == "In Progress"
  )
  on_hold_count = sum(
      1 for t in all_evaluated if t["status"] == "Pending Approval / Parts"
  )
  resolved_count = sum(1 for t in all_evaluated if t["status"] == "Resolved")
  overdue_count = sum(1 for t in all_evaluated if t["is_overdue"])
  escalated_active_count = sum(
      1
      for t in all_evaluated
      if t["status"] != "Resolved" and t.get("escalated_to")
  )

  acked_tickets = [t for t in all_evaluated if t["ack_sla_met"] is not None]
  ack_compliance_pct = (
      round(
          sum(1 for t in acked_tickets if t["ack_sla_met"])
          / len(acked_tickets)
          * 100,
          1,
      )
      if acked_tickets
      else 100.0
  )

  routine_resolved = [
      t
      for t in all_evaluated
      if t["status"] == "Resolved"
      and t.get("is_routine", 1) == 1
      and t["res_sla_met"] is not None
  ]
  res_compliance_pct = (
      round(
          sum(1 for t in routine_resolved if t["res_sla_met"])
          / len(routine_resolved)
          * 100,
          1,
      )
      if routine_resolved
      else 100.0
  )

  resolved_all = [t for t in all_evaluated if t["status"] == "Resolved"]
  doc_compliance_pct = (
      round(
          sum(1 for t in resolved_all if t.get("doc_sla_met"))
          / len(resolved_all)
          * 100,
          1,
      )
      if resolved_all
      else 100.0
  )

  net_web_acked = [
      t
      for t in acked_tickets
      if t["category"]
      in ("Network & Connectivity", "Website & Digital Platforms (IDL / FarmFresh)")
  ]
  net_web_pct = (
      round(
          sum(1 for t in net_web_acked if t["ack_sla_met"])
          / len(net_web_acked)
          * 100,
          1,
      )
      if net_web_acked
      else 100.0
  )

  odoo_acked = [
      t for t in acked_tickets if t["category"] == "Odoo & Business Applications"
  ]
  odoo_pct = (
      round(
          sum(1 for t in odoo_acked if t["ack_sla_met"]) / len(odoo_acked) * 100,
          1,
      )
      if odoo_acked
      else 100.0
  )

  resolution_hours = [
      t["res_hours_taken"]
      for t in resolved_all
      if t["res_hours_taken"] is not None
  ]
  avg_resolution_str = (
      format_working_hours(sum(resolution_hours) / len(resolution_hours))
      if resolution_hours
      else "N/A"
  )

  cat_buckets = {}
  for t in all_evaluated:
    cat = t["category"] or "General IT Support"
    b = cat_buckets.setdefault(
        cat,
        {
            "category": cat,
            "total": 0,
            "open": 0,
            "in_progress": 0,
            "on_hold": 0,
            "resolved": 0,
            "res_hours": [],
        },
    )
    b["total"] += 1
    if t["status"] == "Resolved":
      b["resolved"] += 1
      if t["res_hours_taken"] is not None:
        b["res_hours"].append(t["res_hours_taken"])
    elif t["status"] == "Pending Approval / Parts":
      b["on_hold"] += 1
    elif t["status"] == "In Progress":
      b["in_progress"] += 1
    else:
      b["open"] += 1

  category_breakdown = []
  for cat, b in sorted(
      cat_buckets.items(), key=lambda item: (-item[1]["total"], item[0])
  ):
    avg_h = (sum(b["res_hours"]) / len(b["res_hours"])) if b["res_hours"] else None
    category_breakdown.append({
        "category": cat,
        "total": b["total"],
        "open": b["open"],
        "in_progress": b["in_progress"],
        "on_hold": b["on_hold"],
        "active": b["open"] + b["in_progress"] + b["on_hold"],
        "resolved": b["resolved"],
        "avg_resolution": format_working_hours(avg_h),
    })

  db_locations = [
      row["location"]
      for row in db.execute(
          "SELECT DISTINCT location FROM tickets ORDER BY location"
      ).fetchall()
  ]
  locations = list(dict.fromkeys(IDL_LOCATIONS + db_locations))

  db_departments = [
      row["department"]
      for row in db.execute(
          "SELECT DISTINCT department FROM tickets ORDER BY department"
      ).fetchall()
  ]
  departments = list(dict.fromkeys(IDL_DEPARTMENTS + db_departments))

  db_categories = [
      row["category"]
      for row in db.execute(
          "SELECT DISTINCT category FROM tickets ORDER BY category"
      ).fetchall()
  ]
  categories = list(dict.fromkeys(IDL_CATEGORIES + db_categories))

  location_stats = db.execute("""
        SELECT location,
               COUNT(*) AS total,
               SUM(CASE WHEN status != 'Resolved' THEN 1 ELSE 0 END) AS active
        FROM tickets
        GROUP BY location
        ORDER BY total DESC
    """).fetchall()

  category_stats = [
      {"category": item["category"], "total": item["total"]}
      for item in category_breakdown
  ]

  ops_checks = db.execute(
      "SELECT * FROM ops_checks ORDER BY id DESC LIMIT 20"
  ).fetchall()
  pm_records = db.execute(
      "SELECT * FROM pm_records ORDER BY id DESC LIMIT 12"
  ).fetchall()

  raw_vendors = db.execute(
      "SELECT * FROM vendor_issues ORDER BY CASE WHEN status = 'Open' THEN 0"
      " ELSE 1 END, id DESC"
  ).fetchall()
  vendor_issues = []
  vendor_followup_due_count = 0
  for v in raw_vendors:
    vd = dict(v)
    last_fu = parse_dt(vd["last_followup_at"])
    target_dt = parse_dt(vd["target_date"])
    vd["needs_followup"] = (
        vd["status"] == "Open"
        and last_fu is not None
        and business_minutes_between(last_fu, now_dt)
        >= 2 * BUSINESS_DAY_HOURS * 60
    )
    vd["is_missed_deadline"] = (
        vd["status"] == "Open"
        and target_dt is not None
        and now_dt.date() > target_dt.date()
    )
    if vd["needs_followup"] or vd["is_missed_deadline"]:
      vendor_followup_due_count += 1
    vendor_issues.append(vd)

  total_pm_sched = sum(r["scheduled_count"] for r in pm_records)
  total_pm_comp = sum(r["completed_count"] for r in pm_records)
  pm_completion_pct = (
      round((total_pm_comp / total_pm_sched) * 100, 1)
      if total_pm_sched > 0
      else 100.0
  )

  stats = {
      "total": total_count,
      "active": open_count + in_progress_count + on_hold_count,
      "open": open_count,
      "in_progress": in_progress_count,
      "on_hold": on_hold_count,
      "resolved": resolved_count,
      "overdue": overdue_count,
      "escalated": escalated_active_count,
      "avg_resolution": avg_resolution_str,
      "ack_compliance_pct": ack_compliance_pct,
      "ack_evaluated_count": len(acked_tickets),
      "res_compliance_pct": res_compliance_pct,
      "res_evaluated_count": len(routine_resolved),
      "doc_compliance_pct": doc_compliance_pct,
      "net_web_pct": net_web_pct,
      "odoo_pct": odoo_pct,
      "pm_completion_pct": pm_completion_pct,
      "vendor_followup_due_count": vendor_followup_due_count,
  }

  repeat_rows = db.execute("""
        SELECT asset_tag,
               COUNT(*) AS cnt,
               MAX(location) AS latest_location,
               GROUP_CONCAT(ticket_code, ', ') AS ticket_codes
        FROM tickets
        WHERE asset_tag != ''
        GROUP BY asset_tag
        HAVING cnt >= 2
        ORDER BY cnt DESC
    """).fetchall()

  repeat_assets = {row["asset_tag"]: row["cnt"] for row in repeat_rows}
  repeat_device_list = [
      {
          "serial": row["asset_tag"],
          "count": row["cnt"],
          "location": row["latest_location"],
          "ticket_codes": row["ticket_codes"],
      }
      for row in repeat_rows
  ]

  it_agents = db.execute(
      "SELECT id, full_name AS name, email, role FROM users WHERE role IN"
      " ('it_staff', 'super_admin') AND is_active = 1 ORDER BY full_name"
  ).fetchall()

  all_users = (
      db.execute(
          "SELECT id, full_name, email, phone, location, department, role,"
          " is_active, created_at FROM users ORDER BY CASE role WHEN"
          " 'super_admin' THEN 0 WHEN 'it_staff' THEN 1 ELSE 2 END, full_name"
      ).fetchall()
      if is_super_admin
      else []
  )

  return render_template(
      "admin.html",
      tickets=tickets,
      locations=locations,
      departments=departments,
      categories=categories,
      approval_dependencies=APPROVAL_DEPENDENCIES,
      it_agents=it_agents,
      all_users=all_users,
      status_filter=status_filter,
      location_filter=location_filter,
      department_filter=department_filter,
      category_filter=category_filter,
      handler_filter=handler_filter,
      stats=stats,
      location_stats=location_stats,
      category_stats=category_stats,
      category_breakdown=category_breakdown,
      repeat_assets=repeat_assets,
      repeat_device_list=repeat_device_list,
      ops_checks=ops_checks,
      pm_records=pm_records,
      vendor_issues=vendor_issues,
      is_super_admin=is_super_admin,
      current_admin_name=user["full_name"],
      current_admin_email=user["email"],
      snipeit_enabled=bool(SNIPEIT_URL and SNIPEIT_API_TOKEN),
      mail_enabled=MAIL_ENABLED,
  )


# --- SUPER ADMIN USER & ROLE MANAGEMENT ROUTES ---


@app.route("/admin/users/create", methods=["POST"])
@super_admin_required
def admin_create_user():
  full_name = request.form["full_name"].strip()
  email = request.form["email"].strip().lower()
  phone = request.form.get("phone", "").strip()
  password = request.form["password"]
  location = request.form["location"].strip()
  department = request.form["department"].strip()
  role = request.form.get("role", "staff").strip()

  if role not in ("staff", "it_staff", "super_admin"):
    role = "staff"

  db = get_db()
  if db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
    flash(f"A user with email {email} already exists.", "warning")
    return redirect(url_for("admin"))

  now = datetime.now().strftime("%Y-%m-%d %H:%M")
  db.execute(
      """
          INSERT INTO users (full_name, email, phone, password_hash, location, department, role, is_active, created_at)
          VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
      """,
      (
          full_name,
          email,
          phone,
          generate_password_hash(password),
          location,
          department,
          role,
          now,
      ),
  )
  db.commit()
  flash(f"User {full_name} ({email}) created with role '{role}'.", "success")
  return redirect(url_for("admin"))


@app.route("/admin/users/<int:user_id>/role", methods=["POST"])
@super_admin_required
def admin_update_user_role(user_id):
  actor = current_user()
  new_role = request.form.get("role", "staff").strip()
  if new_role not in ("staff", "it_staff", "super_admin"):
    flash("Invalid role selected.", "danger")
    return redirect(url_for("admin"))

  db = get_db()
  target = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
  if not target:
    flash("User not found.", "danger")
    return redirect(url_for("admin"))

  if target["role"] == "super_admin" and new_role != "super_admin":
    super_count = db.execute(
        "SELECT COUNT(*) FROM users WHERE role = 'super_admin' AND is_active = 1"
    ).fetchone()[0]
    if super_count <= 1:
      flash("Cannot demote the only active Super Admin account.", "danger")
      return redirect(url_for("admin"))

  db.execute("UPDATE users SET role = ? WHERE id = ?", (new_role, user_id))
  db.commit()
  flash(
      f"Updated {target['full_name']} ({target['email']}) role to '{new_role}'"
      f" (by {actor['full_name']}).",
      "success",
  )
  return redirect(url_for("admin"))


@app.route("/admin/users/<int:user_id>/reset-password", methods=["POST"])
@super_admin_required
def admin_reset_user_password(user_id):
  new_pass = request.form.get("new_password", "").strip()
  if len(new_pass) < 6:
    flash("Password must be at least 6 characters.", "danger")
    return redirect(url_for("admin"))

  db = get_db()
  target = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
  if target:
    db.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (generate_password_hash(new_pass), user_id),
    )
    db.commit()
    flash(
        f"Password reset for {target['full_name']} ({target['email']}).",
        "success",
    )
  return redirect(url_for("admin"))


@app.route("/admin/users/<int:user_id>/toggle-active", methods=["POST"])
@super_admin_required
def admin_toggle_user_active(user_id):
  actor = current_user()
  if actor["id"] == user_id:
    flash("You cannot deactivate your own active Super Admin session.", "danger")
    return redirect(url_for("admin"))

  db = get_db()
  target = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
  if target:
    new_state = 0 if target["is_active"] else 1
    db.execute(
        "UPDATE users SET is_active = ? WHERE id = ?", (new_state, user_id)
    )
    db.commit()
    flash(
        f"{'Activated' if new_state else 'Deactivated'} account for"
        f" {target['full_name']}.",
        "info",
    )
  return redirect(url_for("admin"))


# --- TICKET ACTIONS (ACKNOWLEDGE, UPDATE, PROOF-BACKED SLA HOLD, SNIPE-IT SYNC) ---


@app.route("/admin/acknowledge/<int:ticket_id>", methods=["POST"])
@it_staff_required
def acknowledge_ticket(ticket_id):
  u = current_user()
  now = datetime.now().strftime("%Y-%m-%d %H:%M")

  db = get_db()
  ticket = db.execute(
      "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
  ).fetchone()

  if ticket and not ticket["acknowledged_at"]:
    new_status = "In Progress" if ticket["status"] == "Open" else ticket["status"]
    db.execute(
        """
            UPDATE tickets
            SET acknowledged_at = ?, acknowledged_by_name = ?, acknowledged_by_email = ?,
                handled_by_name = ?, handled_by_email = ?, status = ?, updated_at = ?
            WHERE id = ?
        """,
        (
            now,
            u["full_name"],
            u["email"],
            u["full_name"],
            u["email"],
            new_status,
            now,
            ticket_id,
        ),
    )
    db.execute(
        """
            INSERT INTO ticket_messages (ticket_id, sender_role, sender_name, sender_email, message, status_change, created_at)
            VALUES (?, 'IT Support', ?, ?, 'Ticket acknowledged and initial diagnosis started.', ?, ?)
        """,
        (ticket_id, u["full_name"], u["email"], new_status, now),
    )
    db.commit()
    flash(
        f"Ticket {ticket['ticket_code']} acknowledged by {u['full_name']}"
        f" ({u['email']}) at {now}.",
        "success",
    )
  return redirect(url_for("admin"))


@app.route("/admin/sync-snipeit/<int:ticket_id>", methods=["POST"])
@it_staff_required
def sync_ticket_to_snipeit(ticket_id):
  db = get_db()
  t = db.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
  if not t or not t["asset_tag"]:
    flash(
        "Ticket has no Asset Tag or Serial Number to sync with Snipe-IT.",
        "warning",
    )
    return redirect(url_for("admin"))

  bench_details = (
      f"\nIntake Condition: {t['intake_condition'] or 'N/A'}"
      f"\nCharger Returned: {t['charger_returned'] or 'N/A'}"
      f"\nLoaner Issued: {t['loaner_asset_tag'] or 'None'}"
      f"\nBench Root Cause: {t['bench_root_cause'] or 'N/A'}"
  )
  ok, msg = log_snipeit_maintenance(
      t["asset_tag"],
      f"[{t['ticket_code']}] {t['category']}",
      f"Issue: {t['description']}\nResolution: {t['resolution_notes']}"
      f"{bench_details}\nHandled by: {t['handled_by_name']}",
      datetime.now().strftime("%Y-%m-%d"),
  )
  flash(msg, "success" if ok else "warning")
  return redirect(url_for("admin"))


@app.route("/admin/update/<int:ticket_id>", methods=["POST"])
@it_staff_required
def update_ticket(ticket_id):
  u = current_user()
  new_status = request.form["status"]
  asset_tag = request.form.get("asset_tag", "").strip().upper()
  resolution_notes = request.form.get("resolution_notes", "").strip()
  escalated_to = request.form.get("escalated_to", "").strip()
  escalation_target_date = request.form.get("escalation_target_date", "").strip()
  is_routine = 1 if request.form.get("is_routine", "1") == "1" else 0
  approval_dependency = request.form.get("approval_dependency", "").strip()
  approval_ref = request.form.get("approval_ref", "").strip()

  intake_condition = request.form.get("intake_condition", "").strip()
  charger_returned = request.form.get("charger_returned", "").strip()
  loaner_asset_tag = request.form.get("loaner_asset_tag", "").strip().upper()
  bench_root_cause = request.form.get("bench_root_cause", "").strip()

  now_dt = datetime.now()
  now = now_dt.strftime("%Y-%m-%d %H:%M")

  db = get_db()
  ticket = db.execute(
      "SELECT * FROM tickets WHERE id = ?", (ticket_id,)
  ).fetchone()

  if not ticket:
    return redirect(url_for("admin"))

  if (
      new_status == "Pending Approval / Parts"
      and ticket["status"] != "Pending Approval / Parts"
  ):
    if not approval_dependency or not approval_ref:
      flash(
          "To pause the SLA clock for Approval/Finance/Parts, you must select"
          " the Approving Authority and enter the Memo / Email / PO Reference"
          " as audit proof.",
          "danger",
      )
      return redirect(url_for("admin"))

  proof_filename, _ = save_uploaded_file(
      request.files.get("approval_proof"), prefix="proof_"
  )
  if proof_filename is None:
    flash(
        "Unsupported proof file format. Please upload PNG, JPG, WEBP, or PDF.",
        "danger",
    )
    return redirect(url_for("admin"))

  acknowledged_at = ticket["acknowledged_at"] or now
  ack_by_name = ticket["acknowledged_by_name"] or u["full_name"]
  ack_by_email = ticket["acknowledged_by_email"] or u["email"]

  hold_started_at = ticket["hold_started_at"] or ""
  total_hold_mins = float(ticket["total_hold_mins"] or 0.0)
  saved_dep = ticket["approval_dependency"] or ""
  saved_ref = ticket["approval_ref"] or ""
  saved_proof = ticket["approval_proof"] or ""

  if (
      new_status == "Pending Approval / Parts"
      and ticket["status"] != "Pending Approval / Parts"
  ):
    hold_started_at = now
    is_routine = 0
    saved_dep = approval_dependency
    saved_ref = approval_ref
    if proof_filename:
      saved_proof = proof_filename

    db.execute(
        """
            INSERT INTO ticket_holds (
                ticket_id, ticket_code, dependency_type, reference_note,
                proof_file, paused_at, paused_by_name, paused_by_email
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ticket_id,
            ticket["ticket_code"],
            approval_dependency,
            approval_ref,
            proof_filename,
            now,
            u["full_name"],
            u["email"],
        ),
    )

  elif (
      ticket["status"] == "Pending Approval / Parts"
      and new_status != "Pending Approval / Parts"
  ):
    hs_dt = parse_dt(hold_started_at)
    held_this_cycle = (
        business_minutes_between(hs_dt, now_dt) if hs_dt else 0.0
    )
    total_hold_mins += held_this_cycle
    hold_started_at = ""

    open_hold = db.execute(
        "SELECT id FROM ticket_holds WHERE ticket_id = ? AND resumed_at = ''"
        " ORDER BY id DESC LIMIT 1",
        (ticket_id,),
    ).fetchone()
    if open_hold:
      db.execute(
          """
              UPDATE ticket_holds
              SET resumed_at = ?, working_mins_held = ?, resumed_by_name = ?, resumed_by_email = ?
              WHERE id = ?
          """,
          (
              now,
              round(held_this_cycle, 1),
              u["full_name"],
              u["email"],
              open_hold["id"],
          ),
      )

  if new_status == "Resolved":
    resolved_at = (
        ticket["resolved_at"]
        if (ticket["status"] == "Resolved" and ticket["resolved_at"])
        else now
    )
    if asset_tag:
      update_snipeit_asset_status(asset_tag, SNIPEIT_READY_STATUS_ID)
  else:
    resolved_at = ""

  escalated_at = ticket["escalated_at"]
  if escalated_to and escalated_to != ticket["escalated_to"]:
    escalated_at = now

  saved_intake = intake_condition or ticket["intake_condition"] or ""
  saved_charger = charger_returned or ticket["charger_returned"] or ""
  saved_loaner = loaner_asset_tag or ticket["loaner_asset_tag"] or ""
  saved_root = bench_root_cause or ticket["bench_root_cause"] or ""

  latest_note = (
      resolution_notes if resolution_notes else ticket["resolution_notes"]
  )
  db.execute(
      """
          UPDATE tickets
          SET status = ?, asset_tag = ?, resolution_notes = ?, updated_at = ?,
              resolved_at = ?, acknowledged_at = ?, acknowledged_by_name = ?,
              acknowledged_by_email = ?, handled_by_name = ?, handled_by_email = ?,
              escalated_to = ?, escalated_at = ?, escalation_target_date = ?,
              is_routine = ?, hold_started_at = ?, total_hold_mins = ?,
              approval_dependency = ?, approval_ref = ?, approval_proof = ?,
              intake_condition = ?, charger_returned = ?, loaner_asset_tag = ?,
              bench_root_cause = ?
          WHERE id = ?
      """,
      (
          new_status,
          asset_tag,
          latest_note,
          now,
          resolved_at,
          acknowledged_at,
          ack_by_name,
          ack_by_email,
          u["full_name"],
          u["email"],
          escalated_to,
          escalated_at,
          escalation_target_date,
          is_routine,
          hold_started_at,
          total_hold_mins,
          saved_dep,
          saved_ref,
          saved_proof,
          saved_intake,
          saved_charger,
          saved_loaner,
          saved_root,
          ticket_id,
      ),
  )

  hold_suffix = (
      f" [SLA Paused — Awaiting {approval_dependency} | Ref: {approval_ref}]"
      if (
          new_status == "Pending Approval / Parts"
          and ticket["status"] != "Pending Approval / Parts"
      )
      else (
          " [Approval/Parts Received — SLA Clock Resumed]"
          if (
              ticket["status"] == "Pending Approval / Parts"
              and new_status != "Pending Approval / Parts"
          )
          else ""
      )
  )
  esc_suffix = (
      f" [Escalated to: {escalated_to}]"
      if escalated_to and escalated_to != ticket["escalated_to"]
      else ""
  )
  loaner_suffix = (
      f" [Loaner Issued: {loaner_asset_tag}]"
      if loaner_asset_tag
      and loaner_asset_tag != (ticket["loaner_asset_tag"] or "")
      else ""
  )
  thread_msg = (
      f"{resolution_notes}{hold_suffix}{esc_suffix}{loaner_suffix}"
      if resolution_notes
      else (
          f"Ticket status changed to {new_status}."
          f"{hold_suffix}{esc_suffix}{loaner_suffix}"
      )
  )
  db.execute(
      """
          INSERT INTO ticket_messages (ticket_id, sender_role, sender_name, sender_email, message, status_change, proof_file, created_at)
          VALUES (?, 'IT Support', ?, ?, ?, ?, ?, ?)
      """,
      (
          ticket_id,
          u["full_name"],
          u["email"],
          thread_msg,
          new_status,
          proof_filename,
          now,
      ),
  )

  if (
      escalated_to
      and escalated_to != ticket["escalated_to"]
      and escalated_to not in ("", "IT Manager (Ikechukwu)")
  ):
    default_target = escalation_target_date or (
        datetime.now() + timedelta(days=2)
    ).strftime("%Y-%m-%d")
    db.execute(
        """
            INSERT INTO vendor_issues (
                vendor_name, ticket_code, issue_summary, agreed_action,
                target_date, status, last_followup_at, escalated_to_manager,
                logged_by_name, logged_by_email, created_at
            ) VALUES (?, ?, ?, ?, ?, 'Open', ?, 1, ?, ?, ?)
        """,
        (
            escalated_to,
            ticket["ticket_code"],
            f"[{ticket['category']}] {ticket['description'][:140]}",
            resolution_notes or "Escalated for vendor intervention",
            default_target,
            now,
            u["full_name"],
            u["email"],
            now,
        ),
    )

  db.commit()

  track_url = url_for("track", _external=True)
  staff_subject, root_msg_id = ticket_thread_headers(
      ticket["ticket_code"], ticket["category"], is_reply=True
  )

  body = (
      f"Hi {ticket['staff_name']},\n\n"
      f"Your IDL IT Support ticket ({ticket['ticket_code']}) has been updated"
      f" by {u['full_name']} ({u['email']}).\n\n"
      f"Current Status: {new_status}\n"
      f"IT Support Update: {thread_msg}\n\n"
      f"View full ticket conversation on the portal: {track_url}\n\n"
      "Warm regards,\n"
      f"{u['full_name']} — IDL IT Support"
  )
  send_email_async(
      ticket["staff_email"],
      staff_subject,
      body,
      reply_to=IT_ALERT_EMAIL,
      in_reply_to=root_msg_id,
  )

  flash(
      f"Ticket {ticket['ticket_code']} updated ({new_status}) by"
      f" {u['full_name']}.",
      "success",
  )
  return redirect(url_for("admin"))


# --- PMC OPERATIONS & COMPLIANCE LOG ROUTES ---


@app.route("/admin/log-ops-check", methods=["POST"])
@it_staff_required
def log_ops_check():
  u = current_user()
  check_type = request.form["check_type"].strip()
  target_name = request.form["target_name"].strip()
  location = request.form["location"].strip()
  status = request.form["status"].strip()
  findings = request.form.get("findings", "").strip()
  action_taken = request.form.get("action_taken", "").strip()
  now = datetime.now().strftime("%Y-%m-%d %H:%M")

  db = get_db()
  db.execute(
      """
          INSERT INTO ops_checks (
              check_type, target_name, location, status, findings, action_taken,
              checked_by_name, checked_by_email, checked_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
          check_type,
          target_name,
          location,
          status,
          findings,
          action_taken,
          u["full_name"],
          u["email"],
          now,
      ),
  )
  db.commit()
  flash(f"Logged {check_type} check for {target_name} ({status}).", "success")
  return redirect(url_for("admin"))


@app.route("/admin/log-pm", methods=["POST"])
@it_staff_required
def log_pm():
  u = current_user()
  month_label = request.form["month_label"].strip()
  location = request.form["location"].strip()
  scheduled_count = int(request.form.get("scheduled_count") or 0)
  completed_count = int(request.form.get("completed_count") or 0)
  deferred_count = int(request.form.get("deferred_count") or 0)
  deferral_reason = request.form.get("deferral_reason", "").strip()
  revised_date = request.form.get("revised_date", "").strip()
  endpoint_av_verified = 1 if request.form.get("endpoint_av_verified") else 0
  docs_audited = 1 if request.form.get("docs_audited") else 0
  notes = request.form.get("notes", "").strip()
  now = datetime.now().strftime("%Y-%m-%d %H:%M")

  db = get_db()
  db.execute(
      """
          INSERT INTO pm_records (
              month_label, location, scheduled_count, completed_count,
              deferred_count, deferral_reason, revised_date,
              endpoint_av_verified, docs_audited, notes,
              recorded_by_name, recorded_by_email, recorded_at
          ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
      """,
      (
          month_label,
          location,
          scheduled_count,
          completed_count,
          deferred_count,
          deferral_reason,
          revised_date,
          endpoint_av_verified,
          docs_audited,
          notes,
          u["full_name"],
          u["email"],
          now,
      ),
  )
  db.commit()
  flash(
      f"Monthly PM & Documentation audit saved for {month_label} ({location}).",
      "success",
  )
  return redirect(url_for("admin"))


@app.route("/admin/vendor-issue", methods=["POST"])
@it_staff_required
def add_vendor_issue():
  u = current_user()
  vendor_name = request.form["vendor_name"].strip()
  ticket_code = request.form.get("ticket_code", "").strip().upper()
  issue_summary = request.form["issue_summary"].strip()
  agreed_action = request.form.get("agreed_action", "").strip()
  target_date = request.form["target_date"].strip()
  escalated_to_manager = 1 if request.form.get("escalated_to_manager") else 0
  now = datetime.now().strftime("%Y-%m-%d %H:%M")

  db = get_db()
  db.execute(
      """
          INSERT INTO vendor_issues (
              vendor_name, ticket_code, issue_summary, agreed_action,
              target_date, status, last_followup_at, escalated_to_manager,
              logged_by_name, logged_by_email, created_at
          ) VALUES (?, ?, ?, ?, ?, 'Open', ?, ?, ?, ?, ?)
      """,
      (
          vendor_name,
          ticket_code,
          issue_summary,
          agreed_action,
          target_date,
          now,
          escalated_to_manager,
          u["full_name"],
          u["email"],
          now,
      ),
  )
  db.commit()
  flash(f"Vendor issue logged for {vendor_name}.", "success")
  return redirect(url_for("admin"))


@app.route("/admin/vendor-issue/<int:issue_id>/action", methods=["POST"])
@it_staff_required
def update_vendor_issue(issue_id):
  u = current_user()
  action = request.form.get("action", "followup")
  note = request.form.get("note", "").strip()
  now = datetime.now().strftime("%Y-%m-%d %H:%M")

  db = get_db()
  issue = db.execute(
      "SELECT * FROM vendor_issues WHERE id = ?", (issue_id,)
  ).fetchone()
  if issue:
    if action == "resolve":
      db.execute(
          "UPDATE vendor_issues SET status = 'Resolved', last_followup_at = ?,"
          " notes = ? WHERE id = ?",
          (now, note or f"Closed by {u['full_name']}", issue_id),
      )
      flash(f"Vendor issue #{issue_id} closed.", "success")
    elif action == "escalate":
      db.execute(
          "UPDATE vendor_issues SET escalated_to_manager = 1,"
          " last_followup_at = ?, notes = ? WHERE id = ?",
          (now, note or f"Escalated by {u['full_name']}", issue_id),
      )
      flash("Missed vendor deadline escalated to IT Manager.", "warning")
    else:
      db.execute(
          "UPDATE vendor_issues SET last_followup_at = ?, notes = ? WHERE id = ?",
          (
              now,
              note or f"Follow-up logged by {u['full_name']} at {now}",
              issue_id,
          ),
      )
      flash(f"2-day follow-up logged for {issue['vendor_name']}.", "success")
    db.commit()
  return redirect(url_for("admin"))


@app.route("/admin/test-email", methods=["POST"])
@it_staff_required
def test_email():
  if not MAIL_ENABLED:
    flash(
        "Email notifications are currently disabled. Set MAIL_ENABLED=True in"
        " your .env file.",
        "warning",
    )
    return redirect(url_for("admin"))

  try:
    send_email_sync(
        IT_ALERT_EMAIL,
        "[IDL-TEST] IDL IT Helpdesk — Test Email Alert",
        "Success! Your Integrated Dairies Limited (IDL) IT Helpdesk email"
        " notifications are active.",
    )
    flash(f"Test email sent successfully to {IT_ALERT_EMAIL}!", "success")
  except Exception as e:
    flash(f"SMTP Error: {e}", "danger")

  return redirect(url_for("admin"))


@app.route("/admin/export")
@it_staff_required
def export_csv():
  status_filter = request.args.get("status", "All")
  location_filter = request.args.get("location", "All")
  department_filter = request.args.get("department", "All")
  category_filter = request.args.get("category", "All")
  handler_filter = request.args.get("handler", "All")

  db = get_db()
  query = "SELECT * FROM tickets WHERE 1=1"
  params = []

  if status_filter == "Active":
    query += " AND status != 'Resolved'"
  elif status_filter != "All":
    query += " AND status = ?"
    params.append(status_filter)

  if location_filter != "All":
    query += " AND location = ?"
    params.append(location_filter)

  if department_filter != "All":
    query += " AND department = ?"
    params.append(department_filter)

  if category_filter != "All":
    query += " AND category = ?"
    params.append(category_filter)

  if handler_filter != "All":
    query += " AND (handled_by_email = ? OR acknowledged_by_email = ?)"
    params.extend([handler_filter, handler_filter])

  query += " ORDER BY id DESC"
  rows = db.execute(query, params).fetchall()
  now_dt = datetime.now()

  output = io.StringIO()
  writer = csv.writer(output)
  writer.writerow([
      "Ticket ID",
      "Staff Name",
      "Staff Email",
      "Phone / WhatsApp",
      "Location",
      "Department",
      "Asset / Serial Number",
      "Device Summary",
      "Physical Handover?",
      "Intake Condition",
      "Charger Returned",
      "Loaner Asset Tag",
      "Bench Root Cause",
      "Category",
      "Priority",
      "Logged After Hours?",
      "Routine Issue?",
      "Status",
      "Created At",
      "Acknowledged At",
      "Acknowledged By",
      "Working Ack Time (Mins)",
      "Ack SLA Target (Mins)",
      "Ack SLA Status",
      "Resolved At",
      "Handled By Name",
      "Handled By Email",
      "Gross Working Time (Hrs)",
      "Verified Hold Time (Hrs)",
      "Net IT Resolution Time (Hrs)",
      "Res SLA Target (Hrs)",
      "Res SLA Status",
      "Approval / Parts Dependency",
      "Approval Proof Reference",
      "Escalated To",
      "Description",
      "Latest Resolution Notes",
  ])

  for r in rows:
    ev = evaluate_ticket_sla(r, now_dt)
    writer.writerow([
        ev["ticket_code"],
        ev["staff_name"],
        ev["staff_email"],
        ev.get("staff_phone", ""),
        ev["location"],
        ev["department"],
        ev["asset_tag"],
        ev.get("device_summary", ""),
        "Yes" if ev.get("is_device_return") else "No",
        ev.get("intake_condition", ""),
        ev.get("charger_returned", ""),
        ev.get("loaner_asset_tag", ""),
        ev.get("bench_root_cause", ""),
        ev["category"],
        ev["priority"],
        "Yes (Clock Paused)" if ev.get("logged_after_hours") else "No",
        "Yes" if ev.get("is_routine", 1) == 1 else "No (Approval/Parts Dep)",
        ev["status"],
        ev["created_at"],
        ev.get("acknowledged_at", ""),
        f"{ev.get('acknowledged_by_name', '')} ({ev.get('acknowledged_by_email', '')})".strip(" ()"),
        ev["ack_mins_taken"] if ev["ack_mins_taken"] is not None else "",
        ev["sla_rule"]["ack_mins"],
        ev["ack_status"],
        ev.get("resolved_at", ""),
        ev.get("handled_by_name", ""),
        ev.get("handled_by_email", ""),
        ev["gross_hours"],
        ev["hold_hours"],
        ev["res_hours_taken"] if ev["res_hours_taken"] is not None else "",
        ev["sla_rule"]["res_hours"],
        ev["res_status"],
        ev.get("approval_dependency", ""),
        ev.get("approval_ref", ""),
        ev.get("escalated_to", ""),
        ev["description"],
        ev["resolution_notes"],
    ])

  filename = f"idl_it_tickets_audit_{datetime.now().strftime('%Y-%m-%d')}.csv"
  return Response(
      output.getvalue(),
      mimetype="text/csv",
      headers={"Content-Disposition": f"attachment; filename={filename}"},
  )


@app.route("/admin/export-pmc")
@super_admin_required
def export_pmc_pack():
  """Super Admin Only: Exports individual or department-wide IT Performance & Proof-Backed Audit Pack."""
  handler_email = request.args.get("handler", "All").strip().lower()
  db = get_db()
  now_dt = datetime.now()

  target_user = None
  if handler_email != "all":
    target_user = db.execute(
        "SELECT full_name, email, role FROM users WHERE email = ?",
        (handler_email,),
    ).fetchone()

  subject_name = (
      target_user["full_name"] if target_user else "All IT Support Personnel"
  )
  subject_email = target_user["email"] if target_user else "Department-Wide"
  file_slug = (
      subject_name.replace(" ", "_") if target_user else "All_IT_Staff"
  )

  all_tickets = [
      evaluate_ticket_sla(r, now_dt)
      for r in db.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
  ]

  if target_user:
    scoped_tickets = [
        t
        for t in all_tickets
        if target_user["email"]
        in (t.get("handled_by_email"), t.get("acknowledged_by_email"))
    ]
    scoped_ids = [t["id"] for t in scoped_tickets]
    if scoped_ids:
      ph = ",".join("?" for _ in scoped_ids)
      hold_logs = db.execute(
          f"SELECT * FROM ticket_holds WHERE ticket_id IN ({ph}) ORDER BY id DESC",
          scoped_ids,
      ).fetchall()
    else:
      hold_logs = []
    ops_checks = db.execute(
        "SELECT * FROM ops_checks WHERE checked_by_email = ? ORDER BY id DESC",
        (target_user["email"],),
    ).fetchall()
    pm_records = db.execute(
        "SELECT * FROM pm_records WHERE recorded_by_email = ? ORDER BY id DESC",
        (target_user["email"],),
    ).fetchall()
    vendor_issues = db.execute(
        "SELECT * FROM vendor_issues WHERE logged_by_email = ? ORDER BY id DESC",
        (target_user["email"],),
    ).fetchall()
  else:
    scoped_tickets = all_tickets
    hold_logs = db.execute(
        "SELECT * FROM ticket_holds ORDER BY id DESC"
    ).fetchall()
    ops_checks = db.execute(
        "SELECT * FROM ops_checks ORDER BY id DESC"
    ).fetchall()
    pm_records = db.execute(
        "SELECT * FROM pm_records ORDER BY id DESC"
    ).fetchall()
    vendor_issues = db.execute(
        "SELECT * FROM vendor_issues ORDER BY id DESC"
    ).fetchall()

  acked = [t for t in scoped_tickets if t["ack_sla_met"] is not None]
  ack_pct = (
      round(sum(1 for t in acked if t["ack_sla_met"]) / len(acked) * 100, 1)
      if acked
      else 100.0
  )

  routine_res = [
      t
      for t in scoped_tickets
      if t["status"] == "Resolved"
      and t.get("is_routine", 1) == 1
      and t["res_sla_met"] is not None
  ]
  res_pct = (
      round(
          sum(1 for t in routine_res if t["res_sla_met"])
          / len(routine_res)
          * 100,
          1,
      )
      if routine_res
      else 100.0
  )

  output = io.StringIO()
  writer = csv.writer(output)
  writer.writerow(
      ["INTEGRATED DAIRIES LIMITED (IDL) — IT PERFORMANCE & AUDIT REPORT"]
  )
  writer.writerow([
      "Staff Member:",
      subject_name,
      "Email:",
      subject_email,
      "Working Hours:",
      "Mon-Fri 07:30 - 16:00",
  ])
  writer.writerow(["Generated At:", now_dt.strftime("%Y-%m-%d %H:%M")])
  writer.writerow([])
  writer.writerow([
      "SECTION 1: EXECUTIVE KPI SUMMARY (WORKING HOURS & NET OF VERIFIED APPROVAL HOLDS)"
  ])
  writer.writerow(["KPI Metric", "Benchmark Target", "Actual Performance", "Sample Size"])
  writer.writerow(["Helpdesk Acknowledgement SLA Compliance", ">= 90%", f"{ack_pct}%", f"{len(acked)} acknowledged tickets"])
  writer.writerow(["Routine Incident Resolution SLA Compliance", ">= 85%", f"{res_pct}%", f"{len(routine_res)} routine resolved tickets"])
  writer.writerow(["Total Tickets Attended", "100% Documented", len(scoped_tickets), "All branches"])
  writer.writerow(["Verified Approval / Finance / Parts Delay Logs", "100% Proof-Backed", len(hold_logs), "Hold audit entries"])
  writer.writerow(["Weekly Network & Website Checks Logged", "Weekly", len(ops_checks), "Dated check records"])
  writer.writerow(["Monthly Preventive Maintenance Audits", ">= 95% Monthly", len(pm_records), "Monthly branch logs"])
  writer.writerow(["Vendor & Cybrosis Escalation Records", "100% Tracked", len(vendor_issues), "Vendor log entries"])
  writer.writerow([])

  writer.writerow([
      "SECTION 2: ATTENDED TICKET AUDIT LOG (GROSS vs. VERIFIED HOLD vs. NET IT TIME)"
  ])
  writer.writerow([
      "Ticket ID",
      "Category",
      "Device",
      "Bench Root Cause",
      "Loaner Tag",
      "Location",
      "Status",
      "Created At",
      "Acknowledged By",
      "Ack Mins",
      "Ack SLA",
      "Handled By",
      "Gross Hrs",
      "Verified Hold Hrs",
      "Net IT Hrs",
      "Res SLA",
      "Approval Dependency",
      "Proof Ref",
  ])
  for t in scoped_tickets:
    writer.writerow([
        t["ticket_code"],
        t["category"],
        t.get("device_summary") or t.get("asset_tag") or "Non-Device",
        t.get("bench_root_cause", ""),
        t.get("loaner_asset_tag", ""),
        t["location"],
        t["status"],
        t["created_at"],
        f"{t.get('acknowledged_by_name', '')} ({t.get('acknowledged_by_email', '')})".strip(" ()"),
        t["ack_mins_taken"] if t["ack_mins_taken"] is not None else "",
        t["ack_status"],
        f"{t.get('handled_by_name', '')} ({t.get('handled_by_email', '')})".strip(" ()"),
        t["gross_hours"],
        t["hold_hours"],
        t["res_hours_taken"] if t["res_hours_taken"] is not None else "",
        t["res_status"],
        t.get("approval_dependency", ""),
        t.get("approval_ref", ""),
    ])
  writer.writerow([])

  writer.writerow([
      "SECTION 3: PROOF-BACKED APPROVAL / FINANCE / PARTS DELAY AUDIT LOG"
  ])
  writer.writerow([
      "Ticket ID",
      "Approving Authority / Dependency",
      "Memo / Email / PO Proof Reference",
      "Proof Attachment",
      "Paused At",
      "Resumed At",
      "Working Mins Held",
      "Paused By",
      "Resumed By",
  ])
  for h in hold_logs:
    writer.writerow([
        h["ticket_code"],
        h["dependency_type"],
        h["reference_note"],
        h["proof_file"] or "Reference Logged",
        h["paused_at"],
        h["resumed_at"] or "Still Awaiting Approval",
        h["working_mins_held"],
        f"{h['paused_by_name']} ({h['paused_by_email']})",
        f"{h['resumed_by_name']} ({h['resumed_by_email']})".strip(" ()"),
    ])
  writer.writerow([])

  writer.writerow(["SECTION 4: WEEKLY NETWORK & WEBSITE CHECK LOG"])
  writer.writerow(["Date/Time", "Check Type", "Target", "Location", "Status", "Checked By", "Findings"])
  for c in ops_checks:
    writer.writerow([
        c["checked_at"],
        c["check_type"],
        c["target_name"],
        c["location"],
        c["status"],
        f"{c['checked_by_name']} ({c['checked_by_email']})",
        c["findings"],
    ])
  writer.writerow([])

  writer.writerow(["SECTION 5: MONTHLY PREVENTIVE MAINTENANCE & DOCUMENTATION AUDIT"])
  writer.writerow(["Month", "Location", "Scheduled", "Completed", "Deferred", "Deferral Reason", "Endpoint AV", "Docs Audited", "Recorded By"])
  for p in pm_records:
    writer.writerow([
        p["month_label"],
        p["location"],
        p["scheduled_count"],
        p["completed_count"],
        p["deferred_count"],
        p["deferral_reason"],
        "Yes" if p["endpoint_av_verified"] else "No",
        "Yes" if p["docs_audited"] else "No",
        f"{p['recorded_by_name']} ({p['recorded_by_email']})",
    ])
  writer.writerow([])

  writer.writerow(["SECTION 6: VENDOR & CYBROSIS ESCALATION TRACKER"])
  writer.writerow(["Vendor", "Ticket Ref", "Issue Summary", "Target Date", "Status", "Last Follow-Up", "Logged By"])
  for v in vendor_issues:
    writer.writerow([
        v["vendor_name"],
        v["ticket_code"],
        v["issue_summary"],
        v["target_date"],
        v["status"],
        v["last_followup_at"],
        f"{v['logged_by_name']} ({v['logged_by_email']})",
    ])

  filename = f"IDL_IT_Audit_Report_{file_slug}_{now_dt.strftime('%Y-%m-%d')}.csv"
  return Response(
      output.getvalue(),
      mimetype="text/csv",
      headers={"Content-Disposition": f"attachment; filename={filename}"},
  )


init_db()

if __name__ == "__main__":
  app.run(debug=True)