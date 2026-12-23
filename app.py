from __future__ import annotations

if __name__ == "__main__":
    from app import run
    run()
    raise SystemExit

import hmac
import json
import secrets
import time
from decimal import Decimal, InvalidOperation
import os
import random
import re
import sqlite3
from datetime import date, datetime, timedelta
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen

from flask import Flask, Response, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ledger_files import MIME, csv_rows, decode_csv, excel_rows, export_csv, export_excel, read_records
from ledger_reports import export_pdf, export_word
from ledger_logs import install_logs


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("LEDGER_DB_PATH") or BASE_DIR / "family_ledger.db")

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("LEDGER_SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("LEDGER_HTTPS") == "1",
    MAX_CONTENT_LENGTH=16 * 1024 * 1024,
    WECHAT_APP_ID=os.environ.get("LEDGER_WECHAT_APP_ID", ""),
    WECHAT_APP_SECRET=os.environ.get("LEDGER_WECHAT_APP_SECRET", ""),
    WECHAT_OA_APP_ID=os.environ.get("LEDGER_WECHAT_OA_APP_ID", ""),
    WECHAT_OA_APP_SECRET=os.environ.get("LEDGER_WECHAT_OA_APP_SECRET", ""),
    WECHAT_CALLBACK_URL=os.environ.get("LEDGER_WECHAT_CALLBACK_URL", ""),
)
install_logs(app, DB_PATH.parent / "logs")
IDLE_TIMEOUT_SECONDS = 30 * 60
CHINESE_NAME_RE = re.compile(r"^[\u4e00-\u9fff]{2,12}$")
ENGLISH_USERNAME_RE = re.compile(r"^[A-Za-z]{3,24}$")


class InvalidInput(ValueError):
    pass


@app.errorhandler(InvalidInput)
def invalid_input(error):
    g.log_error = "invalid_input"
    return jsonify(error=str(error)), 400


@app.errorhandler(sqlite3.IntegrityError)
def integrity_error(error):
    g.log_error = "integrity_error"
    return jsonify(error="记录重复或关联数据不存在，请刷新后重试"), 409


@app.errorhandler(413)
def too_large(error):
    return jsonify(error="文件超过 16 MB，请拆分导入"), 413


def text_value(value, label="内容", *, optional=False, limit=200):
    if not isinstance(value, str) or len(value) > limit or (not optional and not value.strip()):
        raise InvalidInput(f"{label}不能为空且不能超过 {limit} 字符")
    return value.strip()


def integer(value, label="编号"):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise InvalidInput(f"{label}无效")
    return int(value)


def money(value, *, signed=False):
    if not re.fullmatch(r"-?(?:[0-9]{1,12}(?:\.[0-9]{0,2})?|\.[0-9]{1,2})", str(value).strip()):
        raise InvalidInput("金额最多保留两位小数")
    try:
        number = Decimal(str(value))
        if (not number.is_finite() or abs(number) > 10**11
                or (not signed and number <= 0) or number != number.quantize(Decimal("0.01"))):
            raise InvalidInput("金额无效，请检查正负号和小数位数")
    except InvalidOperation:
        raise InvalidInput("金额格式错误") from None
    return float(number)


def day_value(value):
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError:
        raise InvalidInput("日期无效，请使用 YYYY-MM-DD") from None
    return value


def month_value(value):
    if value is None or value == "":
        return date.today().strftime("%Y-%m")
    day_value(f"{value}-01")
    if value == "9999-12":
        raise InvalidInput("月份超出支持范围")
    return value


def color_value(data):
    color = data.get("color", "#38bdf8")
    if not isinstance(color, str) or not re.fullmatch("#[0-9a-fA-F]{6}", color):
        raise InvalidInput("颜色无效")
    return color


def payload():
    data = request.get_json()
    if not isinstance(data, dict):
        raise InvalidInput("请求需要 JSON 对象")
    return data


def connect_db():
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect_db()
    return g.db


@app.teardown_appcontext
def close_db(_: object) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.after_request
def add_no_store_headers(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    if (request.endpoint == "static" and response.status_code in (200, 304)
            and re.fullmatch(r"home-rabbit-(?:still-clear-v2\.png|[1-4]-clear-v2\.webp)|login-rabbit-coin-v1\.png|entry-rabbit-(?:text|manual|import)\.webp",
                             (request.view_args or {}).get("filename", ""))):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        response.headers.pop("Pragma", None)
        response.headers.pop("Expires", None)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    form_targets = "'self' https://open.weixin.qq.com" if request.endpoint in {"login", "wechat_start"} else "'self'"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        f"object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action {form_targets}"
    )
    return response


def rows(sql: str, params: tuple = ()) -> list[dict]:
    return [dict(row) for row in get_db().execute(sql, params).fetchall()]


def one(sql: str, params: tuple = ()) -> dict | None:
    row = get_db().execute(sql, params).fetchone()
    return dict(row) if row else None


def month_range(month: str) -> tuple[str, str]:
    start = f"{month}-01"
    end = (datetime.strptime(start, "%Y-%m-%d").date().replace(day=28) + timedelta(days=4)).replace(day=1).isoformat()
    return start, end


def init_db() -> None:
    db = connect_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            balance REAL NOT NULL DEFAULT 0,
            color TEXT NOT NULL DEFAULT '#38bdf8'
        );

        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('expense', 'income')),
            color TEXT NOT NULL DEFAULT '#38bdf8'
        );

        CREATE TABLE IF NOT EXISTS members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '成员'
        );

        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            type TEXT NOT NULL CHECK(type IN ('expense', 'income', 'transfer')),
            amount REAL NOT NULL,
            category_id INTEGER,
            account_id INTEGER NOT NULL,
            to_account_id INTEGER,
            member_id INTEGER NOT NULL,
            note TEXT,
            occurred_on TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(category_id) REFERENCES categories(id),
            FOREIGN KEY(account_id) REFERENCES accounts(id),
            FOREIGN KEY(to_account_id) REFERENCES accounts(id),
            FOREIGN KEY(member_id) REFERENCES members(id)
        );

        CREATE TABLE IF NOT EXISTS budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            month TEXT NOT NULL,
            category_id INTEGER,
            amount REAL NOT NULL,
            UNIQUE(month, category_id),
            FOREIGN KEY(category_id) REFERENCES categories(id)
        );

        CREATE TABLE IF NOT EXISTS recurring_transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('expense', 'income', 'transfer')),
            amount REAL NOT NULL,
            category_id INTEGER,
            account_id INTEGER NOT NULL,
            to_account_id INTEGER,
            member_id INTEGER NOT NULL,
            day_of_month INTEGER NOT NULL DEFAULT 1,
            active INTEGER NOT NULL DEFAULT 1,
            note TEXT,
            FOREIGN KEY(category_id) REFERENCES categories(id),
            FOREIGN KEY(account_id) REFERENCES accounts(id),
            FOREIGN KEY(to_account_id) REFERENCES accounts(id),
            FOREIGN KEY(member_id) REFERENCES members(id)
        );

        CREATE TABLE IF NOT EXISTS assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            name TEXT NOT NULL,
            type TEXT NOT NULL CHECK(type IN ('asset', 'liability')),
            amount REAL NOT NULL DEFAULT 0,
            note TEXT
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            household_id INTEGER,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL,
            member_id INTEGER,
            role TEXT NOT NULL DEFAULT 'editor',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS households (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    db.execute("BEGIN IMMEDIATE")
    ensure_household_columns(db)
    ensure_column(db, "users", "enabled", "INTEGER NOT NULL DEFAULT 1")
    ensure_column(db, "users", "auth_version", "INTEGER NOT NULL DEFAULT 0")
    if "change_password" not in {r["name"] for r in db.execute("PRAGMA table_info(users)")}:
        ensure_column(db, "users", "change_password", "INTEGER NOT NULL DEFAULT 0")
        db.execute("UPDATE users SET change_password=1 WHERE role='super_admin' OR username='admin'")
    ensure_column(db, "transactions", "version", "INTEGER NOT NULL DEFAULT 1")
    ensure_column(db, "transactions", "recurring_id", "INTEGER REFERENCES recurring_transactions(id)")
    ensure_column(db, "transactions", "recurring_month", "TEXT")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS one_recurring_month
                  ON transactions(household_id,recurring_id,recurring_month) WHERE recurring_id IS NOT NULL""")
    db.execute("CREATE INDEX IF NOT EXISTS ledger_dates ON transactions(household_id,occurred_on,id)")
    db.execute("CREATE TABLE IF NOT EXISTS login_failures (source TEXT, at INTEGER)")
    db.execute("CREATE INDEX IF NOT EXISTS login_times ON login_failures(at)")
    db.execute("""CREATE TABLE IF NOT EXISTS wechat_identities (
        app_id TEXT NOT NULL, openid TEXT NOT NULL, user_id INTEGER NOT NULL,
        PRIMARY KEY (app_id, openid), UNIQUE (app_id, user_id),
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS wechat_login_requests (
        token TEXT PRIMARY KEY, provider TEXT NOT NULL, app_id TEXT NOT NULL,
        expires_at INTEGER NOT NULL, openid TEXT
    )""")
    ensure_default_household(db)

    if db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0:
        seed(db)
    ensure_common_categories(db)
    ensure_default_household(db)
    seed_default_user(db)
    install_scope_checks(db)
    family.migrate(db)
    db.commit()
    db.close()


def install_scope_checks(db):
    # Preserve existing tables and IDs. A simple FK alone cannot enforce household ownership.
    references = {
        "account_id": "accounts", "to_account_id": "accounts",
        "member_id": "members", "category_id": "categories",
    }
    for table, links in {
        "transactions": {**references, "recurring_id": "recurring_transactions"},
        "recurring_transactions": references,
        "budgets": {"category_id": "categories"},
        "users": {"member_id": "members"},
    }.items():
        invalid = ["NOT EXISTS (SELECT 1 FROM households WHERE id=NEW.household_id)"]
        for column, parent in links.items():
            invalid.append(f"""(NEW.{column} IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM {parent} WHERE id=NEW.{column} AND household_id=NEW.household_id))""")
        for action in ("INSERT", "UPDATE"):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS scope_{table}_{action}
                BEFORE {action} ON {table} WHEN {" OR ".join(invalid)}
                BEGIN SELECT RAISE(ABORT, 'invalid household reference'); END""")


def ensure_column(db: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    columns = [row["name"] for row in db.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def ensure_household_columns(db: sqlite3.Connection) -> None:
    for table in ("accounts", "categories", "members", "transactions", "budgets", "recurring_transactions", "assets", "users"):
        ensure_column(db, table, "household_id", "INTEGER")
    ensure_column(db, "users", "member_id", "INTEGER")
    ensure_column(db, "users", "role", "TEXT NOT NULL DEFAULT 'editor'")


def ensure_default_household(db: sqlite3.Connection) -> None:
    household = db.execute("SELECT id FROM households ORDER BY id LIMIT 1").fetchone()
    if not household:
        cur = db.execute(
            "INSERT INTO households (name, created_at) VALUES (?, ?)",
            ("默认家庭", datetime.now().isoformat(timespec="seconds")),
        )
        household_id = cur.lastrowid
    else:
        household_id = household["id"]
    for table in ("accounts", "categories", "members", "transactions", "budgets", "recurring_transactions", "assets", "users"):
        db.execute(f"UPDATE {table} SET household_id = ? WHERE household_id IS NULL", (household_id,))


def ensure_common_categories(db: sqlite3.Connection) -> None:
    common = [
        ("运动", "expense", "#22c55e"),
        ("通勤", "expense", "#06b6d4"),
    ]
    households = db.execute("SELECT id FROM households").fetchall()
    for household in households:
        for name, category_type, color in common:
            exists = db.execute(
                "SELECT id FROM categories WHERE household_id = ? AND name = ? AND type = ?",
                (household["id"], name, category_type),
            ).fetchone()
            if not exists:
                db.execute(
                    "INSERT INTO categories (household_id, name, type, color) VALUES (?, ?, ?, ?)",
                    (household["id"], name, category_type, color),
                )


def seed(db: sqlite3.Connection) -> None:
    db.executemany(
        "INSERT INTO accounts (name, type, balance, color) VALUES (?, ?, ?, ?)",
        [
            ("家庭银行卡", "debit", 28600, "#38bdf8"),
            ("微信钱包", "wallet", 1820, "#5eead4"),
            ("信用卡", "credit", -3260, "#818cf8"),
            ("现金", "cash", 950, "#facc15"),
        ],
    )
    db.executemany(
        "INSERT INTO members (name, role) VALUES (?, ?)",
        [("我", "管理员"), ("伴侣", "成员"), ("父母", "成员")],
    )
    db.executemany(
        "INSERT INTO categories (name, type, color) VALUES (?, ?, ?)",
        [
            ("餐饮", "expense", "#38bdf8"),
            ("交通", "expense", "#5eead4"),
            ("住房", "expense", "#818cf8"),
            ("购物", "expense", "#f472b6"),
            ("医疗", "expense", "#fb7185"),
            ("教育", "expense", "#facc15"),
            ("娱乐", "expense", "#a78bfa"),
            ("工资", "income", "#22c55e"),
            ("理财", "income", "#14b8a6"),
        ],
    )
    today = date.today()
    txs = [
        ("income", 18000, 8, 1, None, 1, "本月工资", today.replace(day=1).isoformat()),
        ("expense", 128, 1, 2, None, 1, "晚餐和水果", today.isoformat()),
        ("expense", 42, 2, 2, None, 2, "地铁通勤", (today - timedelta(days=1)).isoformat()),
        ("expense", 3200, 3, 1, None, 1, "房租", today.replace(day=3).isoformat()),
        ("expense", 680, 4, 3, None, 2, "家用品补货", (today - timedelta(days=4)).isoformat()),
        ("expense", 260, 6, 1, None, 3, "课程资料", (today - timedelta(days=6)).isoformat()),
        ("income", 420, 9, 1, None, 1, "基金分红", (today - timedelta(days=8)).isoformat()),
    ]
    db.executemany(
        """
        INSERT INTO transactions
        (type, amount, category_id, account_id, to_account_id, member_id, note, occurred_on, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [(item + (datetime.now().isoformat(timespec="seconds"),)) for item in txs],
    )
    month = today.strftime("%Y-%m")
    db.executemany(
        "INSERT INTO budgets (month, category_id, amount) VALUES (?, ?, ?)",
        [(month, None, 12000), (month, 1, 3200), (month, 4, 1800), (month, 3, 4200)],
    )
    db.executemany(
        """
        INSERT INTO recurring_transactions
        (name, type, amount, category_id, account_id, member_id, day_of_month, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            ("房租", "expense", 3200, 3, 1, 1, 3, "每月固定房租"),
            ("宽带会员", "expense", 99, 7, 3, 1, 15, "家庭订阅"),
        ],
    )
    db.executemany(
        "INSERT INTO assets (name, type, amount, note) VALUES (?, ?, ?, ?)",
        [("应急备用金", "asset", 30000, "活期和货币基金"), ("信用卡待还", "liability", 3260, "下月还款")],
    )


def seed_default_user(db: sqlite3.Connection) -> None:
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        password = os.environ.get("LEDGER_ADMIN_PASSWORD")
        if not password:
            password = secrets.token_urlsafe(18)
            if not app.testing:
                print("首次启动，请妥善保管管理员 admin 的随机密码", password, flush=True)
        if len(password) < 12:
            raise ValueError("LEDGER_ADMIN_PASSWORD 至少需要 12 个字符")
        member = db.execute("SELECT id FROM members ORDER BY id LIMIT 1").fetchone()
        household = db.execute("SELECT id FROM households ORDER BY id LIMIT 1").fetchone()
        db.execute(
            "INSERT INTO users (username, password_hash, display_name, member_id, household_id, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "admin",
                generate_password_hash(password),
                "家庭管理员",
                member["id"] if member else None,
                household["id"] if household else 1,
                "super_admin",
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
    if db.execute("SELECT COUNT(*) FROM users WHERE member_id IS NOT NULL").fetchone()[0] == 0:
        member = db.execute("SELECT id FROM members ORDER BY id LIMIT 1").fetchone()
        if member:
            db.execute("UPDATE users SET member_id = ? WHERE username = 'admin'", (member["id"],))


def seed_household_defaults(db: sqlite3.Connection, household_id: int, member_name: str) -> int:
    member_cur = db.execute(
        "INSERT INTO members (household_id, name, role) VALUES (?, ?, ?)",
        (household_id, member_name, "管理员"),
    )
    db.executemany(
        "INSERT INTO accounts (household_id, name, type, balance, color) VALUES (?, ?, ?, ?, ?)",
        [
            (household_id, "家庭银行卡", "debit", 0, "#38bdf8"),
            (household_id, "微信钱包", "wallet", 0, "#5eead4"),
            (household_id, "信用卡", "credit", 0, "#818cf8"),
            (household_id, "现金", "cash", 0, "#facc15"),
        ],
    )
    db.executemany(
        "INSERT INTO categories (household_id, name, type, color) VALUES (?, ?, ?, ?)",
        [
            (household_id, "餐饮", "expense", "#38bdf8"),
            (household_id, "通勤", "expense", "#06b6d4"),
            (household_id, "交通", "expense", "#5eead4"),
            (household_id, "住房", "expense", "#818cf8"),
            (household_id, "购物", "expense", "#f472b6"),
            (household_id, "医疗", "expense", "#fb7185"),
            (household_id, "教育", "expense", "#facc15"),
            (household_id, "运动", "expense", "#22c55e"),
            (household_id, "娱乐", "expense", "#a78bfa"),
            (household_id, "工资", "income", "#22c55e"),
            (household_id, "理财", "income", "#14b8a6"),
        ],
    )
    return int(member_cur.lastrowid)


def current_household_id() -> int:
    return int(session["household_id"])


def current_role() -> str:
    return session.get("role") or "viewer"


def view_owner():
    """The view filters a shared household, never the logged-in user's permissions."""
    if current_role() != "personal" and session.get("ledger_view") == "personal":
        return session["user_id"]
    return None


def is_super_admin() -> bool:
    return current_role() == "super_admin"


def is_household_admin() -> bool:
    return current_role() == "household_admin"


def can_write_data() -> bool:
    return current_role() in {"personal", "household_admin", "editor"}


def forbidden(message: str = "forbidden"):
    return jsonify({"error": message}), 403


def valid_chinese_name(value: str) -> bool:
    return bool(CHINESE_NAME_RE.fullmatch(value or ""))


def valid_english_username(value: str) -> bool:
    return bool(ENGLISH_USERNAME_RE.fullmatch(value or ""))


def set_login_session(user: dict) -> None:
    invitation = session.get("invite")
    keep_view = session.get("user_id") == user["id"] and session.get("household_id") == user["household_id"]
    selected = session.get("ledger_view", "family") if keep_view else "family"
    session.clear()
    if invitation:
        session["invite"] = invitation
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    session["display_name"] = user["display_name"]
    session["member_id"] = user["member_id"]
    session["household_id"] = user["household_id"]
    session["auth_version"] = user["auth_version"]
    session["csrf"] = secrets.token_urlsafe(32)
    session["role"] = user["role"]
    session["ledger_view"] = "personal" if user["role"] == "personal" else selected
    session["last_active_at"] = datetime.now().isoformat(timespec="seconds")


def session_expired() -> bool:
    last_active_at = session.get("last_active_at")
    if not last_active_at:
        return True
    try:
        last_active = datetime.fromisoformat(last_active_at)
    except (ValueError, TypeError):
        return True
    return datetime.now() - last_active > timedelta(seconds=IDLE_TIMEOUT_SECONDS)


def session_timeout_response() -> Response:
    # Anonymous requests can arrive while the browser is loading a login form.
    # Only discard an authenticated session that has expired or been revoked.
    if session.get("user_id"):
        invite = session.get("invite")
        session.clear()
        if invite:
            session["invite"] = invite
    if request.path.startswith("/api/"):
        return jsonify({"error": "session expired"}), 401
    return redirect(url_for("adminlogin" if request.path.startswith("/admin") else "login"))


def is_open_endpoint() -> bool:
    return request.endpoint in {"family.invitation", "family.register_wechat", "family.recover", "login", "adminlogin", "api_login", "wechat_start", "wechat_callback", "captcha", "favicon", "static"}


@app.context_processor
def csrf_context():
    return {"csrf_token": session.setdefault("csrf", secrets.token_urlsafe(32))}


def check_csrf():
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return None
    if request.endpoint == "api_login":
        # Strict JSON login, no cross-origin browser access.
        if request.headers.get("Origin", request.host_url.rstrip("/")) != request.host_url.rstrip("/"):
            return forbidden()
        return None
    token = request.headers.get("X-CSRF-Token") if request.path.startswith("/api/") else request.form.get("_csrf")
    if not token or not secrets.compare_digest(token.encode(), session.get("csrf", "").encode()):
        g.log_error = "invalid_csrf"
        if request.endpoint in {"login", "adminlogin"}:
            return redirect(url_for(request.endpoint, expired=1), code=303)
        if request.endpoint == "wechat_start":
            return redirect(url_for("login", method="wechat", wechat_error="expired"), code=303)
        return forbidden("页面已失效，请刷新后重试")
    return None


@app.before_request
def require_login():
    if request.endpoint is None:
        return None
    if is_open_endpoint():
        return check_csrf()
    if not session.get("user_id") or session_expired():
        return session_timeout_response()
    preview = request.endpoint == "import_transactions" and request.args.get("preview") == "1"
    if request.method in {"POST", "PATCH", "DELETE"} and not preview:
        get_db().execute("BEGIN IMMEDIATE")
    user = one("""SELECT u.id,u.username,u.display_name,u.member_id,u.household_id,u.role,u.auth_version
                  FROM users u JOIN households h ON h.id=u.household_id
                  JOIN members m ON m.id=u.member_id AND m.household_id=u.household_id
                  WHERE u.id=? AND u.enabled=1 AND u.change_password=0""", (session["user_id"],))
    if not user or user["auth_version"] != session.get("auth_version", 0):
        return session_timeout_response()
    if user["role"] == "super_admin":
        if request.endpoint not in {"admin", "admin_bootstrap", "adminlogout", "logout", "api_logout",
                                     "households", "manage_admin_account", "delete_household", "mobile"}:
            return forbidden()
    else:
        membership = family.current_family(user["id"])
        if user["role"] == "personal":
            if membership or family.history_id(user["id"]) != user["household_id"]:
                return session_timeout_response()
        elif not membership or any(user[k] != membership[k] for k in ("household_id", "role", "member_id")):
            return session_timeout_response()
        # A stale personal form must never post its contents into the family.
        if session.get("household_id") != user["household_id"]:
            return session_timeout_response()
    for key in ("username", "display_name", "member_id", "household_id", "role"):
        if session.get(key) != user[key]:
            session[key] = user[key]
    if not (request.endpoint == "admin_bootstrap" and request.args.get("background") == "1"):
        session["last_active_at"] = datetime.now().isoformat(timespec="seconds")
    if request.endpoint in {"budgets", "accounts", "categories", "update_category_color", "recurring",
                            "generate_recurring", "assets", "export_transactions", "import_transactions", "import_template"}:
        if current_role() not in {"personal", "household_admin"}:
            return forbidden()
    return check_csrf()


def make_captcha_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(4))


def apply_account_effect(db, tx_type, amount, account_id, to_account_id=None):
    # Keep the existing SQLite schema readable, but do arithmetic in whole cents.
    cents = round(amount * 100)

    def change(account, delta):
        result = db.execute("""UPDATE accounts
            SET balance = (CAST(ROUND(balance*100) AS INTEGER) + ?) / 100.0
            WHERE id=? AND household_id=?""", (delta, account, current_household_id()))
        if result.rowcount != 1:
            raise InvalidInput("找不到对应账户")

    change(account_id, cents if tx_type == "income" else -cents)
    if tx_type == "transfer":
        change(to_account_id, cents)


def reverse_account_effect(db, tx_type, amount, account_id, to_account_id=None):
    apply_account_effect(db, tx_type, -amount, account_id, to_account_id)


def owned_id(table, value, label, category_type=None):
    key = integer(value, label)
    row = one(f"SELECT * FROM {table} WHERE id=? AND household_id=?", (key, current_household_id()))
    if not row or (category_type and row["type"] != category_type):
        raise InvalidInput(f"{label}不存在或类型不匹配")
    return key


def transaction_values(data, *, historical=False):
    kind = data.get("type", "expense")
    if kind not in ("expense", "income", "transfer"):
        raise InvalidInput("交易类型无效")
    source = owned_id("accounts", data.get("account_id"), "账户")
    member = session["member_id"]
    if integer(data.get("member_id", member), "成员") != member:
        raise InvalidInput("只能为当前登录账号记账")
    target = category = None
    if kind == "transfer":
        target = owned_id("accounts", data.get("to_account_id"), "转入账户")
        if source == target:
            raise InvalidInput("转出和转入账户不能相同")
    elif data.get("category_id") not in ("", None):
        category = owned_id("categories", data["category_id"], "分类", kind)
    if one("SELECT id FROM members WHERE id=? AND retired=1", (member,)):
        raise InvalidInput("该成员已退出家庭")
    if view_owner() is not None:
        if "visible_account_ids" not in g:
            g.visible_account_ids = {account["id"] for account in visible_accounts()}
        allowed = g.visible_account_ids
        if source not in allowed or (target and target not in allowed):
            raise InvalidInput("请选择当前视图中的资金账户")
    for key in (source, target):
        if key and bool(one("SELECT historical FROM accounts WHERE id=?", (key,))["historical"]) != historical:
            raise InvalidInput("历史模式仅适用于历史账户，日常记账请使用普通账户")
    return dict(affects_balance=int(not historical), creator_id=session["user_id"],
                portable_by=session["user_id"] if kind != "transfer" else None,
                household_id=current_household_id(), type=kind, amount=money(data.get("amount")),
                category_id=category, account_id=source, to_account_id=target, member_id=member,
                note=text_value(data.get("note") or "", "备注", optional=True, limit=4000),
                occurred_on=day_value(data.get("occurred_on", date.today().isoformat())))


def insert_transaction(data, recurring_id=None, recurring_month=None):
    return write_transaction(transaction_values(data), recurring_id, recurring_month)


def write_transaction(tx, recurring_id=None, recurring_month=None):
    db = get_db()
    cur = db.execute("""INSERT INTO transactions
        (household_id,type,amount,category_id,account_id,to_account_id,member_id,note,occurred_on,
         created_at,recurring_id,recurring_month,creator_id,portable_by,affects_balance,owner_id)
        VALUES (:household_id,:type,:amount,:category_id,:account_id,:to_account_id,:member_id,:note,
                :occurred_on,:created_at,:recurring_id,:recurring_month,:creator_id,:portable_by,:affects_balance,:creator_id)""",
        dict(tx, created_at=datetime.now().isoformat(timespec="seconds"),
             recurring_id=recurring_id, recurring_month=recurring_month))
    if tx["affects_balance"]:
        apply_account_effect(db, tx["type"], tx["amount"], tx["account_id"], tx["to_account_id"])
    return cur.lastrowid


def transaction_select(where: str = "", params: tuple = (), limit: int = -1) -> list[dict]:
    owner = view_owner()
    sql = f"""
        SELECT t.*, c.name AS category_name, c.color AS category_color,
               a.name AS account_name, ta.name AS to_account_name, m.name AS member_name
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id AND c.household_id = t.household_id
        JOIN accounts a ON a.id = t.account_id AND a.household_id = t.household_id
        LEFT JOIN accounts ta ON ta.id = t.to_account_id AND ta.household_id = t.household_id
        JOIN members m ON m.id = t.member_id AND m.household_id = t.household_id
        WHERE t.household_id = ? AND (? IS NULL OR t.owner_id=?)
        {where}
        ORDER BY t.occurred_on DESC, t.id DESC
        LIMIT ?
    """
    result = rows(sql, (current_household_id(), owner, owner) + params + (limit,))
    for item in result:
        item.pop("origin", None)
        item["portable"] = item.pop("portable_by") == session["user_id"]
    return result


def captcha_digest(code):
    return hmac.digest(app.secret_key.encode(), code.encode(), "sha256").hex()


def authenticate(username, password):
    now = int(time.time())
    source = request.remote_addr or "local"
    db = get_db()
    db.execute("DELETE FROM login_failures WHERE at < ?", (now - 300,))
    failures = one("SELECT COUNT(*) AS n FROM login_failures WHERE source=?", (source,))
    if failures["n"] >= 12:
        db.commit()
        return None, 429
    user = one("SELECT * FROM users WHERE username=? AND enabled=1", (username,))
    if not user or not user["password_hash"] or not check_password_hash(user["password_hash"], password):
        db.execute("INSERT INTO login_failures VALUES (?,?)", (source, now))
        db.commit()
        return None, 401
    db.commit()
    return user, 200


WECHAT_LOGIN_ERRORS = {
    "expired": "微信授权已失效，请重新发起登录。",
    "cancelled": "微信授权已取消，请重新尝试。",
    "unavailable": "当前环境尚未配置可用的微信登录。",
    "browser": "请在微信内打开此页面进行授权，或使用账号登录。",
    "failed": "微信授权失败，请稍后重试。",
    "disabled": "该微信关联的家庭账号目前不可用，请联系家庭管理员。",
}


def wechat_provider(kind=None):
    callback = app.config["WECHAT_CALLBACK_URL"].strip()
    try:
        target = urlsplit(callback)
    except ValueError:
        return None
    if (target.scheme != "https" or not target.hostname or target.username or target.password
            or target.path != "/login/wechat/callback" or target.query or target.fragment):
        return None
    providers = {
        "web": ("WECHAT_APP_ID", "WECHAT_APP_SECRET", "snsapi_login", "https://open.weixin.qq.com/connect/qrconnect"),
        "oa": ("WECHAT_OA_APP_ID", "WECHAT_OA_APP_SECRET", "snsapi_base", "https://open.weixin.qq.com/connect/oauth2/authorize"),
    }
    if kind is None:
        if "micromessenger" in request.user_agent.string.lower() and wechat_provider("oa"):
            kind = "oa"
        else:
            kind = "web"
    if kind not in providers:
        return None
    id_key, secret_key, scope, endpoint = providers[kind]
    app_id, app_secret = app.config[id_key].strip(), app.config[secret_key].strip()
    if not app_id or not app_secret:
        return None
    return dict(kind=kind, app_id=app_id, secret=app_secret, callback=callback, scope=scope, endpoint=endpoint)


def pending_wechat_binding():
    token = session.get("wechat_bind_token")
    if not token:
        return None
    grant = one("SELECT * FROM wechat_login_requests WHERE token=? AND openid IS NOT NULL AND expires_at>?",
                (token, int(time.time())))
    if not grant:
        return None
    provider = wechat_provider(grant["provider"])
    return grant if provider and provider["app_id"] == grant["app_id"] else None


def wechat_login_user(user_id):
    return one("""SELECT u.* FROM users u JOIN households h ON h.id=u.household_id
                  JOIN members m ON m.id=u.member_id AND m.household_id=u.household_id
                  WHERE u.id=? AND u.enabled=1 AND u.change_password=0
                  AND u.role IN ('household_admin','editor','viewer','personal')""", (user_id,))


def exchange_wechat_code(provider, code):
    query = urlencode({"appid": provider["app_id"], "secret": provider["secret"], "code": code,
                       "grant_type": "authorization_code"})
    try:
        with urlopen("https://api.weixin.qq.com/sns/oauth2/access_token?" + query, timeout=10) as response:
            body = json.loads(response.read(65536))
    except (OSError, ValueError, HTTPException):
        return None
    if not isinstance(body, dict) or body.get("errcode") or not body.get("access_token"):
        return None
    openid = body.get("openid")
    return openid if isinstance(openid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", openid) else None


def bind_wechat_account(user):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    grant = pending_wechat_binding()
    current = wechat_login_user(user["id"])
    if not grant or not current or current["auth_version"] != user["auth_version"]:
        db.rollback()
        return "微信授权或账号状态已变化，请重新登录。"
    existing = one("SELECT user_id FROM wechat_identities WHERE app_id=? AND openid=?", (grant["app_id"], grant["openid"]))
    other = one("SELECT openid FROM wechat_identities WHERE app_id=? AND user_id=?", (grant["app_id"], user["id"]))
    if existing and existing["user_id"] != user["id"]:
        db.rollback()
        return "该微信已关联其他账号，请使用原账号登录。"
    if other and other["openid"] != grant["openid"]:
        db.rollback()
        return "该家庭账号已关联另一个微信，请先在我的账号中解除绑定。"
    if not existing:
        db.execute("INSERT INTO wechat_identities(app_id,openid,user_id) VALUES(?,?,?)",
                   (grant["app_id"], grant["openid"], user["id"]))
    db.execute("DELETE FROM wechat_login_requests WHERE token=?", (grant["token"],))
    db.commit()
    return ""


def render_family_login(error="", method="account", change=False, *, show_recovery=False):
    if error and request.method == "POST" and not change and not g.get("log_error"):
        g.log_error = "account_form_failed"
    provider = wechat_provider()
    binding = pending_wechat_binding() if method == "wechat" else None
    return render_template("login.html", error=error, change=change, login_method=method, wechat_binding=bool(binding),
                           show_recovery=show_recovery, wechat_mode=provider["kind"] if provider else "",
                           wechat_requires_app=not provider and bool(wechat_provider("oa")))


def login_form(admin_page):
    error = ""
    change = False
    show_recovery = False
    bind_requested = not admin_page and request.method == "POST" and request.form.get("bind_wechat") == "1"
    method = "wechat" if not admin_page and (request.args.get("method") == "wechat" or bind_requested) else "account"
    if request.method == "GET" and request.args.get("expired") == "1":
        error = "登录页已更新，请重新输入账号、密码和验证码。"
    if not admin_page and request.method == "GET" and method == "wechat":
        error = WECHAT_LOGIN_ERRORS.get(request.args.get("wechat_error"), error)
    if bind_requested and not pending_wechat_binding():
        return render_family_login(WECHAT_LOGIN_ERRORS["expired"], "wechat")
    if request.method == "POST":
        code = request.form.get("captcha", "").strip().upper()
        expected = session.pop("captcha_digest", "")
        if time.time() > session.pop("captcha_expiry", 0) or not hmac.compare_digest(captcha_digest(code), expected):
            g.log_error = "invalid_captcha"
            error = "验证码不正确或已过期，请重新输入。"
        else:
            password = request.form.get("password", "")
            user, status = authenticate(request.form.get("username", "").strip(), password)
            if status == 429:
                g.log_error = "login_rate_limited"
                error = "登录尝试过多，请五分钟后再试。"
            elif not user or (not admin_page and user["role"] == "super_admin"):
                g.log_error = "invalid_credentials"
                show_recovery = status == 401 and method == "account"
                error = "用户名或密码不正确，或账号已停用。"
            elif admin_page and user["role"] != "super_admin":
                return redirect(url_for("login"))
            else:
                if bind_requested and user["change_password"]:
                    error = "请先使用账号登录并完成密码更新。"
                elif user["change_password"] or user["activation"]:
                    replacement = request.form.get("new_password", "")
                    if admin_page and request.remote_addr not in ("127.0.0.1", "::1"):
                        return forbidden("升级后请先从服务器本机登录并修改管理员密码")
                    if (not 12 <= len(replacement.strip()) <= 128 or len(replacement) > 128
                            or replacement == password or replacement != request.form.get("confirm_password")):
                        change = True
                        error = "升级后请再次输入原密码，并设置不同的 12 至 128 位新密码。两次新密码须一致。" if admin_page else "首次登录请再次输入临时密码，并设置不同的 12 至 128 位新密码。"
                    else:
                        db = get_db()
                        updated = db.execute("""UPDATE users SET password_hash=?, change_password=0,activation=0,
                                                auth_version=auth_version+1 WHERE id=? AND auth_version=?""",
                                             (generate_password_hash(replacement), user["id"], user["auth_version"]))
                        db.commit()
                        if not updated.rowcount:
                            return redirect(url_for(request.endpoint))
                        user["auth_version"] += 1
                if not error and bind_requested:
                    error = bind_wechat_account(user)
                if not error:
                    set_login_session(user)
                    return redirect(url_for("admin" if admin_page else "mobile"))
    if admin_page:
        return render_template("admin_login.html", error=error, change=change)
    return render_family_login(error, method, change, show_recovery=show_recovery)


@app.route("/login", methods=["GET", "POST"])
def login():
    return login_form(False)


@app.post("/login/wechat")
def wechat_start():
    provider = wechat_provider()
    if not provider:
        g.log_error = "wechat_unavailable"
        reason = "browser" if wechat_provider("oa") else "unavailable"
        return redirect(url_for("login", method="wechat", wechat_error=reason), code=303)
    token = secrets.token_hex(32)
    now = int(time.time())
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    db.execute("DELETE FROM wechat_login_requests WHERE expires_at<=?", (now,))
    for key in ("wechat_state", "wechat_bind_token"):
        if previous := session.pop(key, None):
            db.execute("DELETE FROM wechat_login_requests WHERE token=?", (previous,))
    db.execute("INSERT INTO wechat_login_requests(token,provider,app_id,expires_at) VALUES(?,?,?,?)",
               (token, provider["kind"], provider["app_id"], now + 600))
    db.commit()
    session["wechat_state"] = token
    query = urlencode({"appid": provider["app_id"], "redirect_uri": provider["callback"], "response_type": "code",
                       "scope": provider["scope"], "state": token})
    return redirect(provider["endpoint"] + "?" + query + "#wechat_redirect", code=303)


@app.get("/login/wechat/callback")
def wechat_callback():
    g.log_error = "wechat_authorization_failed"
    state = request.args.get("state", "")
    expected = session.get("wechat_state", "")
    if not re.fullmatch(r"[0-9a-f]{64}", state) or not expected or not hmac.compare_digest(state, expected):
        return redirect(url_for("login", method="wechat", wechat_error="expired"))
    session.pop("wechat_state", None)
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    attempt = one("SELECT * FROM wechat_login_requests WHERE token=? AND openid IS NULL AND expires_at>?",
                  (state, int(time.time())))
    db.execute("DELETE FROM wechat_login_requests WHERE token=?", (state,))
    db.commit()
    provider = wechat_provider(attempt["provider"]) if attempt else None
    if not provider or provider["app_id"] != attempt["app_id"]:
        return redirect(url_for("login", method="wechat", wechat_error="expired"))
    code = request.args.get("code", "")
    if not code or len(code) > 256:
        return redirect(url_for("login", method="wechat", wechat_error="cancelled"))
    openid = exchange_wechat_code(provider, code)
    if not openid:
        return redirect(url_for("login", method="wechat", wechat_error="failed"))
    db.execute("BEGIN IMMEDIATE")
    identity = one("SELECT user_id FROM wechat_identities WHERE app_id=? AND openid=?", (provider["app_id"], openid))
    if identity:
        user = wechat_login_user(identity["user_id"])
        db.commit()
        if not user:
            return redirect(url_for("login", method="wechat", wechat_error="disabled"))
        set_login_session(user)
        session["wechat_verified"] = int(time.time())
        g.pop("log_error")
        return redirect(url_for("mobile"))
    bind_token = secrets.token_hex(32)
    db.execute("INSERT INTO wechat_login_requests(token,provider,app_id,expires_at,openid) VALUES(?,?,?,?,?)",
               (bind_token, provider["kind"], provider["app_id"], int(time.time()) + 600, openid))
    db.commit()
    session["wechat_bind_token"] = bind_token
    g.pop("log_error")
    return redirect(url_for("login", method="wechat"))


@app.route("/adminlogin", methods=["GET", "POST"])
def adminlogin():
    return login_form(True)


@app.get("/favicon.ico")
def favicon():
    return Response(status=204)


@app.route("/captcha.svg")
def captcha():
    code = make_captcha_code()
    session["captcha_digest"] = captcha_digest(code)
    session["captcha_expiry"] = time.time() + 180
    noise = "".join(
        f'<circle cx="{random.randint(8, 132)}" cy="{random.randint(8, 42)}" r="{random.randint(1, 2)}" fill="rgba(29,127,184,.28)"/>'
        for _ in range(18)
    )
    chars = "".join(
        f'<text x="{18 + index * 28}" y="{random.randint(30, 36)}" transform="rotate({random.randint(-10, 10)} {18 + index * 28},30)">{char}</text>'
        for index, char in enumerate(code)
    )
    svg = f"""
    <svg xmlns="http://www.w3.org/2000/svg" width="148" height="52" viewBox="0 0 148 52">
      <rect width="148" height="52" rx="14" fill="rgba(255,255,255,.78)"/>
      <path d="M8 36 C32 8, 56 44, 82 18 S124 10, 140 34" fill="none" stroke="#38bdf8" stroke-width="2" opacity=".45"/>
      {noise}
      <g font-family="Menlo, Consolas, monospace" font-size="25" font-weight="800" fill="#0f2742">{chars}</g>
    </svg>
    """
    return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "no-store, max-age=0"})


@app.route("/api/login", methods=["POST"])
def api_login():
    data = payload()
    username = text_value(data.get("username"), "用户名")
    password = data.get("password")
    if not isinstance(password, str) or not password:
        raise InvalidInput("请输入密码")
    user, status = authenticate(username, password)
    if status == 429:
        return jsonify(error="请五分钟后再试"), 429
    if not user:
        return jsonify(error="invalid credentials"), 401
    if user["activation"]:
        return forbidden("请先在登录页设置个人密码")
    if user["role"] == "super_admin" or user["change_password"]:
        return forbidden("登录失败")
    set_login_session(user)
    return jsonify(
        {
            "id": user["id"],
            "csrf": session["csrf"],
            "username": user["username"],
            "display_name": user["display_name"],
            "role": user["role"],
        }
    )


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/adminlogout", methods=["POST"])
def adminlogout():
    session.clear()
    return redirect(url_for("adminlogin"))


@app.get("/")
@app.get("/home")
@app.get("/dashboard")
@app.get("/mobile")
def mobile():
    if is_super_admin():
        return redirect(url_for("admin"))
    family = one("SELECT name FROM households WHERE id=?", (current_household_id(),))
    return render_template("mobile.html", username=session.get("display_name"), home_day=date.today(),
                           personal_view=view_owner() is not None or current_role() == "personal",
                           household_name=family["name"],
                           initial_module="stats" if request.path == "/dashboard" else "home")


@app.get("/records")
def records_page():
    return redirect("/dashboard#records")


@app.route("/admin")
def admin():
    if not is_super_admin():
        return redirect(url_for("adminlogin"))
    return render_template("admin.html", username=session.get("display_name"))


def visible_accounts():
    hid, owner = current_household_id(), view_owner()
    accounts = rows("SELECT * FROM accounts WHERE household_id=? ORDER BY id", (hid,))
    if owner is None:
        return accounts
    # Opening funds belong only to the owner. Shared balances contribute just this user's cash flows.
    movements = rows("""
        WITH changes AS (
          SELECT account_id,owner_id,CASE type WHEN 'income' THEN 1 ELSE -1 END *
                 CAST(ROUND(amount*100) AS INTEGER) delta
          FROM transactions WHERE household_id=? AND affects_balance=1
          UNION ALL
          SELECT to_account_id,owner_id,CAST(ROUND(amount*100) AS INTEGER)
          FROM transactions WHERE household_id=? AND affects_balance=1 AND type='transfer'
        )
        SELECT account_id,SUM(delta) total,SUM(CASE WHEN owner_id=? THEN delta ELSE 0 END) mine,
               MAX(CASE WHEN owner_id=? THEN 1 ELSE 0 END) used
        FROM changes GROUP BY account_id""", (hid, hid, owner, owner))
    by_account = {row["account_id"]: row for row in movements}
    result = []
    for account in accounts:
        movement = by_account.get(account["id"], {"mine": 0, "total": 0, "used": 0})
        if account["owner_id"] not in (owner, None) and not movement["used"]:
            continue
        opening = round(account["balance"] * 100) - movement["total"] if account["owner_id"] == owner else 0
        account["balance"] = (opening + movement["mine"]) / 100
        result.append(account)
    return result


def visible_assets():
    owner = view_owner()
    return rows("""SELECT * FROM assets WHERE household_id=? AND (? IS NULL OR owner_id=?)
                   ORDER BY type,id""", (current_household_id(), owner, owner))


def visible_budgets(month):
    hid, owner = current_household_id(), view_owner()
    if owner is not None:
        return rows("""SELECT * FROM personal_budgets WHERE household_id=? AND month=? AND owner_id=?
                       ORDER BY category_id IS NOT NULL, category_id""", (hid, month, owner))
    # Explicit family limits take precedence over the sum of matching personal limits.
    return rows("""WITH limits AS (
                     SELECT id,household_id,month,category_id,amount FROM budgets WHERE household_id=? AND month=?
                   ), combined AS (
                     SELECT * FROM limits UNION ALL
                     SELECT MIN(p.id),p.household_id,p.month,p.category_id,
                            SUM(CAST(ROUND(p.amount*100) AS INTEGER))/100.0
                     FROM personal_budgets p WHERE p.household_id=? AND p.month=?
                       AND NOT EXISTS (SELECT 1 FROM limits l WHERE l.category_id IS p.category_id)
                     GROUP BY p.category_id
                   ) SELECT * FROM combined ORDER BY category_id IS NOT NULL,category_id""",
                (hid, month, hid, month))


@app.route("/api/bootstrap")
def bootstrap():
    month = month_value(request.args.get("month"))
    household_id = current_household_id()
    household = one("SELECT * FROM households WHERE id = ?", (household_id,))
    return jsonify(
        {
            "household": household,
            "accounts": visible_accounts(),
            "ledgerView": session.get("ledger_view", "family"),
            "categories": rows("SELECT * FROM categories WHERE household_id = ? ORDER BY type, id", (household_id,)),
            "members": rows("SELECT * FROM members WHERE household_id = ? ORDER BY id", (household_id,)),
            "currentUser": {
                "id": session.get("user_id"),
                "username": session.get("username"),
                "display_name": session.get("display_name"),
                "member_id": session.get("member_id"),
                "household_id": household_id,
                "role": current_role(),
                "wechat_bound": bool(one("SELECT user_id FROM wechat_identities WHERE user_id=?", (session["user_id"],))),
            },
            "users": rows(
                """
                SELECT u.id, u.username, u.display_name, u.member_id, u.role, u.enabled, m.name AS member_name, m.role AS member_role
                FROM users u
                LEFT JOIN members m ON m.id = u.member_id AND m.household_id = u.household_id
                WHERE u.household_id = ?
                ORDER BY u.id
                """
                ,
                (household_id,),
            ) if is_household_admin() else [],
            "householdAdmins": rows(
                """
                SELECT u.id, u.username, u.display_name, u.role, u.enabled, u.household_id, h.name AS household_name
                FROM users u
                JOIN households h ON h.id = u.household_id
                WHERE u.role = 'household_admin'
                ORDER BY u.id DESC
                """
            ) if is_super_admin() else [],
            "budgets": visible_budgets(month),
            "recurring": rows(
                """
                SELECT r.*, c.name AS category_name, a.name AS account_name, m.name AS member_name
                FROM recurring_transactions r
                LEFT JOIN categories c ON c.id = r.category_id AND c.household_id=r.household_id
                JOIN accounts a ON a.id = r.account_id AND a.household_id=r.household_id
                JOIN members m ON m.id = r.member_id AND m.household_id=r.household_id
                WHERE r.household_id = ? AND (? IS NULL OR r.owner_id=?)
                ORDER BY r.day_of_month, r.id
                """,
                (household_id, view_owner(), view_owner()),
            ),
            "assets": visible_assets(),
        }
    )


@app.route("/api/admin/bootstrap")
def admin_bootstrap():
    if not is_super_admin():
        return forbidden()
    users = rows("""
        SELECT u.id, u.username, u.display_name, u.role, u.enabled, u.household_id,
               u.member_id, m.name AS member_name, m.role AS member_role,
               h.name AS household_name, h.created_at
        FROM users u JOIN households h ON h.id=u.household_id
        LEFT JOIN members m ON m.id=u.member_id AND m.household_id=u.household_id
        WHERE u.role NOT IN ('super_admin','personal')
        ORDER BY h.id DESC, u.id
        """)
    return jsonify(
        {
            "currentUser": {
                "id": session.get("user_id"),
                "username": session.get("username"),
                "display_name": session.get("display_name"),
                "role": current_role(),
            },
            "householdAdmins": [user for user in users if user["role"] == "household_admin"],
            "users": users,
            "households": rows("SELECT id,name,created_at FROM households WHERE id NOT IN (SELECT household_id FROM personal_books UNION SELECT household_id FROM archived_books) ORDER BY id DESC"),
            "members": rows("SELECT id,household_id,name,role FROM members WHERE household_id NOT IN (SELECT household_id FROM personal_books UNION SELECT household_id FROM archived_books) ORDER BY id"),
        }
    )


def statistics_range():
    """Use a local calendar date as the anchor. SQL ranges are half-open."""
    period = request.args.get("period", "month")
    if period not in ("year", "month", "week", "day"):
        raise InvalidInput("统计周期须为年、月、周或日")
    if "date" in request.args:
        anchor = date.fromisoformat(day_value(request.args["date"]))
    elif period == "month":
        anchor = date.fromisoformat(month_value(request.args.get("month")) + "-01")
    else:
        anchor = date.today()
    month = anchor.isoformat()[:7]
    try:
        if period == "year":
            start = date(anchor.year, 1, 1)
            end = date(anchor.year + 1, 1, 1)
        elif period == "month":
            return period, month, *month_range(month)
        elif period == "week":
            start = anchor - timedelta(days=anchor.weekday())
            end = start + timedelta(days=7)
        else:
            start, end = anchor, anchor + timedelta(days=1)
    except (ValueError, OverflowError):
        raise InvalidInput("统计日期超出支持范围") from None
    return period, month, start.isoformat(), end.isoformat()


@app.route("/api/summary")
def summary():
    period, month, start, end = statistics_range()
    household_id = current_household_id()
    owner = view_owner()
    category_totals = rows(
        """
        SELECT t.type, COALESCE(c.name, CASE WHEN t.type='transfer' THEN '转账' ELSE '未分类' END) AS category, COALESCE(c.color, '#93c5fd') AS color, SUM(CAST(ROUND(t.amount*100) AS INTEGER))/100.0 AS total
        FROM transactions t
        LEFT JOIN categories c ON c.id = t.category_id AND c.household_id=t.household_id
        WHERE t.household_id = ? AND t.occurred_on >= ? AND t.occurred_on < ?
          AND (? IS NULL OR t.owner_id=?)
        GROUP BY t.type, c.name, c.color
        ORDER BY total DESC
        """,
        (household_id, start, end, owner, owner),
    )
    member_totals = rows(
        """
        SELECT m.name, SUM(CASE WHEN t.type = 'expense' THEN CAST(ROUND(t.amount*100) AS INTEGER) ELSE 0 END)/100.0 AS expense
        FROM members m
        LEFT JOIN transactions t ON t.member_id = m.id AND t.household_id = ? AND t.occurred_on >= ? AND t.occurred_on < ?
            AND (? IS NULL OR t.owner_id=?)
        WHERE m.household_id = ? AND (? IS NULL OR m.id=?)
        GROUP BY m.id
        ORDER BY expense DESC
        """,
        (household_id, start, end, owner, owner, household_id, owner, session["member_id"]),
    )
    income = sum(round(row["total"]*100) for row in category_totals if row["type"] == "income") / 100
    expense = sum(round(row["total"]*100) for row in category_totals if row["type"] == "expense") / 100
    budgets = visible_budgets(month) if period == "month" else []
    budget = next((row for row in budgets if row["category_id"] is None), None)
    assets = visible_assets()
    asset_total = sum(round(a["amount"] * 100) for a in assets if a["type"] == "asset") / 100
    liability_total = sum(round(a["amount"] * 100) for a in assets if a["type"] == "liability") / 100
    account_total = sum(round(a["balance"] * 100) for a in visible_accounts()) / 100
    # Balances include every posted transaction. Reverse subsequent net cash
    # flows for an estimate, since assets and liabilities have no dated history.
    later_cents = one("""
        SELECT COALESCE(SUM(CASE type WHEN 'income' THEN 1 WHEN 'expense' THEN -1 ELSE 0 END
                            * CAST(ROUND(amount*100) AS INTEGER)), 0) AS net
        FROM transactions WHERE household_id=? AND affects_balance=1 AND occurred_on>=?
          AND (? IS NULL OR owner_id=?)
    """, (household_id, end, owner, owner))["net"]
    worth = round(account_total + asset_total - liability_total, 2)
    return jsonify(
        {
            "month": month,
            "period": period,
            "start": start,
            "end": (date.fromisoformat(end) - timedelta(days=1)).isoformat(),
            "income": income,
            "expense": expense,
            "net": round(income - expense, 2),
            "budget": budget["amount"] if budget else 0,
            "categoryTotals": category_totals,
            "memberTotals": member_totals,
            "recent": transaction_select("AND t.occurred_on>=? AND t.occurred_on<?", (start, end), limit=8),
            "trend": rows(
                """
                SELECT occurred_on, type, SUM(CAST(ROUND(amount*100) AS INTEGER))/100.0 AS total
                FROM transactions
                WHERE household_id = ? AND occurred_on >= ? AND occurred_on < ?
                  AND (? IS NULL OR owner_id=?)
                GROUP BY occurred_on, type
                ORDER BY occurred_on
                """,
                (household_id, start, end, owner, owner),
            ),
            "netWorth": worth,
            "periodNetWorth": (round(worth * 100) - later_cents) / 100,
            "assetTotal": asset_total,
            "liabilityTotal": liability_total,
        }
    )


@app.route("/api/transactions", methods=["GET", "POST"])
def transactions():
    if request.method == "POST":
        if not can_write_data():
            return forbidden()
        key = insert_transaction(payload())
        get_db().commit()
        return jsonify(id=key), 201

    clauses = []
    params: list = []
    if "period" in request.args:
        _, _, start, end = statistics_range()
        clauses.append("t.occurred_on >= ? AND t.occurred_on < ?")
        params.extend((start, end))
    for key, column in [("type", "t.type"), ("category_id", "t.category_id"), ("account_id", "t.account_id"), ("member_id", "t.member_id")]:
        value = request.args.get(key)
        if value:
            if key == "account_id":
                clauses.append("(t.account_id = ? OR t.to_account_id = ?)")
                params.extend([value, value])
            else:
                clauses.append(f"{column} = ?")
                params.append(value)
    if request.args.get("start"):
        clauses.append("t.occurred_on >= ?")
        params.append(day_value(request.args["start"]))
    if request.args.get("end"):
        clauses.append("t.occurred_on <= ?")
        params.append(day_value(request.args["end"]))
    if request.args.get("q"):
        clauses.append("(t.note LIKE ? OR c.name LIKE ? OR a.name LIKE ? OR ta.name LIKE ? OR m.name LIKE ?)")
        keyword = f"%{request.args['q']}%"
        params.extend([keyword] * 5)
    where = f"AND {' AND '.join(clauses)}" if clauses else ""
    return jsonify(transaction_select(where, tuple(params)))


@app.route("/api/transactions/<int:transaction_id>", methods=["PATCH", "DELETE"])
def update_transaction(transaction_id: int):
    if not can_write_data():
        return forbidden()
    db = get_db()
    household_id = current_household_id()
    existing = db.execute(
        "SELECT * FROM transactions WHERE id = ? AND household_id = ?",
        (transaction_id, household_id),
    ).fetchone()
    if not existing:
        return jsonify({"error": "not found"}), 404

    if existing["owner_id"] != session["user_id"] or existing["member_id"] != session["member_id"]:
        return forbidden("只能操作本人流水")
    if current_role() == "editor" and existing["creator_id"] != session["user_id"]:
        return forbidden("只能修改自己录入的流水")
    if not existing["affects_balance"]:
        if request.method == "PATCH" or existing["batch_id"]:
            return jsonify(error="历史流水请通过合并回执冲销"), 409
        db.execute("DELETE FROM transactions WHERE id=? AND household_id=?", (transaction_id, household_id))
        db.commit()
        return jsonify(ok=True)
    data = payload() if request.method == "PATCH" else {}
    version = integer(data.get("version", request.args.get("version", existing["version"])), "版本")
    if version != existing["version"]:
        return jsonify(error="流水已更新，请刷新后重新编辑"), 409
    tx = transaction_values(dict(existing) | data) if request.method == "PATCH" else None

    reverse_account_effect(db, existing["type"], existing["amount"], existing["account_id"], existing["to_account_id"])
    if tx is None:
        result = db.execute("DELETE FROM transactions WHERE id=? AND household_id=? AND version=?",
                            (transaction_id, household_id, version))
    else:
        result = db.execute("""UPDATE transactions SET type=:type,amount=:amount,category_id=:category_id,
            account_id=:account_id,to_account_id=:to_account_id,member_id=:member_id,note=:note,
            occurred_on=:occurred_on,version=version+1,
            portable_by=CASE WHEN :type='transfer' THEN NULL
                             WHEN type='transfer' AND creator_id=:creator_id THEN :portable_by
                             ELSE portable_by END
            WHERE id=:id AND household_id=:household_id AND version=:version""",
            dict(tx, id=transaction_id, version=version))
    if result.rowcount != 1:
        db.rollback()
        return jsonify(error="流水已更新，请刷新后重新编辑"), 409
    if tx:
        apply_account_effect(db, tx["type"], tx["amount"], tx["account_id"], tx["to_account_id"])
    db.commit()
    return jsonify(ok=True)


@app.route("/api/text-transactions", methods=["POST"])
def create_text_transaction():
    if not can_write_data():
        return forbidden()
    data = payload()
    original = text_value(data.get("text"), "记账内容", limit=500)
    matches = list(re.finditer(r"(?:[￥¥]\s*)?(-?\d+(?:\.\d+)?)(?:\s*(?:元|块|rmb))?", original, re.I))
    marked = [x for x in matches if x.group(0) != x.group(1)]
    if not matches:
        raise InvalidInput("missing amount")
    if len(marked or matches) != 1:
        raise InvalidInput("有多个数字，请用元标明唯一的交易金额")
    amount_match = (marked or matches)[0]
    amount = money(amount_match.group(1))

    household_id = current_household_id()
    db = get_db()
    income_words = ("工资", "薪水", "薪资", "奖金", "收入", "到账", "入账", "收款", "进账", "回款", "利息", "分红", "收益")
    transfer_words = ("转账", "转给", "划转", "转入", "转出", "互转")
    tx_type = "transfer" if any(word in original for word in transfer_words) else "income" if any(word in original for word in income_words) else "expense"

    account_specs = [
        ("支付宝", "wallet"), ("微信", "wallet"), ("信用卡", "credit"),
        ("银行卡", "debit"), ("储蓄卡", "debit"), ("现金", "cash"),
    ]
    existing = [account for account in visible_accounts() if not account["historical"]]
    aliases = {"储蓄卡": "银行卡"}
    spec = dict(account_specs)
    names = set(spec) | {a["name"] for a in existing if a["name"]}
    pattern = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    account_tokens = list(dict.fromkeys(re.findall(pattern, original)))

    def get_or_create_account(token):
        name = aliases.get(token, token)
        matches = [a for a in existing if a["name"] == token] or [a for a in existing if name in a["name"]]
        if len(matches) > 1:
            raise InvalidInput("匹配到多个账户，请写出完整的账户名称")
        if matches:
            return matches[0]
        if current_role() == "editor":
            raise InvalidInput("请使用家庭已有账户")
        cur = db.execute("INSERT INTO accounts (household_id,name,type) VALUES (?,?,?)",
                         (household_id, name, spec[token]))
        return {"id": cur.lastrowid, "name": name}

    if tx_type == "transfer" and len(account_tokens) != 2:
        raise InvalidInput("请按顺序写出转出和转入账户")
    if tx_type != "transfer" and len(account_tokens) > 1:
        raise InvalidInput("请指定一个付款或收款账户")
    account = get_or_create_account(account_tokens[0]) if account_tokens else (existing[0] if existing else None)
    if not account:
        raise InvalidInput("请先创建账户")
    to_account = get_or_create_account(account_tokens[1]) if tx_type == "transfer" else None

    category_groups = [
        ("餐饮", ("早饭", "早餐", "午饭", "午餐", "晚饭", "晚餐", "吃饭", "外卖", "奶茶", "咖啡", "水果", "买菜", "包子", "面包", "食堂")),
        ("交通", ("地铁", "公交", "通勤", "单车", "打车", "滴滴", "出租", "停车", "油费", "加油", "高铁", "机票", "车票")),
        ("运动", ("打球", "篮球", "足球", "羽毛球", "游泳", "健身", "跑步", "瑜伽")),
        ("住房", ("房租", "物业", "水费", "电费", "燃气", "宽带", "维修")),
        ("购物", ("购物", "淘宝", "京东", "拼多多", "超市", "衣服", "鞋", "日用品", "家电", "数码")),
        ("医疗", ("医院", "药", "挂号", "体检", "门诊", "牙", "医疗")),
        ("教育", ("学费", "课程", "培训", "书", "考试", "文具", "教育")),
        ("娱乐", ("电影", "游戏", "旅游", "会员", "演唱会", "KTV", "ktv")),
        ("理财", ("理财", "利息", "分红", "基金", "股票", "收益")),
        ("工资", income_words),
    ]
    category_name = "转账" if tx_type == "transfer" else "其他收入" if tx_type == "income" else "其他支出"
    existing_categories = [] if tx_type == "transfer" else db.execute(
        "SELECT * FROM categories WHERE household_id = ? AND type = ? ORDER BY LENGTH(name) DESC",
        (household_id, tx_type),
    ).fetchall()
    direct_category = next((item for item in existing_categories if item["name"] in original), None)
    if direct_category:
        category_name = direct_category["name"]
    else:
        for name, keywords in category_groups:
            if (name in ("工资", "理财")) != (tx_type == "income"):
                continue
            token = next((keyword for keyword in keywords if keyword in original), "")
            if token:
                category_name = name
                break
    category = None if tx_type == "transfer" else db.execute(
        "SELECT * FROM categories WHERE household_id = ? AND name = ? AND type = ?",
        (household_id, category_name, tx_type),
    ).fetchone()
    if tx_type != "transfer" and not category and current_role() != "editor":
        color = "#22c55e" if tx_type == "income" else "#38bdf8"
        cur = db.execute(
            "INSERT INTO categories (household_id, name, type, color) VALUES (?, ?, ?, ?)",
            (household_id, category_name, tx_type, color),
        )
        category = db.execute("SELECT * FROM categories WHERE id = ?", (cur.lastrowid,)).fetchone()

    member_id = session["member_id"]
    if integer(data.get("member_id", member_id), "成员") != member_id:
        raise InvalidInput("只能为当前登录账号记账")

    note = original[:amount_match.start()] + original[amount_match.end():]
    for token in account_tokens:
        note = note.replace(token, "", 1)
    note = re.sub(r"^[\s,，。；;、:：-]+|[\s,，。；;、:：-]+$", "", note)
    note = note or category_name
    occurred_on = day_value(data.get("occurred_on", date.today().isoformat()))
    key = insert_transaction(dict(type=tx_type, amount=amount, category_id=category["id"] if category else None,
                                  account_id=account["id"], to_account_id=to_account["id"] if to_account else None,
                                  member_id=member_id, note=note, occurred_on=occurred_on))
    db.commit()
    return jsonify({
        "id": key,
        "type": tx_type,
        "amount": amount,
        "account": account["name"],
        "category": category["name"] if category else "转账",
        "toAccount": to_account["name"] if to_account else None,
        "note": note,
        "occurred_on": occurred_on,
    }), 201


@app.route("/api/budgets", methods=["POST"])
def budgets():
    if not can_write_data():
        return forbidden()
    data = payload()
    household_id = current_household_id()
    month = month_value(data.get("month"))
    category_id = data.get("category_id") or None
    amount = money(data.get("amount"))
    if category_id is not None:
        category_id = owned_id("categories", category_id, "预算分类", "expense")
    db = get_db()
    if view_owner() is not None:
        db.execute("""INSERT INTO personal_budgets(household_id,owner_id,month,category_id,amount)
                      VALUES(?,?,?,?,?) ON CONFLICT DO UPDATE SET amount=excluded.amount""",
                   (household_id, view_owner(), month, category_id, amount))
    elif category_id is None:
        existing = db.execute("SELECT id FROM budgets WHERE household_id = ? AND month = ? AND category_id IS NULL", (household_id, month)).fetchone()
        if existing:
            db.execute("UPDATE budgets SET amount = ? WHERE id = ?", (amount, existing["id"]))
        else:
            db.execute("INSERT INTO budgets (household_id, month, category_id, amount) VALUES (?, ?, NULL, ?)", (household_id, month, amount))
    else:
        existing = db.execute("SELECT id FROM budgets WHERE household_id = ? AND month = ? AND category_id = ?", (household_id, month, category_id)).fetchone()
        if existing:
            db.execute("UPDATE budgets SET amount = ? WHERE id = ?", (amount, existing["id"]))
        else:
            db.execute("INSERT INTO budgets (household_id, month, category_id, amount) VALUES (?, ?, ?, ?)", (household_id, month, category_id, amount))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/accounts", methods=["POST"])
def accounts():
    if not can_write_data():
        return forbidden()
    data = payload()
    if data.get("type", "wallet") not in ('wallet', 'debit', 'credit', 'cash'):
        raise InvalidInput("类型无效")
    cur = get_db().execute(
        "INSERT INTO accounts (household_id, name, type, balance, color, owner_id) VALUES (?, ?, ?, ?, ?, ?)",
        (current_household_id(), text_value(data.get("name"), "名称"), data.get("type", "wallet"), money(data.get("balance") or 0, signed=True), color_value(data), session["user_id"]),
    )
    get_db().commit()
    return jsonify({"id": cur.lastrowid}), 201


@app.route("/api/categories", methods=["POST"])
def categories():
    if not can_write_data():
        return forbidden()
    data = payload()
    if data.get("type", "expense") not in ('income', 'expense'):
        raise InvalidInput("类型无效")
    cur = get_db().execute(
        "INSERT INTO categories (household_id, name, type, color) VALUES (?, ?, ?, ?)",
        (current_household_id(), text_value(data.get("name"), "名称"), data.get("type", "expense"), color_value(data)),
    )
    get_db().commit()
    return jsonify({"id": cur.lastrowid}), 201


@app.patch("/api/categories/<int:category_id>")
def update_category_color(category_id):
    if not can_write_data():
        return forbidden()
    data = payload()
    if "color" not in data:
        raise InvalidInput("请选择分类颜色")
    color = color_value(data)
    db = get_db()
    updated = db.execute("UPDATE categories SET color=? WHERE id=? AND household_id=?",
                         (color, category_id, current_household_id()))
    if not updated.rowcount:
        return jsonify(error="分类不存在"), 404
    db.commit()
    return jsonify(ok=True, color=color)


@app.route("/api/members", methods=["POST"])
def members():
    if not is_household_admin():
        return forbidden()
    return create_household_member(current_household_id(), payload())


def create_household_member(household_id, data):
    if data.get("role", "成员") not in ('管理员', '成员', '只读'):
        raise InvalidInput("类型无效")
    cur = get_db().execute(
        "INSERT INTO members (household_id, name, role) VALUES (?, ?, ?)",
        (household_id, text_value(data.get("name"), "名称"), data.get("role", "成员")),
    )
    get_db().commit()
    return jsonify({"id": cur.lastrowid}), 201


@app.route("/api/members/<int:member_id>", methods=["DELETE"])
def delete_member(member_id: int):
    if not is_household_admin():
        return forbidden()
    household_id = current_household_id()
    db = get_db()
    member = db.execute("SELECT id FROM members WHERE id = ? AND household_id = ?", (member_id, household_id)).fetchone()
    if not member:
        return jsonify({"error": "not found"}), 404
    if session["member_id"] == member_id or one(
        "SELECT id FROM users WHERE member_id=? AND household_id=?", (member_id, household_id)
    ) or one("SELECT id FROM recurring_transactions WHERE member_id=? AND household_id=?", (member_id, household_id)):
        return jsonify(error="请先处理成员关联的登录账号或周期账单"), 409
    usage = db.execute("SELECT COUNT(*) AS total FROM transactions WHERE member_id = ? AND household_id = ?", (member_id, household_id)).fetchone()["total"]
    if usage:
        return jsonify({"error": "member in use"}), 409
    db.execute("DELETE FROM members WHERE id = ? AND household_id = ?", (member_id, household_id))
    db.commit()
    return jsonify({"ok": True})


@app.patch("/api/members/<int:member_id>")
def update_member(member_id):
    admin = is_household_admin()
    if not admin and member_id != session["member_id"]:
        return forbidden()
    household_id = current_household_id()
    member = one("SELECT * FROM members WHERE id=? AND household_id=?", (member_id, household_id))
    if not member:
        return jsonify(error="成员不存在"), 404
    data = payload()
    if not admin and "role" in data:
        return forbidden()
    return edit_household_member(member, data)


def edit_household_member(member, data):
    name = text_value(data.get("name", member["name"]), "成员名称")
    role = data.get("role", member["role"])
    if role not in ("管理员", "成员", "只读"):
        raise InvalidInput("成员角色无效")
    db = get_db()
    db.execute("UPDATE members SET name=?, role=? WHERE id=? AND household_id=?", (name, role, member["id"], member["household_id"]))
    db.commit()
    return jsonify(ok=True)


@app.route("/api/member-accounts", methods=["POST"])
def member_accounts():
    if not is_household_admin():
        return forbidden()
    return create_login_account(current_household_id(), payload())


def create_login_account(household_id, data):
    username = text_value(data.get("username"), "账号")
    display_name = text_value(data.get("display_name"), "姓名")
    password = data.get("password")
    if not isinstance(password, str) or not password.strip() or len(password) > 128:
        raise InvalidInput("密码无效")
    member_id = integer(data.get("member_id"))
    role = data.get("role") or "viewer"
    if not valid_chinese_name(display_name):
        return jsonify({"error": "display name must be chinese"}), 400
    if not valid_english_username(username):
        return jsonify({"error": "username must be english"}), 400
    if role not in ("household_admin", "editor", "viewer"):
        return jsonify({"error": "invalid role"}), 400
    member = one("SELECT * FROM members WHERE id = ? AND household_id = ?", (member_id, household_id))
    if not member:
        return jsonify({"error": "member not found"}), 404
    if len(password) < 12:
        return jsonify({"error": "password too short"}), 400
    if one("SELECT id FROM users WHERE username = ?", (username,)):
        return jsonify({"error": "username exists"}), 409
    if member["retired"] or one("SELECT id FROM users WHERE member_id=?", (member_id,)):
        return jsonify(error="请选择未关联账号的在册成员"), 409
    db = get_db()
    try:
        cur = db.execute(
            "INSERT INTO users (household_id, username, password_hash, display_name, member_id, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (household_id, username, generate_password_hash(password), display_name, member_id, role, datetime.now().isoformat(timespec="seconds")),
        )
    except sqlite3.IntegrityError:
        return jsonify({"error": "username exists"}), 409
    db.execute("UPDATE users SET activation=1 WHERE id=?", (cur.lastrowid,))
    db.commit()
    return jsonify({"id": cur.lastrowid}), 201


@app.patch("/api/member-accounts/<int:user_id>")
def update_member_account(user_id):
    own_account = user_id == session["user_id"]
    if not own_account and not is_household_admin():
        return forbidden()
    household_id = current_household_id()
    user = one("SELECT * FROM users WHERE id=?", (user_id,))
    if not user or (not own_account and user["household_id"] != household_id):
        return jsonify(error="账号不存在"), 404
    if not own_account and set(payload()) != {"role"}:
        return forbidden("家庭管理员只能调整本家庭权限")
    return edit_login_account(user, payload(), own_account=own_account)


def edit_login_account(user, data, *, own_account=False, global_admin=False):
    if user["role"] == "super_admin":
        return forbidden()
    user_id, household_id = user["id"], user["household_id"]
    if own_account and ("role" in data or "member_id" in data):
        return forbidden()
    unlink_wechat = data.get("unlink_wechat", False)
    if not isinstance(unlink_wechat, bool):
        raise InvalidInput("微信绑定操作无效")
    if unlink_wechat and not own_account:
        return forbidden()
    username = text_value(data.get("username", user["username"]), "登录用户名")
    display_name = text_value(data.get("display_name", user["display_name"]), "显示名称")
    if username != user["username"] and not valid_english_username(username):
        return jsonify(error="username must be english"), 400
    if display_name != user["display_name"] and not valid_chinese_name(display_name):
        return jsonify(error="display name must be chinese"), 400
    if one("SELECT id FROM users WHERE username=? AND id<>?", (username, user_id)):
        return jsonify(error="username exists"), 409
    role = data.get("role", user["role"])
    if role not in ("viewer", "editor", "household_admin") and not ((own_account or global_admin) and role == "personal"):
        raise InvalidInput("账号权限无效")
    if user["role"] == "household_admin" and role != "household_admin" and not another_admin(household_id, user_id):
        return jsonify(error="家庭必须保留一位可用管理员"), 409
    enabled = data.get("enabled", bool(user["enabled"])) if global_admin else bool(user["enabled"])
    if not isinstance(enabled, bool):
        raise InvalidInput("请选择账号状态")
    member_id = integer(data.get("member_id", user["member_id"]), "成员")
    if not one("SELECT id FROM members WHERE id=? AND household_id=?", (member_id, household_id)):
        return jsonify(error="成员不存在"), 404
    password = data.get("password", "")
    if not isinstance(password, str) or (password and (not password.strip() or not 12 <= len(password) <= 128)):
        raise InvalidInput("新密码长度需为 12 至 128 位")
    if own_account and (password or username != user["username"] or unlink_wechat):
        current_password = data.get("current_password")
        if not user["password_hash"]:
            if not password or time.time() - session.get("wechat_verified", 0) > 600:
                raise InvalidInput("请先通过微信重新登录，在十分钟内设置密码")
        elif not isinstance(current_password, str) or len(current_password) > 128 or not check_password_hash(user["password_hash"], current_password):
            raise InvalidInput("当前密码不正确")
    version_change = bool(password or username != user["username"] or role != user["role"] or member_id != user["member_id"] or unlink_wechat or enabled != user["enabled"])
    password_hash = generate_password_hash(password) if password else user["password_hash"]
    db = get_db()
    if password:
        db.execute("DELETE FROM recovery_codes WHERE user_id=?", (user_id,))
    if not enabled:
        db.execute("UPDATE family_invites SET status='revoked' WHERE inviter=?", (user_id,))
        db.execute("UPDATE join_requests SET status='cancelled' WHERE user_id=? AND status='pending'", (user_id,))
        db.execute("UPDATE applications SET status='cancelled' WHERE user_id=? AND status='pending'", (user_id,))
        family.expire()
    if not own_account and role != user["role"]:
        family.event(household_id, "调整权限 · " + role, user_id)
    if unlink_wechat:
        db.execute("DELETE FROM wechat_identities WHERE user_id=?", (user_id,))
    db.execute("""UPDATE users SET username=?, display_name=?, password_hash=?, member_id=?, role=?, enabled=?,
                    change_password=?, auth_version=auth_version+? WHERE id=? AND household_id=?""",
               (username, display_name, password_hash, member_id, role, enabled, 0 if password else user["change_password"],
                int(version_change), user_id, household_id))
    db.commit()
    if own_account:
        session.update(username=username, display_name=display_name, auth_version=user["auth_version"] + int(version_change))
    if global_admin and enabled != user["enabled"]:
        g.setdefault("log_actions", []).append("启用账号" if enabled else "停用账号")
        app.logger.warning("admin status changed actor=%d target=%d enabled=%s", session["user_id"], user_id, enabled)
    return jsonify(ok=True)


@app.route("/api/member-accounts/<int:user_id>", methods=["DELETE"])
def delete_member_account(user_id: int):
    if not is_household_admin():
        return forbidden()
    if user_id == session.get("user_id"):
        return jsonify({"error": "cannot delete self"}), 409
    user = one("SELECT * FROM users WHERE id = ? AND household_id = ?", (user_id, current_household_id()))
    if not user:
        return jsonify({"error": "not found"}), 404
    return remove_login_account(user)


def remove_login_account(user):
    user_id, household_id = user["id"], user["household_id"]
    if user["role"] == "super_admin":
        return jsonify({"error": "cannot delete super admin"}), 409
    if user["role"] == "household_admin" and not another_admin(household_id, user_id):
        return jsonify(error="家庭必须保留一位可用管理员"), 409
    db = get_db()
    family.detach(user, removed=True)
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/households", methods=["POST"])
def households():
    if not is_super_admin():
        return forbidden()
    data = payload()
    household_name = text_value(data.get("name"), "名称")
    if household_name_exists(household_name):
        return jsonify(error="家庭名称已存在，请在已有家庭中添加账号"), 409
    member_name = text_value(data.get("member_name", "我"), "成员名")
    display_name = text_value(data.get("display_name"), "姓名")
    username = text_value(data.get("username"), "账号")
    password = data.get("password")
    if not isinstance(password, str) or not password.strip() or len(password) > 128:
        raise InvalidInput("密码无效")
    if not valid_chinese_name(display_name):
        return jsonify({"error": "display name must be chinese"}), 400
    if not valid_english_username(username):
        return jsonify({"error": "username must be english"}), 400
    if len(password) < 12:
        return jsonify({"error": "password too short"}), 400
    if one("SELECT id FROM users WHERE username = ?", (username,)):
        return jsonify({"error": "username exists"}), 409
    db = get_db()
    try:
        household_cur = db.execute(
            "INSERT INTO households (name, created_at) VALUES (?, ?)",
            (household_name, datetime.now().isoformat(timespec="seconds")),
        )
        household_id = int(household_cur.lastrowid)
        member_id = seed_household_defaults(db, household_id, member_name)
        user_cur = db.execute(
            "INSERT INTO users (household_id, username, password_hash, display_name, member_id, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (household_id, username, generate_password_hash(password), display_name, member_id, "household_admin", datetime.now().isoformat(timespec="seconds")),
        )
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"error": "username exists"}), 409
    db.execute("UPDATE users SET activation=1 WHERE id=?", (user_cur.lastrowid,))
    db.commit()
    return jsonify({"id": household_id, "user_id": user_cur.lastrowid}), 201


@app.route("/api/households/<int:household_id>", methods=["DELETE"])
def delete_household(household_id: int):
    if not is_super_admin():
        return forbidden()
    return jsonify(error="禁止从账号列表删除整个家庭，请使用停用账号"), 409


@app.patch("/api/households/<int:household_id>")
@app.post("/api/households/<int:household_id>/members")
@app.patch("/api/households/<int:household_id>/members/<int:member_id>")
@app.post("/api/admin/accounts")
def retired_platform_management(**_):
    return forbidden("请由所在家庭管理员操作")


@app.route("/api/admin/accounts/<int:user_id>", methods=["PATCH", "DELETE"])
def manage_admin_account(user_id):
    if not is_super_admin():
        return forbidden()
    user = one("SELECT * FROM users WHERE id=? AND role<>'super_admin'", (user_id,))
    if not user:
        return jsonify(error="账号不存在"), 404
    if request.method != "PATCH" or set(payload()) != {"enabled"}:
        return forbidden("家庭授权与移除由本家庭管理员操作")
    if user["role"] == "household_admin" and not payload()["enabled"] and not another_admin(user["household_id"], user_id):
        return jsonify(error="家庭必须保留一位可用管理员"), 409
    return edit_login_account(user, payload(), global_admin=True)


def another_admin(household_id, user_id):
    return one("""SELECT id FROM users WHERE household_id=? AND id<>? AND enabled=1
                  AND role='household_admin'""", (household_id, user_id))


@app.route("/api/household", methods=["PATCH"])
def update_household():
    if not is_household_admin():
        return forbidden()
    return rename_household(current_household_id(), payload())


def household_name_exists(name, household_id=None):
    return one("""SELECT id FROM households WHERE id NOT IN (SELECT household_id FROM personal_books) AND trim(name)=? COLLATE NOCASE
                  AND (? IS NULL OR id<>?)""", (name, household_id, household_id))


def rename_household(household_id, data):
    name = text_value(data.get("name"), "名称")
    household = one("SELECT name FROM households WHERE id=?", (household_id,))
    if not household:
        return jsonify(error="家庭不存在"), 404
    if name != household["name"] and household_name_exists(name, household_id):
        return jsonify(error="家庭名称已存在"), 409
    get_db().execute("UPDATE households SET name = ? WHERE id = ?", (name, household_id))
    get_db().commit()
    return jsonify({"ok": True})


@app.route("/api/recurring", methods=["POST"])
def recurring():
    if not can_write_data():
        return forbidden()
    data = payload()
    tx = transaction_values(data)
    day = integer(data.get("day_of_month", 1), "每月日期")
    if day > 28 or not isinstance(data.get("active", True), bool):
        raise InvalidInput("请检查启用状态和每月日期（1 至 28 日）")
    cur = get_db().execute("""INSERT INTO recurring_transactions
        (household_id,name,type,amount,category_id,account_id,to_account_id,member_id,day_of_month,active,note,owner_id)
        VALUES (:household_id,:name,:type,:amount,:category_id,:account_id,:to_account_id,:member_id,:day,:active,:note,:creator_id)""",
        dict(tx, name=text_value(data.get("name"), "名称"), day=day, active=data.get("active", True)))
    get_db().commit()
    return jsonify(id=cur.lastrowid), 201


@app.route("/api/recurring/<int:item_id>/generate", methods=["POST"])
def generate_recurring(item_id: int):
    if not can_write_data():
        return forbidden()
    household_id = current_household_id()
    item = one("SELECT * FROM recurring_transactions WHERE id = ? AND household_id = ?", (item_id, household_id))
    if not item:
        return jsonify({"error": "not found"}), 404
    if item["owner_id"] != session["user_id"] or item["member_id"] != session["member_id"]:
        return forbidden("只能生成本人的周期账单")
    if not item["active"]:
        return jsonify(error="周期账单已停用"), 409
    data = payload()
    if integer(data.get("member_id", session["member_id"]), "成员") != session["member_id"]:
        raise InvalidInput("只能为当前登录账号记账")
    month = month_value(data.get("month"))
    day = item["day_of_month"]
    if not 1 <= day <= 28:
        raise InvalidInput("无效的周期日期")
    item.update(occurred_on=f"{month}-{day:02d}", note=item["note"] or item["name"])
    # Older databases did not keep a template identifier. Never rewrite historical data.
    if one("""SELECT id FROM transactions WHERE household_id=:household_id AND (
              (recurring_id=:id AND recurring_month=:month) OR
              (recurring_id IS NULL AND occurred_on=:occurred_on AND type=:type AND amount=:amount
               AND account_id=:account_id AND member_id=:member_id AND category_id IS :category_id
               AND (type!='transfer' OR to_account_id IS :to_account_id) AND note IN (:note,:name)))""",
           dict(item, month=month)):
        return jsonify(error="该月已生成或存在相同流水，请先核对"), 409
    key = insert_transaction(item, item_id, month)
    get_db().commit()
    return jsonify(id=key, occurred_on=item["occurred_on"]), 201


@app.route("/api/assets", methods=["POST"])
def assets():
    if not can_write_data():
        return forbidden()
    data = payload()
    if data.get("type", "asset") not in ('asset', 'liability'):
        raise InvalidInput("类型无效")
    cur = get_db().execute(
        "INSERT INTO assets (household_id, name, type, amount, note, owner_id) VALUES (?, ?, ?, ?, ?, ?)",
        (current_household_id(), text_value(data.get("name"), "名称"), data.get("type", "asset"), money(data.get("amount")), text_value(data.get("note", ""), "备注", optional=True, limit=4000), session["user_id"]),
    )
    get_db().commit()
    return jsonify({"id": cur.lastrowid}), 201


@app.get("/api/export/transactions.<extension>")
def export_transactions(extension):
    if extension not in MIME:
        raise InvalidInput("不支持该导出格式")
    g.log_actions = ["导出 " + extension]
    month = month_value(request.args["month"]) if request.args.get("month") else ""
    if month:
        records = transaction_select("AND t.occurred_on>=? AND t.occurred_on<?", month_range(month))
    else:
        records = transaction_select()
    if extension == "csv":
        data = export_csv(records)
    elif extension == "xlsx":
        data = export_excel(records)
    else:
        name = session["display_name"] if view_owner() else one("SELECT name FROM households WHERE id=?", (current_household_id(),))["name"]
        title = f"{name} · 流水明细    {month or '全部日期'}"
        data = (export_pdf if extension == "pdf" else export_word)(records, title)
    filename = f"family-ledger-{month or 'transactions'}.{extension}"
    return Response(data, content_type=MIME[extension],
                    headers={"Content-Disposition": f"attachment; filename={filename}", "Cache-Control": "no-store"})


@app.get("/api/import/template.xlsx")
def import_template():
    return Response(export_excel([]), content_type=MIME["xlsx"],
                    headers={"Content-Disposition": "attachment; filename=family-ledger-template.xlsx"})


def named_id(table, name, label, kind=None):
    sql = f"SELECT id FROM {table} WHERE household_id=? AND name=?"
    params = (current_household_id(), name)
    if kind:
        sql += " AND type=?"
        params += (kind,)
    matches = rows(sql, params)
    if len(matches) != 1:
        raise InvalidInput(f"{label}未匹配到唯一记录，请核对名称")
    return matches[0]["id"]


def import_record(row):
    kind = row["type"].strip()
    category = row.get("category", "").strip()
    return dict(type=kind, amount=row["amount"], occurred_on=row["date"].strip(), note=row.get("note", ""),
                account_id=named_id("accounts", row["account"].strip(), "账户"),
                member_id=named_id("members", row["member"].strip(), "成员"),
                category_id=named_id("categories", category, "分类", kind) if category else None,
                to_account_id=named_id("accounts", row.get("to_account", "").strip(), "转入账户")
                if kind == "transfer" else None)


@app.post("/api/import/transactions")
def import_transactions():
    if not can_write_data():
        return forbidden()
    preview = request.args.get("preview") == "1"
    g.log_actions = ["预览导入" if preview else "导入流水"]
    excel = False
    if request.mimetype == "multipart/form-data":
        upload = request.files.get("file")
        if upload is None or not upload.filename:
            raise InvalidInput("请选择一个 CSV 或 Excel 文件")
        extension = Path(upload.filename).suffix.lower()
        # WeChat may replace the original filename with a temporary path.
        if extension in ("", ".tmp") and request.form.get("format") in {"xlsx", "csv"}:
            extension = "." + request.form["format"]
        if extension not in {".csv", ".xlsx"}:
            raise InvalidInput("仅支持 .csv 和 .xlsx 文件")
        excel = extension == ".xlsx"
        content = upload.read()
    else:
        content = payload().get("csv")
        if not isinstance(content, str) or not content.strip():
            raise InvalidInput("请粘贴 CSV 内容")

    count = 0
    totals = {"income": 0, "expense": 0, "transfer": 0}
    try:
        if not excel and isinstance(content, bytes):
            content = decode_csv(content)
        source = excel_rows(content) if excel else csv_rows(content)
        for number, row in read_records(source, excel):
            try:
                mode = row.get("mode", "").strip()
                if mode not in ("", "历史", "普通"):
                    raise InvalidInput("未知的记账模式")
                tx = transaction_values(import_record(row), historical=mode == "历史")
                if not preview:
                    write_transaction(tx)
            except InvalidInput as exc:
                raise InvalidInput(f"第 {number} 行有误，{exc}") from exc
            totals[tx["type"]] += round(tx["amount"] * 100)
            count += 1
        if not count:
            raise InvalidInput("没有可导入的流水")
    except ValueError as exc:
        get_db().rollback()
        raise InvalidInput(f"{exc}。未导入任何流水") from exc
    if preview:
        return jsonify(count=count, totals={k: v / 100 for k, v in totals.items()})
    get_db().commit()
    return jsonify(created=count)


import family

app.register_blueprint(family.bp)


def run():
    app.extensions["ledger_logs"].start()
    init_db()
    host = os.environ.get("FLASK_HOST", "127.0.0.1")
    port = int(os.environ.get("FLASK_PORT", "5050"))
    debug = os.environ.get("FLASK_DEBUG", "0").lower() in {"1", "true", "yes", "on"}
    if host in {"127.0.0.1", "::1", "localhost"}:
        app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.run(host=host, port=port, debug=debug)
