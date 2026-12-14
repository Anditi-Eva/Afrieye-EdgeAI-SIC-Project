"""Local Afrieye role-based prototype server.

Run with ``python server.py --model-dir outputs``. Create the first administrator
from the local first-run setup page; administrators provision staff in the app.
CHWs create patient accounts in the application. Command-line account creation
is retained as an optional recovery path.

This prototype is not hardened for clinical or production use. Do not put real
patient data on an untrusted network or use this server without HTTPS.
"""
import argparse
import base64
import binascii
from contextlib import contextmanager
import hashlib
import hmac
import ipaddress
import json
import secrets
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
import tensorflow as tf

from train import ben_graham

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "afrieye.sqlite3"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
SESSION_TTL = 12 * 60 * 60
SESSIONS = {}
ROLES = {"chw", "doctor", "admin", "patient", "county_official"}


@contextmanager
def db():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL, salt TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('chw','doctor','admin','patient','county_official')),
          county TEXT, patient_id TEXT, must_change_password INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS access_requests (
          id TEXT PRIMARY KEY, full_name TEXT NOT NULL, username TEXT NOT NULL,
          work_contact TEXT NOT NULL, organization TEXT NOT NULL,
          requested_role TEXT NOT NULL CHECK(requested_role IN ('chw','doctor','county_official')),
          county TEXT, credential_reference TEXT, credential_issuer TEXT,
          verification_details TEXT NOT NULL,
          credential_verified INTEGER NOT NULL DEFAULT 0, reviewed_note TEXT,
          password_hash TEXT, salt TEXT, status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','approved','rejected')),
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          reviewed_at TEXT, reviewed_by INTEGER REFERENCES users(id)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_pending_access_username
          ON access_requests(username) WHERE status='pending';
        CREATE TABLE IF NOT EXISTS patients (
          id TEXT PRIMARY KEY, reference TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
          age INTEGER, county TEXT, area TEXT, diabetes TEXT, last_exam TEXT,
          created_by INTEGER NOT NULL REFERENCES users(id),
          user_id INTEGER UNIQUE REFERENCES users(id),
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS screenings (
          id TEXT PRIMARY KEY, patient_id TEXT NOT NULL REFERENCES patients(id),
          chw_id INTEGER NOT NULL REFERENCES users(id),
          doctor_id INTEGER REFERENCES users(id), image BLOB NOT NULL, image_type TEXT NOT NULL,
          prediction TEXT NOT NULL, probabilities TEXT NOT NULL, backbone TEXT NOT NULL,
          assessment TEXT, clinical_note TEXT, referral TEXT,
          reviewed_by INTEGER REFERENCES users(id), reviewed_at TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS ix_screenings_patient ON screenings(patient_id);
        CREATE INDEX IF NOT EXISTS ix_screenings_doctor ON screenings(doctor_id);
        CREATE INDEX IF NOT EXISTS ix_screenings_chw ON screenings(chw_id);
        """)
    migrate_users_table()
    migrate_access_requests()


def migrate_users_table():
    """Add county scope and extend the stored role constraint in older DBs."""
    conn = sqlite3.connect(DB_PATH, timeout=15)
    try:
        schema_row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
        schema = (schema_row[0] or "").lower() if schema_row else ""
        columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
        if "county_official" in schema and "county" in columns:
            return
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN IMMEDIATE")
        county_expr = "county" if "county" in columns else "NULL"
        conn.execute("""CREATE TABLE users_new (
          id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
          password_hash TEXT NOT NULL, salt TEXT NOT NULL,
          role TEXT NOT NULL CHECK(role IN ('chw','doctor','admin','patient','county_official')),
          county TEXT, patient_id TEXT, must_change_password INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute(
            """INSERT INTO users_new(id,username,password_hash,salt,role,county,patient_id,must_change_password,created_at)
               SELECT id,username,password_hash,salt,role,""" + county_expr + """,patient_id,must_change_password,created_at FROM users"""
        )
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE users_new RENAME TO users")
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def migrate_access_requests():
    """Add structured credential reference fields to existing request queues."""
    with db() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(access_requests)")}
        if "credential_reference" not in columns:
            conn.execute("ALTER TABLE access_requests ADD COLUMN credential_reference TEXT")
        if "credential_issuer" not in columns:
            conn.execute("ALTER TABLE access_requests ADD COLUMN credential_issuer TEXT")
        if "credential_verified" not in columns:
            conn.execute("ALTER TABLE access_requests ADD COLUMN credential_verified INTEGER NOT NULL DEFAULT 0")
        if "reviewed_note" not in columns:
            conn.execute("ALTER TABLE access_requests ADD COLUMN reviewed_note TEXT")


def password_digest(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 310_000).hex()


def create_user(username: str, password: str, role: str, county=None, must_change_password=False):
    username = username.strip().lower()
    county = str(county or "").strip()
    if not username or len(username) > 80 or role not in ROLES or role == "patient":
        raise ValueError("A valid staff username and role are required.")
    if role == "county_official" and (not county or len(county) > 100):
        raise ValueError("County officials must be scoped to a county.")
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters.")
    salt = secrets.token_bytes(16).hex()
    with db() as conn:
        conn.execute(
            "INSERT INTO users(username,password_hash,salt,role,county,must_change_password) VALUES(?,?,?,?,?,?)",
            (username, password_digest(password, salt), salt, role, county or None, int(must_change_password)),
        )


def create_initial_admin(username: str, password: str):
    username = username.strip().lower()
    if not username or len(username) > 80:
        raise ValueError("Enter a valid administrator username.")
    if len(password) < 10:
        raise ValueError("Password must be at least 10 characters.")
    salt = secrets.token_bytes(16).hex()
    with db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone():
            raise ValueError("An administrator account already exists.")
        conn.execute(
            "INSERT INTO users(username,password_hash,salt,role,county) VALUES(?,?,?, 'admin',NULL)",
            (username, password_digest(password, salt), salt),
        )


def administrator_exists():
    with db() as conn:
        return conn.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone() is not None


def load_artifacts(model_dir: Path):
    config_path, model_path = model_dir / "config.json", model_dir / "model.keras"
    if not config_path.is_file() or not model_path.is_file():
        raise FileNotFoundError(f"Expected {model_path} and {config_path}.")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    return tf.keras.models.load_model(model_path), config


def infer(image_bytes: bytes, model, config):
    image = tf.io.decode_image(image_bytes, channels=3, expand_animations=False)
    size = int(config["img_size"])
    image = tf.image.resize(image, (size, size))
    if config.get("ben_graham", False):
        image = tf.numpy_function(lambda x: ben_graham(x, size), [image], tf.float32)
        image.set_shape((size, size, 3))
    probs = model.predict(image[None, ...], verbose=0)[0]
    grade = int(np.argmax(probs))
    return config["class_names"][grade], [float(p) for p in probs]


def public_screening(row, role):
    data = dict(row)
    data.pop("image", None)
    if role == "patient":
        # Patients receive the clinician's conclusion, never the raw model output.
        data.pop("prediction", None)
        data.pop("probabilities", None)
        data.pop("backbone", None)
        data.pop("chw_id", None)
        data.pop("doctor_id", None)
        data.pop("patient_id", None)
        data.pop("reviewed_by", None)
        data.pop("doctor_username", None)
        if not data.get("assessment"):
            data.pop("clinical_note", None)
    elif role == "chw":
        data.pop("clinical_note", None)
        data.pop("probabilities", None)
    else:
        data.pop("probabilities", None)
    return data


def county_summary(county):
    """Return counts only; county officials never receive individual records."""
    with db() as conn:
        totals = conn.execute(
            """SELECT COUNT(DISTINCT p.id) AS patients, COUNT(s.id) AS screenings,
               SUM(CASE WHEN s.id IS NOT NULL AND s.assessment IS NULL THEN 1 ELSE 0 END) AS awaiting,
               SUM(CASE WHEN s.id IS NOT NULL AND s.assessment IS NOT NULL THEN 1 ELSE 0 END) AS reviewed
               FROM patients p LEFT JOIN screenings s ON s.patient_id=p.id
               WHERE lower(trim(coalesce(p.county,'')))=lower(trim(?))""",
            (county,),
        ).fetchone()
        referrals = conn.execute(
            """SELECT coalesce(s.referral,'Awaiting review') AS label, COUNT(*) AS count
               FROM screenings s JOIN patients p ON p.id=s.patient_id
               WHERE lower(trim(coalesce(p.county,'')))=lower(trim(?))
               GROUP BY coalesce(s.referral,'Awaiting review') ORDER BY label""",
            (county,),
        ).fetchall()
        monthly = conn.execute(
            """SELECT substr(s.created_at,1,7) AS month, COUNT(*) AS count
               FROM screenings s JOIN patients p ON p.id=s.patient_id
               WHERE lower(trim(coalesce(p.county,'')))=lower(trim(?))
               GROUP BY substr(s.created_at,1,7) ORDER BY month DESC LIMIT 12""",
            (county,),
        ).fetchall()

    def suppress_small(value):
        value = int(value or 0)
        return value if value >= 5 else None

    return {
        "county": county,
        "patients": suppress_small(totals["patients"]),
        "screenings": suppress_small(totals["screenings"]),
        "awaiting_review": suppress_small(totals["awaiting"]),
        "reviewed": suppress_small(totals["reviewed"]),
        "follow_up": [{"label": r["label"], "count": suppress_small(r["count"])} for r in referrals],
        "monthly": [{"month": r["month"], "count": suppress_small(r["count"])} for r in monthly],
        "suppression_note": "Counts below 5 are hidden to reduce the chance of identifying individuals.",
    }


class Handler(BaseHTTPRequestHandler):
    model = None
    config = None

    def send_json(self, status, payload):
        body = b"" if status == 204 else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, status, content_type, body):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self, limit=MAX_IMAGE_BYTES * 2):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > limit:
            raise ValueError("Request body is empty or too large.")
        return json.loads(self.rfile.read(length))

    def current_user(self):
        auth = self.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        entry = SESSIONS.get(token)
        if not entry or entry[1] < time.time():
            SESSIONS.pop(token, None)
            return None
        with db() as conn:
            return conn.execute("SELECT * FROM users WHERE id=?", (entry[0],)).fetchone()

    def require(self, *roles):
        user = self.current_user()
        if not user:
            self.send_json(401, {"error": "Sign in to continue."})
            return None
        route = self.path.split("?", 1)[0]
        if user["must_change_password"] and route not in ("/api/password", "/api/me"):
            self.send_json(403, {"error": "Change your temporary password before continuing.", "must_change_password": True})
            return None
        if roles and user["role"] not in roles:
            self.send_json(403, {"error": "Your account does not have permission for this action."})
            return None
        return user

    def do_OPTIONS(self):
        self.send_json(204, {})

    def do_GET(self):
        route = self.path.split("?", 1)[0]
        if route in ("/", "/index.html"):
            return self.send_bytes(200, "text/html; charset=utf-8", (ROOT / "index.html").read_bytes())
        if route == "/portal.js":
            return self.send_bytes(200, "text/javascript; charset=utf-8", (ROOT / "portal.js").read_bytes())
        if route == "/health":
            return self.send_json(200, {"status": "ready", "backbone": self.config.get("backbone", "unknown")})
        if route == "/setup/status":
            return self.send_json(200, {"setup_required": not administrator_exists()})
        if route.startswith("/auth/request-status/"):
            request_id = unquote(route[len("/auth/request-status/"):].strip("/"))
            with db() as conn:
                request = conn.execute("SELECT username,status FROM access_requests WHERE id=?", (request_id,)).fetchone()
            if not request:
                return self.send_json(404, {"error": "Access request not found."})
            return self.send_json(200, {"username": request["username"], "status": request["status"]})
        if route == "/api/me":
            user = self.require()
            if user:
                return self.send_json(200, {"username": user["username"], "role": user["role"], "county": user["county"], "must_change_password": bool(user["must_change_password"])})
            return
        if route == "/api/doctors":
            user = self.require("chw", "admin")
            if user:
                with db() as conn:
                    rows = conn.execute("SELECT id,username FROM users WHERE role='doctor' ORDER BY username").fetchall()
                return self.send_json(200, [dict(r) for r in rows])
            return
        if route == "/api/users":
            user = self.require("admin")
            if user:
                with db() as conn:
                    rows = conn.execute("SELECT username,role,county,created_at FROM users WHERE role!='patient' ORDER BY role,username").fetchall()
                return self.send_json(200, [dict(row) for row in rows])
            return
        if route == "/api/access-requests":
            user = self.require("admin")
            if user:
                with db() as conn:
                    rows = conn.execute("""SELECT id,full_name,username,work_contact,organization,
                        requested_role,county,credential_reference,credential_issuer,
                        verification_details,created_at FROM access_requests
                        WHERE status='pending' ORDER BY created_at""").fetchall()
                return self.send_json(200, [dict(row) for row in rows])
            return
        if route == "/api/dashboard":
            user = self.require("chw", "doctor", "patient", "admin", "county_official")
            if not user:
                return
            if user["role"] == "county_official":
                if not user["county"]:
                    return self.send_json(403, {"error": "This account has no county scope. Contact the system operator."})
                return self.send_json(200, {"summary": county_summary(user["county"])})
            if user["role"] == "admin":
                return self.send_json(200, {"summary": {}})
            with db() as conn:
                if user["role"] == "chw":
                    patients = conn.execute("SELECT * FROM patients WHERE created_by=? ORDER BY created_at DESC", (user["id"],)).fetchall()
                    rows = conn.execute("SELECT s.*,p.reference,p.name,p.age,p.county,p.area,d.username AS doctor_username FROM screenings s JOIN patients p ON p.id=s.patient_id LEFT JOIN users d ON d.id=s.doctor_id WHERE s.chw_id=? ORDER BY s.created_at DESC", (user["id"],)).fetchall()
                elif user["role"] == "doctor":
                    patients = []
                    rows = conn.execute("SELECT s.*,p.reference,p.name,p.age,p.county,p.area,d.username AS doctor_username FROM screenings s JOIN patients p ON p.id=s.patient_id LEFT JOIN users d ON d.id=s.doctor_id WHERE s.doctor_id=? ORDER BY s.created_at DESC", (user["id"],)).fetchall()
                elif user["role"] == "patient":
                    patients = conn.execute("SELECT * FROM patients WHERE user_id=?", (user["id"],)).fetchall()
                    rows = conn.execute("SELECT s.*,p.reference,p.name,p.age,p.county,p.area,d.username AS doctor_username FROM screenings s JOIN patients p ON p.id=s.patient_id LEFT JOIN users d ON d.id=s.doctor_id WHERE p.user_id=? ORDER BY s.created_at DESC", (user["id"],)).fetchall()
                else:
                    patients = conn.execute("SELECT * FROM patients ORDER BY created_at DESC").fetchall()
                    rows = conn.execute("SELECT s.*,p.reference,p.name,p.age,p.county,p.area,d.username AS doctor_username FROM screenings s JOIN patients p ON p.id=s.patient_id LEFT JOIN users d ON d.id=s.doctor_id ORDER BY s.created_at DESC").fetchall()
            patient_data = []
            if user["role"] in ("chw", "admin"):
                patient_data = [{k: p[k] for k in ("id", "reference", "name", "age", "county", "area", "diabetes", "last_exam", "created_at")} for p in patients]
            elif user["role"] == "patient":
                patient_data = [{k: p[k] for k in ("reference", "name", "age", "county", "area", "diabetes", "last_exam", "created_at")} for p in patients]
            return self.send_json(200, {
                "patients": patient_data,
                "screenings": [public_screening(r, user["role"]) for r in rows],
            })
        if route.startswith("/api/screenings/") and route.endswith("/image"):
            user = self.require("doctor")
            if not user:
                return
            sid = unquote(route[len("/api/screenings/"):-len("/image")].strip("/"))
            with db() as conn:
                row = conn.execute("SELECT image,image_type FROM screenings WHERE id=? AND doctor_id=?", (sid, user["id"])).fetchone()
            if not row:
                return self.send_json(404, {"error": "Assigned screening not found."})
            return self.send_bytes(200, row["image_type"], row["image"])
        return self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        route = self.path.split("?", 1)[0]
        try:
            if route == "/auth/request-access":
                payload = self.read_json(32_768)
                full_name = str(payload.get("full_name", "")).strip()
                username = str(payload.get("username", "")).strip().lower()
                contact = str(payload.get("work_contact", "")).strip()
                organization = str(payload.get("organization", "")).strip()
                role = str(payload.get("role", "")).strip()
                county = str(payload.get("county", "")).strip()
                credential_reference = str(payload.get("credential_reference", "")).strip()
                credential_issuer = str(payload.get("credential_issuer", "")).strip()
                details = str(payload.get("verification_details", "")).strip()
                password = str(payload.get("password", ""))
                if not full_name or not username or not contact or not organization or not credential_reference or not credential_issuer or not details:
                    return self.send_json(400, {"error": "Complete all required identity, work, credential, and verification fields."})
                if len(username) > 80 or role not in {"chw", "doctor", "county_official"}:
                    return self.send_json(400, {"error": "Choose a valid role and username."})
                if role == "county_official" and not county:
                    return self.send_json(400, {"error": "Select the county for this county official request."})
                if len(password) < 10:
                    return self.send_json(400, {"error": "Password must be at least 10 characters."})
                salt = secrets.token_bytes(16).hex()
                request_id = secrets.token_urlsafe(16)
                with db() as conn:
                    if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                        return self.send_json(409, {"error": "That username is already in use."})
                    conn.execute("""INSERT INTO access_requests(
                        id,full_name,username,work_contact,organization,requested_role,
                        county,credential_reference,credential_issuer,verification_details,password_hash,salt)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (request_id, full_name, username, contact, organization,
                         role, county or None, credential_reference, credential_issuer, details,
                         password_digest(password, salt), salt),
                    )
                return self.send_json(201, {"request_id": request_id, "status": "pending", "message": "Your access request was sent to the administrator for review."})
            if route == "/setup/initial-admin":
                try:
                    local_request = ipaddress.ip_address(self.client_address[0]).is_loopback
                except ValueError:
                    local_request = False
                origin = urlsplit(self.headers.get("Origin", ""))
                try:
                    local_origin = (
                        origin.scheme == "http"
                        and origin.hostname in {"localhost", "127.0.0.1", "::1"}
                        and origin.port == self.server.server_port
                    )
                except ValueError:
                    local_origin = False
                if not local_request or not local_origin:
                    return self.send_json(403, {"error": "Initial administrator setup is available only from the computer running Afrieye."})
                payload = self.read_json(16_384)
                try:
                    create_initial_admin(str(payload.get("username", "")), str(payload.get("password", "")))
                except ValueError as exc:
                    return self.send_json(409, {"error": str(exc)})
                return self.send_json(201, {"ok": True})
            if route == "/auth/login":
                payload = self.read_json(16_384)
                username = str(payload.get("username", "")).strip().lower()
                password = str(payload.get("password", ""))
                with db() as conn:
                    user = conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
                if not user or not hmac.compare_digest(password_digest(password, user["salt"]), user["password_hash"]):
                    return self.send_json(401, {"error": "Username or password is incorrect."})
                token = secrets.token_urlsafe(32)
                SESSIONS[token] = (user["id"], time.time() + SESSION_TTL)
                return self.send_json(200, {"token": token, "username": user["username"], "role": user["role"], "must_change_password": bool(user["must_change_password"])})
            if route == "/auth/logout":
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                SESSIONS.pop(token, None)
                return self.send_json(200, {"ok": True})
            if route == "/api/password":
                user = self.current_user()
                if not user:
                    return self.send_json(401, {"error": "Sign in to continue."})
                payload = self.read_json(16_384)
                current, new = str(payload.get("current", "")), str(payload.get("new", ""))
                if not hmac.compare_digest(password_digest(current, user["salt"]), user["password_hash"]):
                    return self.send_json(401, {"error": "Current password is incorrect."})
                if len(new) < 10:
                    return self.send_json(400, {"error": "New password must be at least 10 characters."})
                salt = secrets.token_bytes(16).hex()
                with db() as conn:
                    conn.execute("UPDATE users SET salt=?,password_hash=?,must_change_password=0 WHERE id=?", (salt, password_digest(new, salt), user["id"]))
                return self.send_json(200, {"ok": True})
            if route.startswith("/api/access-requests/") and route.endswith("/approve"):
                user = self.require("admin")
                if not user:
                    return
                request_id = unquote(route[len("/api/access-requests/"):-len("/approve")].strip("/"))
                payload = self.read_json(16_384)
                verification_note = str(payload.get("verification_note", "")).strip()
                if len(verification_note) < 6:
                    return self.send_json(400, {"error": "Record how you verified the applicant's credential before approval."})
                with db() as conn:
                    request = conn.execute("SELECT * FROM access_requests WHERE id=? AND status='pending'", (request_id,)).fetchone()
                    if not request:
                        return self.send_json(404, {"error": "Pending access request not found."})
                    if not request["credential_reference"] or not request["credential_issuer"]:
                        return self.send_json(400, {"error": "This request has no credential reference. Ask the applicant to submit a new request."})
                    if conn.execute("SELECT 1 FROM users WHERE username=?", (request["username"],)).fetchone():
                        return self.send_json(409, {"error": "That username is already in use by an active account."})
                    conn.execute("""INSERT INTO users(username,password_hash,salt,role,county)
                        VALUES(?,?,?,?,?)""", (request["username"], request["password_hash"], request["salt"], request["requested_role"], request["county"]))
                    conn.execute("""UPDATE access_requests SET status='approved',password_hash=NULL,salt=NULL,
                        credential_verified=1,reviewed_note=?,reviewed_at=CURRENT_TIMESTAMP,reviewed_by=? WHERE id=?""", (verification_note, user["id"], request_id))
                return self.send_json(200, {"ok": True, "username": request["username"]})
            if route.startswith("/api/access-requests/") and route.endswith("/reject"):
                user = self.require("admin")
                if not user:
                    return
                request_id = unquote(route[len("/api/access-requests/"):-len("/reject")].strip("/"))
                with db() as conn:
                    cur = conn.execute("""UPDATE access_requests SET status='rejected',password_hash=NULL,salt=NULL,
                        reviewed_at=CURRENT_TIMESTAMP,reviewed_by=? WHERE id=? AND status='pending'""", (user["id"], request_id))
                if not cur.rowcount:
                    return self.send_json(404, {"error": "Pending access request not found."})
                return self.send_json(200, {"ok": True})
            if route == "/api/users":
                user = self.require("admin")
                if not user:
                    return
                payload = self.read_json(16_384)
                username = str(payload.get("username", "")).strip()
                role = str(payload.get("role", ""))
                county = str(payload.get("county", "")).strip()
                if role not in {"chw", "doctor", "county_official", "admin"}:
                    return self.send_json(400, {"error": "Choose a valid staff role."})
                if role == "county_official" and not county:
                    return self.send_json(400, {"error": "Choose a county for this account."})
                temporary_password = secrets.token_urlsafe(10)
                try:
                    create_user(username, temporary_password, role, county, must_change_password=True)
                except ValueError as exc:
                    return self.send_json(400, {"error": str(exc)})
                return self.send_json(201, {"username": username.lower(), "role": role, "county": county or None, "temporary_password": temporary_password})
            if route.startswith("/api/users/") and route.endswith("/reset-password"):
                user = self.require("admin")
                if not user:
                    return
                username = unquote(route[len("/api/users/"):-len("/reset-password")].strip("/")).lower()
                if username == user["username"]:
                    return self.send_json(400, {"error": "Use your own password change form to update this account."})
                with db() as conn:
                    target = conn.execute("SELECT id,role FROM users WHERE username=?", (username,)).fetchone()
                    if not target or target["role"] == "patient":
                        return self.send_json(404, {"error": "Staff account not found."})
                    temporary_password = secrets.token_urlsafe(10)
                    salt = secrets.token_bytes(16).hex()
                    conn.execute("UPDATE users SET salt=?,password_hash=?,must_change_password=1 WHERE id=?", (salt, password_digest(temporary_password, salt), target["id"]))
                    for token, session in list(SESSIONS.items()):
                        if session[0] == target["id"]:
                            SESSIONS.pop(token, None)
                return self.send_json(200, {"username": username, "temporary_password": temporary_password})
            if route == "/api/patients":
                user = self.require("chw")
                if not user:
                    return
                payload = self.read_json(16_384)
                name = str(payload.get("name", "")).strip()
                reference = str(payload.get("reference", "")).strip()
                if not name or not reference:
                    return self.send_json(400, {"error": "Patient name and reference ID are required."})
                patient_id = secrets.token_urlsafe(16)
                username = "patient-" + "".join(c for c in reference.lower() if c.isalnum())[:48]
                temp_password = secrets.token_urlsafe(10)
                salt = secrets.token_bytes(16).hex()
                with db() as conn:
                    if conn.execute("SELECT 1 FROM patients WHERE reference=?", (reference,)).fetchone():
                        return self.send_json(409, {"error": "That patient reference already exists."})
                    suffix = 1
                    base_username = username
                    while conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                        username = f"{base_username}-{suffix}"
                        suffix += 1
                    cur = conn.execute("INSERT INTO users(username,password_hash,salt,role,must_change_password) VALUES(?,?,?,?,1)", (username, password_digest(temp_password, salt), salt, "patient"))
                    user_id = cur.lastrowid
                    conn.execute("INSERT INTO patients(id,reference,name,age,county,area,diabetes,last_exam,created_by,user_id) VALUES(?,?,?,?,?,?,?,?,?,?)", (patient_id, reference, name, payload.get("age") or None, payload.get("county"), payload.get("area"), payload.get("diabetes"), payload.get("last_exam"), user["id"], user_id))
                    conn.execute("UPDATE users SET patient_id=? WHERE id=?", (patient_id, user_id))
                return self.send_json(201, {"patient_id": patient_id, "username": username, "temporary_password": temp_password})
            if route == "/api/screenings":
                user = self.require("chw")
                if not user:
                    return
                payload = self.read_json(MAX_IMAGE_BYTES * 2)
                patient_id = str(payload.get("patient_id", ""))
                encoded = str(payload.get("image", ""))
                image_type = str(payload.get("image_type", "image/jpeg"))
                if image_type not in {"image/jpeg", "image/png", "image/webp"}:
                    return self.send_json(400, {"error": "Image must be JPG, PNG, or WebP."})
                if encoded.startswith("data:") and "," in encoded:
                    encoded = encoded.split(",", 1)[1]
                image = base64.b64decode(encoded, validate=True)
                if not image or len(image) > MAX_IMAGE_BYTES:
                    return self.send_json(413, {"error": "Image is empty or exceeds the 10 MB limit."})
                with db() as conn:
                    patient = conn.execute("SELECT id FROM patients WHERE id=? AND created_by=?", (patient_id, user["id"])).fetchone()
                    if not patient:
                        return self.send_json(404, {"error": "Patient not found in your caseload."})
                    doctor_name = str(payload.get("doctor", "")).strip().lower()
                    if not doctor_name:
                        return self.send_json(400, {"error": "Assign this screening to an eye specialist."})
                    doctor = conn.execute("SELECT id FROM users WHERE username=? AND role='doctor'", (doctor_name,)).fetchone() if doctor_name else None
                    if doctor_name and not doctor:
                        return self.send_json(400, {"error": "Selected doctor account was not found."})
                    prediction, probabilities = infer(image, self.model, self.config)
                    sid = secrets.token_urlsafe(16)
                    conn.execute("INSERT INTO screenings(id,patient_id,chw_id,doctor_id,image,image_type,prediction,probabilities,backbone) VALUES(?,?,?,?,?,?,?,?,?)", (sid, patient_id, user["id"], doctor["id"] if doctor else None, image, image_type, prediction, json.dumps(probabilities), self.config.get("backbone", "unknown")))
                return self.send_json(201, {"id": sid, "prediction": prediction, "status": "Awaiting clinician review"})
            if route.startswith("/api/screenings/") and route.endswith("/review"):
                user = self.require("doctor")
                if not user:
                    return
                sid = unquote(route[len("/api/screenings/"):-len("/review")].strip("/"))
                payload = self.read_json(32_768)
                assessment = str(payload.get("assessment", "")).strip()
                note = str(payload.get("note", "")).strip()
                referral = str(payload.get("referral", "")).strip()
                if not assessment:
                    return self.send_json(400, {"error": "Enter a clinical assessment before saving."})
                if referral not in {"No referral recorded", "Routine eye-care follow-up", "Urgent eye-care referral", "Repeat image required"}:
                    return self.send_json(400, {"error": "Select a valid follow-up action."})
                with db() as conn:
                    cur = conn.execute("UPDATE screenings SET assessment=?,clinical_note=?,referral=?,reviewed_by=?,reviewed_at=CURRENT_TIMESTAMP WHERE id=? AND doctor_id=?", (assessment, note, referral, user["id"], sid, user["id"]))
                if not cur.rowcount:
                    return self.send_json(404, {"error": "Assigned screening not found."})
                return self.send_json(200, {"ok": True})
            return self.send_json(404, {"error": "Not found"})
        except (ValueError, binascii.Error, json.JSONDecodeError) as exc:
            return self.send_json(400, {"error": str(exc)})
        except sqlite3.IntegrityError as exc:
            return self.send_json(409, {"error": "The account or patient reference is already in use."})
        except Exception:
            return self.send_json(500, {"error": "Request could not be completed."})

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} - {fmt % args}")


def main():
    parser = argparse.ArgumentParser(description="Run Afrieye role-based prototype server")
    parser.add_argument("--model-dir", default="outputs", help="Folder containing model.keras and config.json")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--create-user", action="store_true", help="Create a staff account")
    parser.add_argument("--username")
    parser.add_argument("--role", choices=("chw", "doctor", "admin", "county_official"))
    parser.add_argument("--county", help="Required county scope for county_official accounts")
    args = parser.parse_args()
    init_db()
    if args.create_user:
        import getpass
        if not args.username or not args.role:
            parser.error("--create-user requires --username and --role")
        if args.role == "county_official" and not args.county:
            parser.error("--role county_official requires --county")
        password = getpass.getpass("New password (minimum 10 characters): ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            parser.error("Passwords did not match")
        try:
            create_user(args.username, password, args.role, args.county)
        except ValueError as exc:
            parser.error(str(exc))
        scope = f" for {args.county}" if args.role == "county_official" else ""
        print(f"Created {args.role} account: {args.username}{scope}")
        return
    Handler.model, Handler.config = load_artifacts(Path(args.model_dir))
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Afrieye role-based app ready at http://{args.host}:{args.port}/")
    print(f"Loaded {Handler.config.get('backbone', 'model')} from {Path(args.model_dir).resolve()}")
    if not any_user_exists():
        print("No staff accounts exist. Stop server and create one with --create-user --username <name> --role chw|doctor|county_official|admin")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Afrieye server")
    finally:
        server.server_close()


def any_user_exists():
    with db() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


if __name__ == "__main__":
    main()
