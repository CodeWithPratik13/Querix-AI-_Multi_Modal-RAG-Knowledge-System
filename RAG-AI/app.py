from flask import Flask, request, jsonify, render_template, session
import json
import os
import re
import secrets
import sqlite3
import smtplib
import subprocess
import sys
import time
import uuid
import hashlib
from email.message import EmailMessage
from functools import wraps
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

try:
    from google.auth.exceptions import TransportError
    from google.auth.transport.requests import Request as GoogleRequest
    from google.oauth2 import id_token as google_id_token
    GOOGLE_AUTH_LIB_READY = True
except ImportError:
    TransportError = Exception  # type: ignore
    GoogleRequest = None
    google_id_token = None
    GOOGLE_AUTH_LIB_READY = False


def load_local_env(path=".env"):
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as env_file:
            for raw in env_file:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip("'").strip('"')
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        # Keep app booting even if .env cannot be read.
        pass


def first_env(*names):
    for name in names:
        val = (os.getenv(name) or "").strip()
        if val:
            return val
    return ""


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_local_env(os.path.join(BASE_DIR, ".env"))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static"),
    static_url_path="/static",
)
app.config.update(
    TEMPLATES_AUTO_RELOAD=True,
    SEND_FILE_MAX_AGE_DEFAULT=0
)
app.secret_key = first_env("FLASK_SECRET_KEY", "SECRET_KEY") or os.urandom(32)

GOOGLE_CLIENT_ID = first_env(
    "GOOGLE_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENT_ID",
    "GOOGLE_OAUTH_CLIENTID"
)
AUTH_DB_PATH = os.path.join(BASE_DIR, "users.db")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
EMAIL_OTP_LENGTH = 6
OTP_RE = re.compile(rf"^\d{{{EMAIL_OTP_LENGTH}}}$")
SMTP_HOST = first_env("SMTP_HOST")
SMTP_PORT = int(first_env("SMTP_PORT") or "587")
SMTP_USER = first_env("SMTP_USER")
SMTP_PASS = first_env("SMTP_PASS")
SMTP_FROM_EMAIL = first_env("SMTP_FROM_EMAIL") or SMTP_USER
SMTP_USE_TLS = first_env("SMTP_USE_TLS", "SMTP_TLS").lower() not in ("0", "false", "no")
SMTP_USE_SSL = first_env("SMTP_USE_SSL", "SMTP_SSL").lower() in ("1", "true", "yes")
FEEDBACK_TO_EMAIL = first_env("FEEDBACK_TO_EMAIL") or "pratikbhiwarkar@gmail.com"
EMAIL_VERIFY_TOKEN_TTL_SEC = int(first_env("EMAIL_VERIFY_TOKEN_TTL_SEC") or "86400")
PASSWORD_RESET_OTP_TTL_SEC = int(first_env("PASSWORD_RESET_OTP_TTL_SEC") or "600")

UPLOAD_FOLDER = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
UPLOAD_LOCK_DIR = os.path.join(UPLOAD_FOLDER, ".upload_locks")
UPLOAD_RECENT_DIR = os.path.join(UPLOAD_FOLDER, ".upload_recent")
os.makedirs(UPLOAD_LOCK_DIR, exist_ok=True)
os.makedirs(UPLOAD_RECENT_DIR, exist_ok=True)
UPLOAD_USER_ROOT = os.path.join(UPLOAD_FOLDER, "users")
JSON_USER_ROOT = os.path.join(BASE_DIR, "jsons", "users")
INDEX_USER_ROOT = os.path.join(BASE_DIR, "faiss_index", "users")
os.makedirs(UPLOAD_USER_ROOT, exist_ok=True)
os.makedirs(JSON_USER_ROOT, exist_ok=True)
os.makedirs(INDEX_USER_ROOT, exist_ok=True)
INGEST_SCRIPT_PATH = os.path.join(BASE_DIR, "ingest.py")
SUPPORTED_UPLOAD_EXTENSIONS = {
    ".pdf", ".docx", ".txt", ".md", ".csv", ".xlsx", ".pptx",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",
    ".mp4", ".mov", ".avi", ".mkv", ".webm",
}
SUPPORTED_UPLOAD_EXTENSIONS_TEXT = ", ".join(sorted(SUPPORTED_UPLOAD_EXTENSIONS))
UPLOAD_LOCK = Lock()
UPLOAD_IN_PROGRESS = set()
RECENT_UPLOADS = {}
UPLOAD_GUARD_TTL_SEC = 120
LOCK_STALE_SEC = 7200
INGEST_TIMEOUT_SEC = int(first_env("INGEST_TIMEOUT_SEC") or "3600")


def get_auth_db():
    conn = sqlite3.connect(AUTH_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_auth_db():
    with get_auth_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        user_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "email_verified" not in user_cols:
            # Existing users are treated as verified to avoid lockout after migration.
            conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1")
        user_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "email_verified_at" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN email_verified_at INTEGER")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                user_sub TEXT NOT NULL,
                title TEXT NOT NULL,
                doc_name TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                user_sub TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS feedback_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                feedback TEXT NOT NULL,
                user_sub TEXT,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS email_verification_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                expires_at INTEGER NOT NULL,
                used_at INTEGER,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS password_reset_otps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                code_hash TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                used_at INTEGER,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_sub ON chat_sessions(user_sub, updated_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_messages_session ON chat_messages(session_id, created_at ASC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_email_verification_user ON email_verification_tokens(user_id, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_password_reset_otp_user ON password_reset_otps(user_id, created_at DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_password_reset_otp_lookup ON password_reset_otps(user_id, code_hash, used_at, expires_at)"
        )


def normalize_email(email):
    return (email or "").strip().lower()


def user_storage_key(user_sub):
    raw = str(user_sub or "").strip().lower()
    if not raw:
        return "anonymous"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def ensure_user_storage_dirs(user_sub):
    key = user_storage_key(user_sub)
    upload_dir = os.path.abspath(os.path.join(UPLOAD_USER_ROOT, key))
    json_dir = os.path.abspath(os.path.join(JSON_USER_ROOT, key))
    index_dir = os.path.abspath(os.path.join(INDEX_USER_ROOT, key))
    os.makedirs(upload_dir, exist_ok=True)
    os.makedirs(json_dir, exist_ok=True)
    os.makedirs(index_dir, exist_ok=True)
    return key, upload_dir, json_dir, index_dir


def sanitize_assistant_text(content):
    text = str(content or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    return text


def normalize_session_doc_names(value):
    items = []
    if value is None:
        return []

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        if raw.startswith("[") and raw.endswith("]"):
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, (list, tuple, set)):
                items = [str(entry) for entry in parsed if entry is not None]
            else:
                items = [raw]
        else:
            items = [raw]
    elif isinstance(value, (list, tuple, set)):
        items = [str(entry) for entry in value if entry is not None]
    else:
        items = [str(value)]

    cleaned = []
    seen = set()
    for item in items:
        name = str(item or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(name[:260])
    return cleaned


def serialize_session_doc_names(doc_names):
    names = normalize_session_doc_names(doc_names)
    if not names:
        return None
    if len(names) == 1:
        return names[0]

    serialized = json.dumps(names, ensure_ascii=False)
    max_len = 4000
    if len(serialized) <= max_len:
        return serialized

    trimmed = []
    for name in names:
        candidate = trimmed + [name]
        payload = json.dumps(candidate, ensure_ascii=False)
        if len(payload) > max_len:
            break
        trimmed = candidate
    if not trimmed:
        return names[0]
    return json.dumps(trimmed, ensure_ascii=False)


def build_session_doc_payload(raw_doc_name):
    doc_names = normalize_session_doc_names(raw_doc_name)
    primary = doc_names[0] if doc_names else None
    return primary, doc_names


def build_local_user(row):
    verified = row["email_verified"] if "email_verified" in row.keys() else 1
    return {
        "sub": f"local:{row['id']}",
        "name": row["name"],
        "email": row["email"],
        "picture": None,
        "email_verified": bool(verified)
    }


def get_current_user():
    user = session.get("user")
    if not isinstance(user, dict):
        return None
    if not user.get("sub") or not user.get("email"):
        return None
    return {
        "sub": user.get("sub"),
        "name": user.get("name") or "User",
        "email": user.get("email"),
        "picture": user.get("picture"),
        "email_verified": user.get("email_verified")
    }


def login_required(route_fn):
    @wraps(route_fn)
    def wrapped(*args, **kwargs):
        if not get_current_user():
            return jsonify({"error": "Authentication required"}), 401
        return route_fn(*args, **kwargs)
    return wrapped


def verify_google_credential(credential):
    if GOOGLE_AUTH_LIB_READY:
        payload = google_id_token.verify_oauth2_token(
            credential,
            GoogleRequest(),
            GOOGLE_CLIENT_ID
        )
    else:
        query = urlencode({"id_token": credential})
        url = f"https://oauth2.googleapis.com/tokeninfo?{query}"
        with urlopen(url, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))

    aud = payload.get("aud")
    if isinstance(aud, (list, tuple, set)):
        valid_aud = GOOGLE_CLIENT_ID in aud
    else:
        valid_aud = aud == GOOGLE_CLIENT_ID
    if not valid_aud:
        raise ValueError("Google token audience mismatch")

    issuer = payload.get("iss")
    if issuer not in ("accounts.google.com", "https://accounts.google.com"):
        raise ValueError("Invalid Google token issuer")

    try:
        expires_at = int(payload.get("exp"))
    except (TypeError, ValueError):
        expires_at = 0
    if expires_at <= int(time.time()):
        raise ValueError("Google token is expired")

    verified = payload.get("email_verified")
    if isinstance(verified, str):
        verified = verified.lower() == "true"
    if verified is not True:
        raise ValueError("Google account email is not verified")

    if not payload.get("sub") or not payload.get("email"):
        raise ValueError("Google token is missing required user claims")

    return {
        "sub": payload.get("sub"),
        "name": payload.get("name") or "Google User",
        "email": payload.get("email"),
        "picture": payload.get("picture")
    }


init_auth_db()


def now_ts():
    return int(time.time())


def smtp_send_message(message):
    if not SMTP_HOST or not SMTP_FROM_EMAIL:
        raise RuntimeError("SMTP is not configured on server")
    if SMTP_USE_SSL:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
            smtp.ehlo()
            if SMTP_USER and SMTP_PASS:
                smtp.login(SMTP_USER, SMTP_PASS)
            smtp.send_message(message)
        return

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as smtp:
        smtp.ehlo()
        if SMTP_USE_TLS:
            smtp.starttls()
            smtp.ehlo()
        if SMTP_USER and SMTP_PASS:
            smtp.login(SMTP_USER, SMTP_PASS)
        smtp.send_message(message)


def generate_email_otp():
    return f"{secrets.randbelow(10 ** EMAIL_OTP_LENGTH):0{EMAIL_OTP_LENGTH}d}"


def issue_email_verification_token(user_id):
    now = now_ts()
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    expires_at = now + max(300, EMAIL_VERIFY_TOKEN_TTL_SEC)

    with get_auth_db() as conn:
        conn.execute(
            "UPDATE email_verification_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, user_id)
        )
        conn.execute(
            """
            INSERT INTO email_verification_tokens (user_id, token_hash, expires_at, used_at, created_at)
            VALUES (?, ?, ?, NULL, ?)
            """,
            (user_id, token_hash, expires_at, now)
        )
    return token


def send_email_verification_email(name, email, verify_url):
    if not SMTP_HOST or not SMTP_FROM_EMAIL:
        raise RuntimeError("SMTP is not configured on server")

    message = EmailMessage()
    message["Subject"] = "Verify your email for RAG Based AI Teaching Assistant"
    message["From"] = SMTP_FROM_EMAIL
    message["To"] = email
    message.set_content(
        "\n".join(
            [
                f"Hi {name},",
                "",
                "Thank you for signing up.",
                "Please verify your email address by opening this link:",
                verify_url,
                "",
                f"This link expires in {EMAIL_VERIFY_TOKEN_TTL_SEC // 3600} hours.",
                "If you did not create this account, you can ignore this email.",
            ]
        )
    )
    smtp_send_message(message)


def consume_email_verification_token(token):
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = now_ts()
    with get_auth_db() as conn:
        row = conn.execute(
            """
            SELECT evt.id AS token_id, evt.user_id, evt.expires_at, evt.used_at,
                   u.id, u.name, u.email, u.email_verified
            FROM email_verification_tokens evt
            JOIN users u ON u.id = evt.user_id
            WHERE evt.token_hash = ?
            """,
            (token_hash,)
        ).fetchone()
        if not row:
            return "invalid", None
        if row["used_at"] is not None:
            return "used", row
        if int(row["expires_at"]) < now:
            conn.execute(
                "UPDATE email_verification_tokens SET used_at = ? WHERE id = ?",
                (now, row["token_id"])
            )
            return "expired", row
        if row["email_verified"]:
            conn.execute(
                "UPDATE email_verification_tokens SET used_at = ? WHERE id = ?",
                (now, row["token_id"])
            )
            return "already_verified", row

        conn.execute(
            "UPDATE users SET email_verified = 1, email_verified_at = ? WHERE id = ?",
            (now, row["user_id"])
        )
        conn.execute(
            "UPDATE email_verification_tokens SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, row["user_id"])
        )
        verified_user = conn.execute(
            "SELECT id, name, email, email_verified FROM users WHERE id = ?",
            (row["user_id"],)
        ).fetchone()
        return "verified", verified_user


def issue_password_reset_otp(user_id):
    now = now_ts()
    otp = generate_email_otp()
    code_hash = hashlib.sha256(otp.encode("utf-8")).hexdigest()
    expires_at = now + max(300, PASSWORD_RESET_OTP_TTL_SEC)

    with get_auth_db() as conn:
        conn.execute(
            "UPDATE password_reset_otps SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, user_id)
        )
        conn.execute(
            """
            INSERT INTO password_reset_otps (user_id, code_hash, expires_at, used_at, created_at)
            VALUES (?, ?, ?, NULL, ?)
            """,
            (user_id, code_hash, expires_at, now)
        )
    return otp


def send_password_reset_otp_email(name, email, otp):
    if not SMTP_HOST or not SMTP_FROM_EMAIL:
        raise RuntimeError("SMTP is not configured on server")
    ttl_minutes = max(1, int(round(PASSWORD_RESET_OTP_TTL_SEC / 60)))

    message = EmailMessage()
    message["Subject"] = "Your RBATA password reset OTP"
    message["From"] = SMTP_FROM_EMAIL
    message["To"] = email
    message.set_content(
        "\n".join(
            [
                f"Hi {name},",
                "",
                "Use this OTP to reset your RBATA account password:",
                f"OTP: {otp}",
                "",
                f"This OTP expires in {ttl_minutes} minute(s).",
                "Do not share this OTP with anyone.",
                "If you did not request this, you can ignore this email.",
            ]
        )
    )
    smtp_send_message(message)


def consume_password_reset_otp(user_id, otp):
    if not OTP_RE.match(otp or ""):
        return "invalid", None

    code_hash = hashlib.sha256(otp.encode("utf-8")).hexdigest()
    now = now_ts()
    with get_auth_db() as conn:
        row = conn.execute(
            """
            SELECT id, user_id, expires_at, used_at
            FROM password_reset_otps
            WHERE user_id = ? AND code_hash = ?
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (user_id, code_hash)
        ).fetchone()
        if not row:
            return "invalid", None
        if row["used_at"] is not None:
            return "used", row
        if int(row["expires_at"]) < now:
            conn.execute(
                "UPDATE password_reset_otps SET used_at = ? WHERE id = ?",
                (now, row["id"])
            )
            return "expired", row

        conn.execute(
            "UPDATE password_reset_otps SET used_at = ? WHERE user_id = ? AND used_at IS NULL",
            (now, user_id)
        )
        return "verified", row


def send_feedback_email(name, email, feedback, submitted_at, user_sub=None):
    if not SMTP_HOST or not SMTP_FROM_EMAIL or not FEEDBACK_TO_EMAIL:
        raise RuntimeError("SMTP is not configured on server")

    message = EmailMessage()
    message["Subject"] = "RBATA Feedback Submission"
    message["From"] = SMTP_FROM_EMAIL
    message["To"] = FEEDBACK_TO_EMAIL

    body_lines = [
        "New feedback received from RBATA",
        "",
        f"Name: {name}",
        f"Email: {email}",
        f"User: {user_sub or 'Anonymous'}",
        f"Submitted At (epoch): {submitted_at}",
        "",
        "Feedback:",
        feedback
    ]
    message.set_content("\n".join(body_lines))
    smtp_send_message(message)


def cleanup_recent_uploads():
    now = time.time()
    stale = [k for k, t in RECENT_UPLOADS.items() if (now - t) > UPLOAD_GUARD_TTL_SEC]
    for k in stale:
        RECENT_UPLOADS.pop(k, None)


def recent_stamp_path(namespace, file_hash):
    return os.path.join(UPLOAD_RECENT_DIR, f"{namespace}_{file_hash}.stamp")


def lock_file_path(namespace, file_hash):
    return os.path.join(UPLOAD_LOCK_DIR, f"{namespace}_{file_hash}.lock")


def is_recent_upload(namespace, file_hash):
    path = recent_stamp_path(namespace, file_hash)
    if not os.path.exists(path):
        return False
    return (time.time() - os.path.getmtime(path)) <= UPLOAD_GUARD_TTL_SEC


def mark_recent_upload(namespace, file_hash):
    path = recent_stamp_path(namespace, file_hash)
    with open(path, "a", encoding="utf-8"):
        pass
    os.utime(path, None)


def acquire_file_lock(namespace, file_hash):
    """Atomic cross-process lock. Returns lock path or None if already locked."""
    path = lock_file_path(namespace, file_hash)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode("utf-8"))
            os.close(fd)
            return path
        except FileExistsError:
            try:
                if (time.time() - os.path.getmtime(path)) > LOCK_STALE_SEC:
                    os.remove(path)
                    continue
            except FileNotFoundError:
                continue
            return None
    return None


def release_file_lock(lock_path):
    if not lock_path:
        return
    try:
        os.remove(lock_path)
    except FileNotFoundError:
        pass


def hash_uploaded_file(file_storage, chunk_size=1024 * 1024):
    """Hash uploaded content without loading full payload into memory."""
    stream = getattr(file_storage, "stream", None)
    if stream is None:
        data = file_storage.read()
        file_storage.seek(0)
        return hashlib.sha256(data).hexdigest(), len(data)

    hasher = hashlib.sha256()
    total_size = 0
    try:
        stream.seek(0)
    except Exception:
        pass

    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        hasher.update(chunk)
        total_size += len(chunk)

    try:
        stream.seek(0)
    except Exception:
        try:
            file_storage.seek(0)
        except Exception:
            pass

    return hasher.hexdigest(), total_size


@app.route("/")
def home():
    return render_template(
        "index.html",
        google_client_id=GOOGLE_CLIENT_ID
    )


@app.route("/contact")
def contact_page():
    return render_template("contact.html")


@app.route("/about")
def about_page():
    return render_template("about.html")


@app.route("/forgot-password", methods=["GET"])
def forgot_password_page():
    return render_template("forgot_password.html")


@app.route("/api/feedback", methods=["POST"])
def submit_feedback():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = normalize_email(data.get("email"))
    feedback = (data.get("feedback") or "").strip()

    if len(name) < 2:
        return jsonify({"error": "Name must be at least 2 characters"}), 400
    if len(name) > 120:
        return jsonify({"error": "Name is too long"}), 400
    if not EMAIL_RE.match(email):
        return jsonify({"error": "Valid email is required"}), 400
    if len(feedback) < 10:
        return jsonify({"error": "Feedback must be at least 10 characters"}), 400
    if len(feedback) > 5000:
        return jsonify({"error": "Feedback is too long"}), 400

    user = get_current_user()
    user_sub = user.get("sub") if user else None
    submitted_at = now_ts()

    with get_auth_db() as conn:
        conn.execute(
            """
            INSERT INTO feedback_submissions (name, email, feedback, user_sub, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (name, email, feedback, user_sub, submitted_at)
        )

    try:
        send_feedback_email(name, email, feedback, submitted_at, user_sub=user_sub)
    except Exception:
        return jsonify({
            "error": "Feedback saved, but email delivery failed. Configure SMTP settings on server."
        }), 502

    return jsonify({"message": "Feedback submitted successfully"})


@app.route("/auth/status", methods=["GET"])
def auth_status():
    user = get_current_user()
    return jsonify({
        "authenticated": bool(user),
        "user": user
    })


@app.route("/auth/google", methods=["POST"])
def auth_google():
    if not GOOGLE_CLIENT_ID:
        return jsonify({
            "error": "GOOGLE_CLIENT_ID is not configured on server"
        }), 500

    data = request.get_json(silent=True) or {}
    credential = (data.get("credential") or "").strip()
    if not credential:
        return jsonify({"error": "Google credential is required"}), 400

    try:
        user = verify_google_credential(credential)
    except HTTPError:
        return jsonify({"error": "Invalid Google credential"}), 401
    except URLError:
        return jsonify({"error": "Unable to reach Google auth service"}), 502
    except TransportError:
        return jsonify({"error": "Unable to validate Google credential"}), 502
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 401

    session["user"] = user
    return jsonify({
        "message": "Authenticated",
        "user": user
    })


@app.route("/auth/verify-email", methods=["GET"])
def auth_verify_email():
    token = (request.args.get("token") or "").strip()
    if not token:
        return (
            "<h3>Email verification failed</h3>"
            "<p>Verification token is missing.</p>"
            "<p><a href='/'>Back to app</a></p>",
            400,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    status, row = consume_email_verification_token(token)
    if status == "verified" and row:
        session["user"] = build_local_user(row)
        return (
            "<h3>Email verified successfully</h3>"
            "<p>Your account is now active. You can continue to the app.</p>"
            "<p><a href='/'>Continue</a></p>",
            200,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    if status == "already_verified":
        return (
            "<h3>Email already verified</h3>"
            "<p>Your account is already active.</p>"
            "<p><a href='/'>Continue</a></p>",
            200,
            {"Content-Type": "text/html; charset=utf-8"},
        )
    if status == "expired":
        return (
            "<h3>Verification link expired</h3>"
            "<p>Please log in and request a new verification email.</p>"
            "<p><a href='/'>Back to app</a></p>",
            400,
            {"Content-Type": "text/html; charset=utf-8"},
        )
    if status == "used":
        return (
            "<h3>Verification link already used</h3>"
            "<p>Please log in to continue.</p>"
            "<p><a href='/'>Back to app</a></p>",
            400,
            {"Content-Type": "text/html; charset=utf-8"},
        )

    return (
        "<h3>Email verification failed</h3>"
        "<p>Invalid verification token.</p>"
        "<p><a href='/'>Back to app</a></p>",
        400,
        {"Content-Type": "text/html; charset=utf-8"},
    )


@app.route("/auth/resend-verification", methods=["POST"])
def auth_resend_verification():
    data = request.get_json(silent=True) or {}
    email = normalize_email(data.get("email"))
    if not EMAIL_RE.match(email):
        return jsonify({"error": "Valid email is required"}), 400

    with get_auth_db() as conn:
        row = conn.execute(
            "SELECT id, name, email, email_verified FROM users WHERE email = ?",
            (email,)
        ).fetchone()

    if not row:
        return jsonify({
            "message": "If this email exists, a verification link has been sent."
        })
    if row["email_verified"]:
        return jsonify({"message": "Email is already verified. Please log in."})

    token = issue_email_verification_token(row["id"])
    verify_url = f"{request.host_url.rstrip('/')}/auth/verify-email?token={token}"
    try:
        send_email_verification_email(row["name"], row["email"], verify_url)
    except Exception:
        return jsonify({
            "error": "Unable to send verification email. Configure SMTP settings on server."
        }), 502

    return jsonify({"message": "Verification email sent. Please check your inbox."})


@app.route("/auth/signup", methods=["POST"])
def auth_signup():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = normalize_email(data.get("email"))
    password = data.get("password") or ""

    if len(name) < 2:
        return jsonify({"error": "Name must be at least 2 characters"}), 400
    if len(name) > 120:
        return jsonify({"error": "Name is too long"}), 400
    if not EMAIL_RE.match(email):
        return jsonify({"error": "Valid email is required"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    if len(password) > 256:
        return jsonify({"error": "Password is too long"}), 400

    password_hash = generate_password_hash(password)
    now = now_ts()

    try:
        with get_auth_db() as conn:
            cur = conn.execute(
                """
                INSERT INTO users (name, email, password_hash, email_verified, email_verified_at, created_at)
                VALUES (?, ?, ?, 0, NULL, ?)
                """,
                (name, email, password_hash, now)
            )
            user_id = cur.lastrowid
    except sqlite3.IntegrityError:
        return jsonify({"error": "Email already registered"}), 409

    token = issue_email_verification_token(user_id)
    verify_url = f"{request.host_url.rstrip('/')}/auth/verify-email?token={token}"
    try:
        send_email_verification_email(name, email, verify_url)
    except Exception:
        return jsonify({
            "error": "Account created, but verification email delivery failed. Configure SMTP settings and resend verification."
        }), 502

    return jsonify({
        "message": "Account created. Verify your email before logging in.",
        "verification_required": True
    }), 201


@app.route("/auth/forgot-password", methods=["POST"])
def auth_forgot_password():
    data = request.get_json(silent=True) or {}
    email = normalize_email(data.get("email"))
    if not EMAIL_RE.match(email):
        return jsonify({"error": "Valid email is required"}), 400

    with get_auth_db() as conn:
        row = conn.execute(
            "SELECT id, name, email, email_verified FROM users WHERE email = ?",
            (email,)
        ).fetchone()

    generic_message = "If this email exists, a password reset OTP has been sent."
    if not row or not row["email_verified"]:
        return jsonify({"message": generic_message})

    otp = issue_password_reset_otp(row["id"])
    try:
        send_password_reset_otp_email(row["name"], row["email"], otp)
    except Exception:
        return jsonify({
            "error": "Unable to send password reset OTP. Configure SMTP settings on server."
        }), 502

    return jsonify({
        "message": "Password reset OTP sent to your email.",
        "otp_required": True
    })


@app.route("/auth/reset-password", methods=["POST"])
def auth_reset_password():
    data = request.get_json(silent=True) or {}
    email = normalize_email(data.get("email"))
    otp = (data.get("otp") or "").strip()
    new_password = data.get("new_password") or ""

    if not EMAIL_RE.match(email):
        return jsonify({"error": "Valid email is required"}), 400
    if not OTP_RE.match(otp):
        return jsonify({"error": f"Valid {EMAIL_OTP_LENGTH}-digit OTP is required"}), 400
    if len(new_password) < 8:
        return jsonify({"error": "New password must be at least 8 characters"}), 400
    if len(new_password) > 256:
        return jsonify({"error": "New password is too long"}), 400

    with get_auth_db() as conn:
        row = conn.execute(
            "SELECT id, email_verified FROM users WHERE email = ?",
            (email,)
        ).fetchone()
    if not row or not row["email_verified"]:
        return jsonify({"error": "Invalid password reset request"}), 400

    status, _ = consume_password_reset_otp(row["id"], otp)
    if status == "expired":
        return jsonify({"error": "OTP expired. Request a new reset OTP."}), 400
    if status == "used":
        return jsonify({"error": "OTP already used. Request a new reset OTP."}), 400
    if status != "verified":
        return jsonify({"error": "Invalid OTP"}), 400

    with get_auth_db() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (generate_password_hash(new_password), row["id"])
        )
    return jsonify({"message": "Password reset successful. Please log in."})


@app.route("/auth/login", methods=["POST"])
def auth_login():
    data = request.get_json(silent=True) or {}
    email = normalize_email(data.get("email"))
    password = data.get("password") or ""

    if not EMAIL_RE.match(email):
        return jsonify({"error": "Valid email is required"}), 400
    if not password:
        return jsonify({"error": "Password is required"}), 400

    with get_auth_db() as conn:
        row = conn.execute(
            "SELECT id, name, email, password_hash, email_verified FROM users WHERE email = ?",
            (email,)
        ).fetchone()

    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify({"error": "Invalid email or password"}), 401
    if not row["email_verified"]:
        return jsonify({
            "error": "Email not verified. Please check inbox or resend verification email.",
            "verification_required": True
        }), 403

    session["user"] = build_local_user(row)
    return jsonify({
        "message": "Authenticated",
        "user": session["user"]
    })


@app.route("/auth/logout", methods=["POST"])
def auth_logout():
    session.pop("user", None)
    return jsonify({"message": "Signed out"})


@app.route("/chat/sessions", methods=["GET"])
@login_required
def list_chat_sessions():
    user = get_current_user()
    user_sub = user["sub"]

    with get_auth_db() as conn:
        rows = conn.execute(
            """
            SELECT id, title, doc_name, created_at, updated_at
            FROM chat_sessions
            WHERE user_sub = ?
            ORDER BY updated_at DESC, created_at DESC
            """,
            (user_sub,)
        ).fetchall()

    sessions_payload = []
    for row in rows:
        doc_name, doc_names = build_session_doc_payload(row["doc_name"])
        sessions_payload.append(
            {
                "id": row["id"],
                "title": row["title"],
                "doc_name": doc_name,
                "doc_names": doc_names,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"]
            }
        )
    return jsonify({"sessions": sessions_payload})


@app.route("/chat/sessions", methods=["POST"])
@login_required
def upsert_chat_session():
    user = get_current_user()
    user_sub = user["sub"]
    data = request.get_json(silent=True) or {}

    session_id = (data.get("id") or "").strip()
    title = (data.get("title") or "").strip()
    has_doc_field = any(
        key in data for key in ("doc_names", "docNames", "doc_name", "docName")
    )
    incoming_doc_value = data.get("doc_names")
    if incoming_doc_value is None:
        incoming_doc_value = data.get("docNames")
    if incoming_doc_value is None:
        incoming_doc_value = data.get("doc_name")
    if incoming_doc_value is None:
        incoming_doc_value = data.get("docName")
    incoming_doc_names = normalize_session_doc_names(incoming_doc_value)

    if not session_id:
        session_id = f"sess-{uuid.uuid4().hex}"
    if not title:
        title = "New session"
    if len(title) > 220:
        return jsonify({"error": "Session title is too long"}), 400
    ts = now_ts()
    with get_auth_db() as conn:
        existing = conn.execute(
            "SELECT user_sub, created_at, doc_name FROM chat_sessions WHERE id = ?",
            (session_id,)
        ).fetchone()

        if existing and existing["user_sub"] != user_sub:
            return jsonify({"error": "Forbidden session access"}), 403

        if has_doc_field:
            db_doc_name = serialize_session_doc_names(incoming_doc_names)
        elif existing:
            db_doc_name = existing["doc_name"]
        else:
            db_doc_name = None

        if existing:
            created_at = existing["created_at"]
            conn.execute(
                """
                UPDATE chat_sessions
                SET title = ?, doc_name = ?, updated_at = ?
                WHERE id = ? AND user_sub = ?
                """,
                (title, db_doc_name, ts, session_id, user_sub)
            )
        else:
            created_at = ts
            conn.execute(
                """
                INSERT INTO chat_sessions (id, user_sub, title, doc_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, user_sub, title, db_doc_name, ts, ts)
            )

    doc_name, doc_names = build_session_doc_payload(db_doc_name)
    return jsonify({
        "session": {
            "id": session_id,
            "title": title,
            "doc_name": doc_name,
            "doc_names": doc_names,
            "created_at": created_at,
            "updated_at": ts
        }
    })


@app.route("/chat/sessions/<session_id>", methods=["GET"])
@login_required
def get_chat_session(session_id):
    user = get_current_user()
    user_sub = user["sub"]

    with get_auth_db() as conn:
        sess = conn.execute(
            """
            SELECT id, title, doc_name, created_at, updated_at
            FROM chat_sessions
            WHERE id = ? AND user_sub = ?
            """,
            (session_id, user_sub)
        ).fetchone()
        if not sess:
            return jsonify({"error": "Session not found"}), 404

        msgs = conn.execute(
            """
            SELECT id, role, content, created_at
            FROM chat_messages
            WHERE session_id = ? AND user_sub = ?
            ORDER BY id ASC
            """,
            (session_id, user_sub)
        ).fetchall()

    messages_payload = []
    for row in msgs:
        msg_content = row["content"]
        if row["role"] == "assistant":
            msg_content = sanitize_assistant_text(msg_content)
        messages_payload.append(
            {
                "id": row["id"],
                "role": row["role"],
                "content": msg_content,
                "created_at": row["created_at"]
            }
        )
    doc_name, doc_names = build_session_doc_payload(sess["doc_name"])
    return jsonify({
        "session": {
            "id": sess["id"],
            "title": sess["title"],
            "doc_name": doc_name,
            "doc_names": doc_names,
            "created_at": sess["created_at"],
            "updated_at": sess["updated_at"]
        },
        "messages": messages_payload
    })


@app.route("/chat/sessions/<session_id>", methods=["DELETE"])
@login_required
def delete_chat_session(session_id):
    user = get_current_user()
    user_sub = user["sub"]

    with get_auth_db() as conn:
        sess = conn.execute(
            "SELECT id FROM chat_sessions WHERE id = ? AND user_sub = ?",
            (session_id, user_sub)
        ).fetchone()
        if not sess:
            return jsonify({"error": "Session not found"}), 404

        conn.execute(
            "DELETE FROM chat_messages WHERE session_id = ? AND user_sub = ?",
            (session_id, user_sub)
        )
        conn.execute(
            "DELETE FROM chat_sessions WHERE id = ? AND user_sub = ?",
            (session_id, user_sub)
        )

    return jsonify({"message": "Session deleted"})


@app.route("/chat/sessions", methods=["DELETE"])
@login_required
def clear_chat_sessions():
    user = get_current_user()
    user_sub = user["sub"]

    with get_auth_db() as conn:
        conn.execute("DELETE FROM chat_messages WHERE user_sub = ?", (user_sub,))
        conn.execute("DELETE FROM chat_sessions WHERE user_sub = ?", (user_sub,))

    return jsonify({"message": "All sessions deleted"})


@app.route("/chat/messages", methods=["POST"])
@login_required
def add_chat_message():
    user = get_current_user()
    user_sub = user["sub"]
    data = request.get_json(silent=True) or {}

    session_id = (data.get("session_id") or "").strip()
    role = (data.get("role") or "").strip().lower()
    content = (data.get("content") or "").strip()

    if not session_id:
        return jsonify({"error": "session_id is required"}), 400
    if role not in ("user", "assistant"):
        return jsonify({"error": "role must be user or assistant"}), 400
    if role == "assistant":
        content = sanitize_assistant_text(content)
    if not content:
        return jsonify({"error": "content is required"}), 400
    if len(content) > 30000:
        return jsonify({"error": "content is too long"}), 400

    ts = now_ts()
    with get_auth_db() as conn:
        sess = conn.execute(
            "SELECT id FROM chat_sessions WHERE id = ? AND user_sub = ?",
            (session_id, user_sub)
        ).fetchone()
        if not sess:
            return jsonify({"error": "Session not found"}), 404

        cur = conn.execute(
            """
            INSERT INTO chat_messages (session_id, user_sub, role, content, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_id, user_sub, role, content, ts)
        )
        conn.execute(
            "UPDATE chat_sessions SET updated_at = ? WHERE id = ? AND user_sub = ?",
            (ts, session_id, user_sub)
        )
        msg_id = cur.lastrowid

    return jsonify({
        "message": {
            "id": msg_id,
            "session_id": session_id,
            "role": role,
            "content": content,
            "created_at": ts
        }
    }), 201


@app.route("/ask", methods=["POST"])
@login_required
def ask():
    user = get_current_user()
    user_sub = user["sub"]
    data = request.get_json(silent=True) or {}
    question = data.get("question")
    document = data.get("document")

    if not question:
        return jsonify({"error": "Question required"}), 400

    try:
        from query_core import run_query  # Lazy import avoids startup crash when FAISS is missing.
    except ModuleNotFoundError as exc:
        return jsonify({
            "error": f"Query dependency missing: {exc.name}. Install required packages (for example, faiss)."
        }), 500

    try:
        result = run_query(
            question,
            document,
            user_sub=user_sub,
            user_name=user.get("name"),
        )
    except Exception as exc:
        print(f"[ask] query error: {exc}", flush=True)
        return jsonify({
            "error": f"Query failed: {exc}"
        }), 500
    if isinstance(result, dict):
        answer = result.get("answer")
        chunks = result.get("chunks")
        if isinstance(answer, str):
            result["answer"] = sanitize_assistant_text(answer)
        if isinstance(chunks, str):
            result["chunks"] = sanitize_assistant_text(chunks)
    return jsonify(result)


@app.route("/upload", methods=["POST"])
@login_required
def upload():
    user = get_current_user()
    user_sub = user["sub"]
    user_key, user_upload_dir, user_json_dir, user_index_dir = ensure_user_storage_dirs(user_sub)
    file = request.files.get("file")
    upload_id = (request.form.get("upload_id") or "").strip()

    if not file:
        return jsonify({"error": "No file uploaded"}), 400

    filename = secure_filename(file.filename or "")
    if not filename:
        return jsonify({"error": "Invalid file name"}), 400

    ext = os.path.splitext(filename)[1].lower()
    if ext not in SUPPORTED_UPLOAD_EXTENSIONS:
        shown_ext = ext if ext else "(no extension)"
        return jsonify({
            "error": (
                f"Unsupported file type {shown_ext}. "
                f"Supported types: {SUPPORTED_UPLOAD_EXTENSIONS_TEXT}"
            )
        }), 400

    # Use content-based key so duplicate requests are blocked even if upload_id differs.
    try:
        file_hash, file_size = hash_uploaded_file(file)
    except Exception as exc:
        return jsonify({
            "error": f"Unable to read upload payload: {exc}"
        }), 400
    request_key = f"{user_key}:{filename}:{file_size}:{file_hash}"

    cross_lock = acquire_file_lock(user_key, file_hash)
    if not cross_lock:
        print(
            f"[upload] already in progress (cross-process): {filename} "
            f"(user={user_key}, upload_id={upload_id or 'none'})",
            flush=True
        )
        return jsonify({
            "message": "Upload already in progress"
        }), 202

    with UPLOAD_LOCK:
        cleanup_recent_uploads()
        if request_key in RECENT_UPLOADS or is_recent_upload(user_key, file_hash):
            print(
                f"[upload] duplicate skipped: {filename} "
                f"(user={user_key}, upload_id={upload_id or 'none'})",
                flush=True
            )
            release_file_lock(cross_lock)
            return jsonify({
                "message": "Duplicate upload skipped"
            })
        if request_key in UPLOAD_IN_PROGRESS:
            print(
                f"[upload] already in progress: {filename} "
                f"(user={user_key}, upload_id={upload_id or 'none'})",
                flush=True
            )
            release_file_lock(cross_lock)
            return jsonify({
                "message": "Upload already in progress"
            }), 202
        UPLOAD_IN_PROGRESS.add(request_key)

    print(
        f"[upload] ingest start: {filename} "
        f"(user={user_key}, upload_id={upload_id or 'none'})",
        flush=True
    )

    # Keep the upload path absolute so ingest subprocess cwd changes
    # do not break file resolution.
    path = os.path.abspath(os.path.join(user_upload_dir, filename))
    try:
        file.save(path)
    except Exception as exc:
        with UPLOAD_LOCK:
            UPLOAD_IN_PROGRESS.discard(request_key)
        release_file_lock(cross_lock)
        return jsonify({
            "error": f"Unable to save uploaded file: {exc}"
        }), 500
    if not os.path.isfile(path):
        with UPLOAD_LOCK:
            UPLOAD_IN_PROGRESS.discard(request_key)
        release_file_lock(cross_lock)
        return jsonify({
            "error": "Uploaded file was not persisted to disk."
        }), 500

    try:
        print(
            f"[upload] ingest file path: {path} "
            f"(exists={os.path.exists(path)}, cwd={BASE_DIR})",
            flush=True
        )
        proc = subprocess.run(
            [
                sys.executable,
                INGEST_SCRIPT_PATH,
                path,
                "--json-folder",
                user_json_dir,
                "--index-folder",
                user_index_dir,
            ],
            capture_output=True,
            text=True,
            cwd=BASE_DIR,
            timeout=INGEST_TIMEOUT_SEC
        )
        if proc.returncode != 0:
            combined = (proc.stderr or "").strip() or (proc.stdout or "").strip()
            lines = [line.strip() for line in combined.splitlines() if line.strip()]
            detail = " | ".join(lines[-3:]) if lines else "Unknown ingestion error"
            print(f"[upload] ingest error: {detail}", flush=True)
            return jsonify({
                "error": f"Ingestion failed: {detail}"
            }), 500

        with UPLOAD_LOCK:
            RECENT_UPLOADS[request_key] = time.time()
        mark_recent_upload(user_key, file_hash)
        print(f"[upload] ingest done: {filename} (user={user_key})", flush=True)
        return jsonify({
            "message": "File ingested and FAISS index updated successfully"
        })
    except subprocess.TimeoutExpired:
        print(f"[upload] ingest timeout: {filename} (user={user_key})", flush=True)
        return jsonify({
            "error": "Ingestion timed out. Try a smaller file or check server load."
        }), 504
    except Exception as exc:
        print(f"[upload] ingest exception: {exc}", flush=True)
        return jsonify({
            "error": "Ingestion failed"
        }), 500
    finally:
        with UPLOAD_LOCK:
            UPLOAD_IN_PROGRESS.discard(request_key)
        release_file_lock(cross_lock)

if __name__ == "__main__":
    app.run(debug=True, use_reloader=False)
