"""Family membership, private ledgers and consent-based data sharing."""
import base64
import hashlib
import io
import json
import secrets
import time
from datetime import datetime

import qrcode
from flask import Blueprint, current_app, g, jsonify, request, session, redirect, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from app import (get_db, one, rows, payload, integer, text_value, InvalidInput, forbidden,
                 seed_household_defaults, ensure_column, another_admin, household_name_exists,
                 set_login_session, pending_wechat_binding, render_family_login, valid_chinese_name)

bp = Blueprint("family", __name__)
ROLES = ("viewer", "editor", "household_admin")


def migrate(db):
    # The existing users columns mirror the single current membership for legacy clients.
    for statement in (
        """CREATE TABLE IF NOT EXISTS personal_books (
            user_id INTEGER PRIMARY KEY REFERENCES users, household_id INTEGER UNIQUE NOT NULL REFERENCES households,
            member_id INTEGER UNIQUE NOT NULL REFERENCES members)""",
        "CREATE TABLE IF NOT EXISTS archived_books (household_id INTEGER PRIMARY KEY REFERENCES households, owner INTEGER)",
        """CREATE TABLE IF NOT EXISTS household_memberships (
            id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users, household_id INTEGER REFERENCES households,
            member_id INTEGER, role TEXT, started INTEGER DEFAULT (unixepoch()), ended INTEGER)""",
        "CREATE UNIQUE INDEX IF NOT EXISTS active_family ON household_memberships(user_id) WHERE ended IS NULL",
        """CREATE TABLE IF NOT EXISTS family_invites (
            id INTEGER PRIMARY KEY, digest TEXT UNIQUE, household_id INTEGER, inviter INTEGER, recipient INTEGER,
            expires INTEGER, status TEXT DEFAULT 'open', member_id INTEGER)""",
        """CREATE TABLE IF NOT EXISTS join_requests (
            id INTEGER PRIMARY KEY, invite INTEGER UNIQUE REFERENCES family_invites, user_id INTEGER,
            household_id INTEGER, status TEXT DEFAULT 'pending', role TEXT, reviewer INTEGER, expires INTEGER)""",
        """CREATE UNIQUE INDEX IF NOT EXISTS one_join ON join_requests(user_id)
           WHERE status='pending'""",
        """CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY, kind TEXT, user_id INTEGER, household_id INTEGER,
            selection TEXT, revision TEXT, summary TEXT, status TEXT DEFAULT 'pending',
            reviewer INTEGER, created INTEGER DEFAULT (unixepoch()))""",
        """CREATE TABLE IF NOT EXISTS import_origins (
            household_id INTEGER, kind TEXT, origin TEXT, local_id INTEGER, batch INTEGER,
            PRIMARY KEY(household_id,kind,origin))""",
        """CREATE TABLE IF NOT EXISTS exit_packages (
            id INTEGER PRIMARY KEY, user_id INTEGER, household_id INTEGER, content TEXT, expires INTEGER, claimed INTEGER)""",
        """CREATE TABLE IF NOT EXISTS family_events (
            id INTEGER PRIMARY KEY, actor INTEGER, household_id INTEGER, action TEXT, subject INTEGER,
            created INTEGER DEFAULT (unixepoch()))""",
        "CREATE TABLE IF NOT EXISTS invite_attempts (user_id INTEGER, at INTEGER)",
        "CREATE TABLE IF NOT EXISTS recovery_codes (user_id INTEGER PRIMARY KEY, digest TEXT UNIQUE)",
    ):
        db.execute(statement)
    for name, definition in (
        ("creator_id", "INTEGER"), ("portable_by", "INTEGER"), ("origin", "TEXT"),
        ("affects_balance", "INTEGER NOT NULL DEFAULT 1"), ("batch_id", "INTEGER"),
    ):
        ensure_column(db, "transactions", name, definition)
    ensure_column(db, "members", "retired", "INTEGER DEFAULT 0")
    ensure_column(db, "accounts", "historical", "INTEGER NOT NULL DEFAULT 0")
    for table in ("accounts", "assets", "recurring_transactions", "transactions"):
        ensure_column(db, table, "owner_id", "INTEGER REFERENCES users(id)")
    db.execute("""CREATE TABLE IF NOT EXISTS personal_budgets (
                  id INTEGER PRIMARY KEY, household_id INTEGER REFERENCES households,
                  owner_id INTEGER REFERENCES users, month TEXT, category_id INTEGER REFERENCES categories,
                  amount REAL NOT NULL)""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS personal_budget_key ON personal_budgets
                  (household_id,owner_id,month,COALESCE(category_id,0))""")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ledger_owner_dates'").fetchone():
        # Legacy member labels are usable only when they identify a single login.
        for table in ("transactions", "recurring_transactions"):
            db.execute(f"""UPDATE {table} SET owner_id=(
                SELECT MIN(u.id) FROM users u WHERE u.household_id={table}.household_id
                AND u.member_id={table}.member_id AND u.role!='super_admin' HAVING COUNT(*)=1)""")
        for table, kind in (("accounts","account"), ("assets","asset")):
            db.execute(f"""UPDATE {table} SET owner_id=(
                SELECT a.user_id FROM import_origins o JOIN applications a ON a.id=o.batch
                WHERE o.household_id={table}.household_id AND o.kind=? AND o.local_id={table}.id)""", (kind,))
        db.execute("CREATE INDEX ledger_owner_dates ON transactions(household_id,owner_id,occurred_on)")
    ensure_column(db, "users", "offer_merge", "INTEGER DEFAULT 0")
    ensure_column(db, "users", "activation", "INTEGER DEFAULT 0")
    db.execute("UPDATE transactions SET origin=lower(hex(randomblob(16))) WHERE origin IS NULL")
    db.execute("""INSERT OR IGNORE INTO import_origins(household_id,kind,origin,local_id)
                  SELECT household_id,'tx',origin,id FROM transactions""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS track_origin AFTER INSERT ON transactions BEGIN
        UPDATE transactions SET origin=lower(hex(randomblob(16))) WHERE id=NEW.id AND origin IS NULL;
        INSERT INTO import_origins(household_id,kind,origin,local_id,batch)
        SELECT household_id,'tx',origin,id,batch_id FROM transactions WHERE id=NEW.id;
        END""")
    for action in ("INSERT", "UPDATE OF household_id,role,member_id"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS membership_{action.split()[0]} AFTER {action} ON users BEGIN
            UPDATE household_memberships SET ended=unixepoch()
                WHERE user_id=NEW.id AND ended IS NULL AND household_id<>NEW.household_id;
            UPDATE household_memberships SET role=NEW.role,member_id=NEW.member_id
                WHERE user_id=NEW.id AND ended IS NULL;
            INSERT OR IGNORE INTO household_memberships(user_id,household_id,member_id,role)
                SELECT NEW.id,NEW.household_id,NEW.member_id,NEW.role
                WHERE NEW.role IN ('viewer','editor','household_admin');
            END""")
    db.execute("""INSERT OR IGNORE INTO household_memberships(user_id,household_id,member_id,role)
                  SELECT id,household_id,member_id,role FROM users WHERE role IN ('viewer','editor','household_admin')""")
    # Old cross-family requests must not become actionable after someone leaves.
    db.execute("""UPDATE join_requests SET status='expired' WHERE status='switch' OR
                  (status='pending' AND user_id IN (SELECT user_id FROM household_memberships WHERE ended IS NULL))""")
    # Only standalone users need an active personal ledger. Existing histories remain available for approval.
    db.execute("""INSERT OR IGNORE INTO personal_books(user_id,household_id,member_id)
                  SELECT id,household_id,member_id FROM users WHERE role='personal'""")
    db.execute("DELETE FROM exit_packages WHERE expires<=unixepoch()")


def new_book(db, name, display):
    key = db.execute("INSERT INTO households(name,created_at) VALUES(?,?)",
                     (name, datetime.now().isoformat(timespec="seconds"))).lastrowid
    return key, seed_household_defaults(db, key, display)


def make_personal(db, user):
    book, member = new_book(db, "个人账本", user["display_name"])
    db.execute("INSERT INTO personal_books VALUES(?,?,?)", (user["id"], book, member))
    return book, member


def history_id(uid):
    row = one("SELECT household_id FROM personal_books WHERE user_id=?", (uid,))
    return row["household_id"] if row else None


def personal(uid):
    book = one("SELECT * FROM personal_books WHERE user_id=?", (uid,))
    if not book:
        make_personal(get_db(), one("SELECT * FROM users WHERE id=?", (uid,)))
        book = one("SELECT * FROM personal_books WHERE user_id=?", (uid,))
    return book


def actor():
    return one("SELECT * FROM users WHERE id=?", (session["user_id"],))


def current_family(uid):
    return one("""SELECT m.*,h.name FROM household_memberships m JOIN households h ON h.id=m.household_id
                  WHERE m.user_id=? AND m.ended IS NULL""", (uid,))


def event(hid, action, subject=None):
    g.setdefault("log_actions", []).append(action)
    get_db().execute("INSERT INTO family_events(actor,household_id,action,subject) VALUES(?,?,?,?)",
                     (session["user_id"], hid, action, subject))


def done(**values):
    get_db().commit()
    return jsonify(ok=True, **values)


def refresh_login():
    set_login_session(actor())
    return done(reload=True)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def expire():
    db = get_db()
    db.execute("DELETE FROM exit_packages WHERE expires<=unixepoch()")
    db.execute("UPDATE family_invites SET status='expired' WHERE status='open' AND expires<=unixepoch()")
    db.execute("""UPDATE join_requests SET status='expired' WHERE status='pending'
                  AND (expires<=unixepoch() OR invite IN (SELECT id FROM family_invites WHERE status='revoked'))""")


@bp.before_request
def guard():
    if session.get("role") == "super_admin":
        return forbidden()
    if request.method != "GET" and request.endpoint not in {"family.register_wechat", "family.recover"}:
        expire()


@bp.get("/join/<code>")
def invitation(code):
    session["invite"] = code[:64]
    return redirect(url_for("mobile" if session.get("user_id") else "login"))


@bp.post("/login/wechat/create")
def register_wechat():
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    grant = pending_wechat_binding()
    if not grant:
        return render_family_login("微信授权已失效，请重新授权", "wechat")
    name = request.form.get("name", "").strip()
    if not valid_chinese_name(name):
        return render_family_login("请输入 2 至 12 个汉字的姓名", "wechat")
    if one("SELECT 1 FROM wechat_identities WHERE app_id=? AND openid=?", (grant["app_id"], grant["openid"])):
        return render_family_login("该微信已关联其他账号，请重新登录", "wechat")
    book, member = new_book(db, "个人账本", name)
    username = "wx" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(14))
    uid = db.execute("""INSERT INTO users(household_id,member_id,username,display_name,role,password_hash,created_at)
                        VALUES(?,?,?,?,'personal','',datetime('now'))""", (book, member, username, name)).lastrowid
    db.execute("INSERT INTO personal_books VALUES(?,?,?)", (uid, book, member))
    db.execute("INSERT INTO wechat_identities VALUES(?,?,?)", (grant["app_id"], grant["openid"], uid))
    db.execute("DELETE FROM wechat_login_requests WHERE token=?", (grant["token"],))
    db.commit()
    set_login_session(one("SELECT * FROM users WHERE id=?", (uid,)))
    session["wechat_verified"] = int(time.time())
    return redirect(url_for("mobile"))


@bp.get("/api/me")
def me():
    user = actor()
    uid = user["id"]
    family = current_family(uid)
    hid = family["household_id"] if family else None
    admin = family and family["role"] == "household_admin"
    joins = rows("""SELECT j.id,j.user_id,j.household_id,j.status,j.role,j.expires,h.name,u.display_name,u.username,
                    i.status AS invitation,v.display_name AS inviter
                    FROM join_requests j JOIN households h ON h.id=j.household_id JOIN users u ON u.id=j.user_id
                    JOIN family_invites i ON i.id=j.invite JOIN users v ON v.id=i.inviter
                    WHERE j.user_id=? OR j.household_id=? ORDER BY j.id DESC""", (uid, hid if admin else None))
    for item in joins:
        if item["status"] == "pending" and (item["expires"] <= time.time() or item["invitation"] == "revoked"):
            item["status"] = "expired"
    applications = rows("""SELECT a.id,a.kind,a.user_id,a.household_id,u.display_name,u.username,h.name,
                          a.summary,a.status,a.created FROM applications a JOIN users u ON u.id=a.user_id
                          JOIN households h ON h.id=a.household_id WHERE a.user_id=? OR a.household_id=?
                          ORDER BY a.id DESC""", (uid, hid if admin else None))
    for item in applications:
        item["summary"] = json.loads(item["summary"])
        if item["status"] in ("cancelled", "rejected") and item["user_id"] != uid:
            item["summary"].update(assets=[], accounts=[], ids=[])
    solo = bool(admin and not one("SELECT id FROM household_memberships WHERE household_id=? AND user_id<>?", (hid, uid)))
    return jsonify(family=family, uid=uid, solo=solo, offerMerge=bool(user["offer_merge"]), personal=not family or session.get("ledger_view") == "personal",
                   hasPassword=bool(user["password_hash"]), invite=session.pop("invite", None),
                   joins=joins, applications=applications,
                   received=[] if family else rows("""SELECT i.id,h.name,u.display_name FROM family_invites i
                                    JOIN households h ON h.id=i.household_id JOIN users u ON u.id=i.inviter
                                    WHERE i.recipient=? AND i.status='open' AND i.expires>unixepoch()
                                    AND u.enabled=1 AND u.household_id=i.household_id""", (uid,)),
                   invites=rows("""SELECT id,expires,status FROM family_invites WHERE household_id=?
                                AND (inviter=? OR ?) AND expires>unixepoch() AND status='open'""", (hid, uid, bool(admin))),
                   packages=rows("""SELECT id,expires FROM exit_packages WHERE user_id=?
                                    AND claimed IS NULL AND expires>unixepoch()""", (uid,)),
                   events=rows("""SELECT e.action,e.created,u.display_name FROM family_events e JOIN users u ON u.id=e.actor
                                  WHERE e.household_id=? ORDER BY e.id DESC LIMIT 30""", (hid if admin else None,)),
                   archives=rows("""SELECT h.id,h.name, EXISTS(
                                    SELECT 1 FROM personal_books p WHERE p.household_id=h.id
                                    AND NOT EXISTS (SELECT 1 FROM import_origins o WHERE o.kind='archive'
                                                    AND o.origin=CAST(h.id AS TEXT))) AS can_restore
                                    FROM archived_books a JOIN households h ON a.household_id=h.id
                                    WHERE a.owner=?""", (uid,)))


@bp.post("/api/me/active-ledger")
def switch_book():
    user = actor()
    target = payload().get("kind")
    if target not in ("personal", "family"):
        raise InvalidInput("请选择个人或家庭")
    if target == "family" and not current_family(user["id"]):
        return forbidden("请先加入家庭")
    session["ledger_view"] = target
    return done(reload=True)


@bp.post("/api/me/families")
def create_family():
    user = actor()
    if current_family(user["id"]):
        raise InvalidInput("请先退出当前家庭")
    name = text_value(payload().get("name"), "家庭名称", limit=50)
    if household_name_exists(name):
        raise InvalidInput("家庭名称已存在")
    hid, member = new_book(get_db(), name, user["display_name"])
    get_db().execute("UPDATE join_requests SET status='expired' WHERE user_id=? AND status='pending'", (user["id"],))
    activate(user["id"], hid, member, "household_admin")
    offer_history(user["id"])
    event(hid, "创建家庭")
    return refresh_login()


def offer_history(uid):
    source = history_id(uid)
    if source and one("""SELECT id FROM transactions WHERE household_id=?
                         UNION ALL SELECT id FROM assets WHERE household_id=?
                         UNION ALL SELECT id FROM accounts WHERE household_id=? AND balance<>0""",
                      (source, source, source)):
        get_db().execute("UPDATE users SET offer_merge=1 WHERE id=?", (uid,))


def activate(uid, hid, member, role):
    db = get_db()
    db.execute("UPDATE members SET retired=0 WHERE id=? AND household_id=?", (member, hid))
    db.execute("""UPDATE users SET household_id=?,member_id=?,role=?,auth_version=auth_version+1
                  WHERE id=?""", (hid, member, role, uid))


@bp.post("/api/family/invites")
def invite():
    user = actor()
    if user["role"] not in ROLES:
        return forbidden()
    data = payload()
    recipient = None
    if data.get("username"):
        target = one("SELECT * FROM users WHERE username=? AND enabled=1 AND role!='super_admin'",
                     (text_value(data["username"]),))
        if not target or target["household_id"] == user["household_id"]:
            raise InvalidInput("找不到可邀请的账号")
        recipient = target["id"]
    member = None
    if data.get("member_id"):
        member = integer(data["member_id"])
        if user["role"] != "household_admin" or not available_member(member, user["household_id"]):
            return forbidden("请选择未关联账号的家庭成员")
    code = secrets.token_hex(8)
    key = get_db().execute("""INSERT INTO family_invites(digest,household_id,inviter,recipient,expires,member_id)
                              VALUES(?,?,?,?,unixepoch()+172800,?)""",
                           (digest(code), user["household_id"], user["id"], recipient, member)).lastrowid
    address = url_for("family.invitation", code=code, _external=True,
                      _scheme="https" if request.is_secure or current_app.config["SESSION_COOKIE_SECURE"] else "http")
    image = io.BytesIO()
    qrcode.make(address).save(image, format="PNG")
    event(user["household_id"], "创建邀请", key)
    return done(id=key, code=code, url=address, qr=base64.b64encode(image.getvalue()).decode())


def available_member(member, hid):
    return one("""SELECT id FROM members WHERE id=? AND household_id=? AND retired=0
                  AND NOT EXISTS (SELECT 1 FROM users WHERE member_id=members.id)""", (member, hid))


@bp.delete("/api/family/invites/<int:key>")
def revoke(key):
    user = actor()
    changed = get_db().execute("""UPDATE family_invites SET status='revoked' WHERE id=? AND household_id=?
                                 AND (inviter=? OR ?) AND status='open'""",
                               (key, user["household_id"], user["id"], user["role"] == "household_admin"))
    if not changed.rowcount:
        return forbidden()
    event(user["household_id"], "撤销邀请", key)
    return done()


@bp.post("/api/invites/preview")
@bp.post("/api/join-requests")
def apply_invite():
    user = actor()
    if current_family(user["id"]):
        raise InvalidInput("请先退出当前家庭，再申请加入新家庭")
    db = get_db()
    db.execute("DELETE FROM invite_attempts WHERE at<unixepoch()-300")
    if one("SELECT count(*) n FROM invite_attempts WHERE user_id=?", (user["id"],))["n"] >= 20:
        return jsonify(error="尝试次数过多，五分钟后再试"), 429
    data = payload()
    if data.get("invite_id"):
        direct = one("SELECT digest FROM family_invites WHERE id=? AND recipient=?", (integer(data["invite_id"]), user["id"]))
        if not direct:
            return forbidden()
        token = direct["digest"]
    else:
        token = digest(text_value(data.get("code"), "邀请码").lower())
    item = one("""SELECT i.*,h.name,u.display_name FROM family_invites i JOIN households h ON h.id=i.household_id
                  JOIN users u ON u.id=i.inviter AND u.household_id=i.household_id AND u.enabled=1
                  WHERE i.digest=? AND i.status='open' AND (i.recipient IS NULL OR i.recipient=?)""",
               (token, user["id"]))
    if not item or item["household_id"] == user["household_id"]:
        db.execute("INSERT INTO invite_attempts VALUES(?,unixepoch())", (user["id"],))
        db.commit()
        raise InvalidInput("邀请已失效、账号不匹配或已在此家庭")
    if request.path.endswith("preview"):
        return done(name=item["name"], id=item["household_id"], inviter=item["display_name"])
    db.execute("UPDATE family_invites SET status='used' WHERE id=?", (item["id"],))
    key = db.execute("""INSERT INTO join_requests(invite,user_id,household_id,expires)
                        VALUES(?,?,?,unixepoch()+604800)""", (item["id"], user["id"], item["household_id"])).lastrowid
    event(item["household_id"], "申请加入", key)
    return done(id=key)


def join_member(item):
    db = get_db()
    hid, uid = item["household_id"], item["user_id"]
    user = one("SELECT * FROM users WHERE id=? AND enabled=1", (uid,))
    if not user or user["role"] != "personal" or current_family(uid) or user["household_id"] == hid:
        raise InvalidInput("账号或家庭已变化")
    member = item["member_id"]
    if member and not available_member(member, hid):
        raise InvalidInput("邀请关联的成员已被占用")
    if not member:
        old = one("""SELECT m.id FROM members m JOIN household_memberships f ON f.member_id=m.id
                     WHERE f.user_id=? AND m.household_id=? AND m.retired=1 ORDER BY f.id DESC""", (uid, hid))
        member = old["id"] if old else db.execute("INSERT INTO members(household_id,name) VALUES(?,?)",
                                                  (hid, user["display_name"])).lastrowid
    activate(uid, hid, member, item["role"])
    offer_history(uid)
    event(hid, "加入家庭 · " + item["role"], uid)


@bp.post("/api/join-requests/<int:key>/decision", defaults={"operation": "decision"})
@bp.post("/api/join-requests/<int:key>/cancel", defaults={"operation": "cancel"})
def join_action(key, operation):
    user = actor()
    db = get_db()
    item = one("""SELECT j.*,i.member_id FROM join_requests j JOIN family_invites i ON i.id=j.invite
                  WHERE j.id=?""", (key,))
    if not item:
        return forbidden()
    uid, hid = item["user_id"], item["household_id"]
    if operation == "decision" and user["household_id"] == hid and user["role"] == "household_admin" and uid != user["id"]:
        if item["status"] != "pending":
            return done(status=item["status"])
        data = payload()
        status = "rejected"
        if data.get("approve") is True:
            if data.get("role") not in ROLES:
                raise InvalidInput("请明确授予家庭角色")
            item["role"] = data["role"]
            join_member(item)
            status = "joined"
        db.execute("UPDATE join_requests SET status=?,role=?,reviewer=? WHERE id=?",
                   (status, item["role"], user["id"], key))
        event(hid, "批准加入" if status != "rejected" else "拒绝加入", key)
        return done(status=status)
    if uid != user["id"]:
        return forbidden()
    if operation == "cancel" and item["status"] == "pending":
        db.execute("UPDATE join_requests SET status='cancelled' WHERE id=?", (key,))
        return done()
    return forbidden()


def revision(data):
    return digest(json.dumps(data, sort_keys=True))


def cents(value):
    return round(value * 100)


def records(hid):
    return rows("""SELECT t.*,c.name category,a.name account,m.name member FROM transactions t
                   JOIN accounts a ON a.id=t.account_id JOIN members m ON m.id=t.member_id
                   LEFT JOIN categories c ON c.id=t.category_id WHERE t.household_id=?
                   ORDER BY t.occurred_on DESC,t.id DESC""", (hid,))


def known(hid, kind="tx"):
    return {r["origin"] for r in rows("SELECT origin FROM import_origins WHERE household_id=? AND kind=?", (hid, kind))}


def candidates(user, kind):
    hid = user["household_id"]
    if kind == "claim":
        return [r for r in records(hid) if r["portable_by"] is None and r["type"] != "transfer"
                and r["creator_id"] in (None, user["id"]) and r["batch_id"] is None]
    return records(history_id(user["id"]))


@bp.get("/api/merges/items")
def available_items():
    user = actor()
    kind = request.args.get("kind", "merge")
    if user["role"] not in ROLES or kind not in ("merge", "claim"):
        return forbidden()
    items = candidates(user, kind)
    seen = known(user["household_id"]) if kind == "merge" else set()
    fields = ("id", "occurred_on", "amount", "type", "note", "account", "member", "category")
    available = [{k: r[k] for k in fields} for r in items if r["origin"] not in seen]
    assets = []
    if kind == "merge":
        source = history_id(user["id"])
        existing = known(user["household_id"], "asset")
        assets = [a for a in rows("SELECT id,name,type,amount FROM assets WHERE household_id=?", (source,))
                  if str(a["id"]) not in existing]
    return jsonify(items=available, skipped=len(items)-len(available), assets=assets)


def snapshot(user, choice):
    kind = choice["kind"]
    hid = user["household_id"]
    source = history_id(user["id"])
    selected = set(choice["ids"])
    all_rows = candidates(user, kind)
    items = [r for r in all_rows if r["id"] in selected]
    if len(items) != len(selected):
        raise InvalidInput("清单已变化，请重新选择")
    accounts, assets = [], []
    if kind == "merge":
        seen = known(hid)
        if any(r["origin"] in seen for r in items):
            raise InvalidInput("含已合并记录，请刷新后重新选择")
        if choice["balances"]:
            if any(r["affects_balance"] and r["origin"] not in seen and r["id"] not in selected for r in all_rows):
                raise InvalidInput("纳入余额需选择所有尚未合并的原始个人流水")
            accounts = rows("""SELECT id,name,type,balance FROM accounts WHERE household_id=?
                               AND historical=0 ORDER BY id""", (source,))
            existing_accounts = known(hid, "account")
            if any(str(a["id"]) in existing_accounts for a in accounts):
                raise InvalidInput("已纳入过账户余额，请仅合并新增历史记录")
        asset_ids = set(choice["assets"])
        assets = [r for r in rows("SELECT id,name,type,amount FROM assets WHERE household_id=? ORDER BY id", (source,))
                  if r["id"] in asset_ids]
        prior = known(hid, "asset")
        if len(asset_ids) != len(assets) or any(str(a["id"]) in prior for a in assets):
            raise InvalidInput("资产已变化，请刷新")
    if not items and not accounts and not assets:
        raise InvalidInput("请选择需要处理的数据")
    delta = sum(cents(a["balance"]) for a in accounts)
    delta += sum(cents(a["amount"]) * (1 if a["type"] == "asset" else -1) for a in assets)
    summary = dict(count=len(items), assets=assets, accounts=accounts, delta=delta / 100, notes=choice["notes"])
    for tx_type in ("income", "expense", "transfer"):
        summary[tx_type] = sum(cents(r["amount"]) for r in items if r["type"] == tx_type) / 100
    if items:
        summary.update(start=items[-1]["occurred_on"], end=items[0]["occurred_on"])
    if kind == "claim":
        summary["ids"] = sorted(selected)
    return dict(items=items, summary=summary, target=hid, member=user["member_id"])


@bp.post("/api/merges/preview")
@bp.post("/api/merges")
def submit():
    user = actor()
    data = payload()
    kind = data.get("kind", "merge")
    if user["role"] not in ROLES or kind not in ("merge", "claim"):
        return forbidden()
    choice = dict(kind=kind, notes=data.get("notes") is True, balances=data.get("balances") is True)
    for key in ("ids", "assets"):
        if not isinstance(data.get(key, []), list):
            raise InvalidInput("请检查清单")
        choice[key] = sorted({integer(i) for i in data.get(key, [])})
    snap = snapshot(user, choice)
    version = revision([choice, snap])
    if request.path.endswith("preview"):
        return done(summary=snap["summary"], revision=version)
    if version != data.get("revision"):
        return jsonify(error="预览已变化，请重新核对"), 409
    db = get_db()
    uid, hid = user["id"], user["household_id"]
    existing = one("SELECT id FROM applications WHERE user_id=? AND revision=? AND status='pending'", (uid, version))
    if existing:
        return done(id=existing["id"])
    key = db.execute("""INSERT INTO applications(kind,user_id,household_id,selection,revision,summary)
                        VALUES(?,?,?,?,?,?)""",
                     (kind, uid, hid, json.dumps(choice), version, json.dumps(snap["summary"]))).lastrowid
    event(hid, "提交归属认领" if kind == "claim" else "申请合并", key)
    return done(id=key)


def copy_records(items, hid, member, uid, *, batch=None, balances=None, notes=False):
    # Opening balances are already reflected in the approved closing snapshot.
    # Copying historical transactions must never replay effects against that snapshot.
    db = get_db()
    seen = known(hid)
    accounts = {}
    for account in balances or []:
        name = f"{account['name']} · {uid}-{batch or account['id']}"
        key = db.execute("INSERT INTO accounts(household_id,name,type,balance,owner_id) VALUES(?,?,?,?,?)",
                         (hid, name, account["type"], account["balance"], uid)).lastrowid
        accounts[account["id"]] = key
        db.execute("INSERT INTO import_origins VALUES(?,?,?,?,?)", (hid, "account", str(account["id"]), key, batch))

    def mapped(source):
        if source is None:
            return None
        if source not in accounts:
            if balances:
                raise InvalidInput("账户映射不完整")
            name = f"历史 · {uid} · {len(accounts)+1}"
            row = one("SELECT id FROM accounts WHERE household_id=? AND historical=1 AND name=?", (hid, name))
            accounts[source] = row["id"] if row else db.execute(
                "INSERT INTO accounts(household_id,name,type,historical,owner_id) VALUES(?,?,'history',1,?)", (hid, name, uid)).lastrowid
        return accounts[source]

    count = 0
    for item in items:
        if item["origin"] in seen:
            continue
        category = None
        if item["category"]:
            params = (hid, item["category"], item["type"])
            match = one("SELECT id FROM categories WHERE household_id=? AND name=? AND type=?", params)
            category = match["id"] if match else db.execute(
                "INSERT INTO categories(household_id,name,type) VALUES(?,?,?)", params).lastrowid
        db.execute("""INSERT INTO transactions(household_id,member_id,account_id,to_account_id,type,amount,
                      category_id,note,occurred_on,created_at,origin,portable_by,affects_balance,batch_id,owner_id)
                      VALUES(?,?,?,?,?,?,?,?,?,datetime('now'),?,?,?,?,?)""",
                   (hid, member, mapped(item["account_id"]), mapped(item["to_account_id"]), item["type"],
                    item["amount"], category, item["note"] if notes else "", item["occurred_on"],
                    item["origin"], uid, int(bool(balances)), batch, uid))
        count += 1
    return count


@bp.post("/api/merges/<int:key>/<operation>")
def review(key, operation):
    user = actor()
    db = get_db()
    item = one("SELECT * FROM applications WHERE id=?", (key,))
    if not item:
        return forbidden()
    hid, uid = item["household_id"], item["user_id"]
    if operation == "cancel" and uid == user["id"]:
        if item["status"] not in ("pending", "cancelled"):
            return jsonify(error="申请已处理，请查看回执"), 409
        db.execute("UPDATE applications SET status='cancelled' WHERE id=? AND status='pending'", (key,))
        return done()
    if user["role"] != "household_admin" or user["household_id"] != hid:
        return forbidden()
    if operation == "reverse":
        return reverse_batch(item)
    if operation != "decision":
        return forbidden()
    if uid == user["id"]:
        others = one("SELECT id FROM users WHERE household_id=? AND id<>?", (hid, uid))
        previously_shared = one("SELECT id FROM household_memberships WHERE household_id=? AND user_id<>?", (hid, uid))
        if others or previously_shared:
            return forbidden("请由其他家庭管理员审核")
    if item["status"] != "pending":
        return done(status=item["status"])
    status = "rejected"
    if payload().get("approve") is True:
        owner = one("SELECT * FROM users WHERE id=? AND household_id=? AND enabled=1", (uid, hid))
        if not owner:
            return forbidden()
        choice = json.loads(item["selection"])
        snap = snapshot(owner, choice)
        if revision([choice, snap]) != item["revision"]:
            return jsonify(error="源数据已变化，请退回重新申请"), 409
        if item["kind"] == "claim":
            db.executemany("UPDATE transactions SET portable_by=?,version=version+1 WHERE id=? AND household_id=?",
                           [(uid, r["id"], hid) for r in snap["items"]])
        else:
            summary = snap["summary"]
            for affects in (True, False):
                subset = [r for r in snap["items"] if bool(r["affects_balance"]) == affects]
                copy_records(subset, hid, owner["member_id"], uid, batch=key,
                             balances=summary["accounts"] if affects else None, notes=choice["notes"])
            for asset in summary["assets"]:
                local_id = db.execute("INSERT INTO assets(household_id,name,type,amount,owner_id) VALUES(?,?,?,?,?)",
                                      (hid, asset["name"], asset["type"], asset["amount"], uid)).lastrowid
                db.execute("INSERT INTO import_origins VALUES(?,?,?,?,?)", (hid, "asset", str(asset["id"]), local_id, key))
        status = "approved"
    db.execute("UPDATE applications SET status=?,reviewer=? WHERE id=?", (status, user["id"], key))
    event(hid, ("通过" if status == "approved" else "拒绝") + ("归属认领" if item["kind"] == "claim" else "合并"), key)
    return done(status=status)


def reverse_batch(item):
    db = get_db()
    key, hid = item["id"], item["household_id"]
    if item["status"] == "reversed":
        return done(status="reversed")
    if item["kind"] != "merge" or item["status"] != "approved":
        raise InvalidInput("该批次不可冲销")
    current = rows("SELECT version FROM transactions WHERE household_id=? AND batch_id=?", (hid, key))
    if len(current) != json.loads(item["summary"])["count"] or any(r["version"] != 1 for r in current):
        raise InvalidInput("批次已被修改，请逐笔核对")
    db.execute("DELETE FROM transactions WHERE household_id=? AND batch_id=?", (hid, key))
    for kind, table in (("asset", "assets"), ("account", "accounts")):
        db.execute(f"""DELETE FROM {table} WHERE household_id=? AND id IN
                    (SELECT local_id FROM import_origins WHERE kind=? AND batch=?)""", (hid, kind, key))
    db.execute("UPDATE applications SET status='reversed' WHERE id=?", (key,))
    event(hid, "冲销合并", key)
    return done()


def exit_snapshot(user):
    hid, uid = user["household_id"], user["id"]
    existing = known(history_id(uid))
    items = []
    skipped = 0
    for row in records(hid):
        if row["portable_by"] != uid:
            continue
        if row["origin"] in existing:
            skipped += 1
            continue
        if row["type"] == "transfer":
            continue
        items.append(dict(origin=row["origin"], type=row["type"], occurred_on=row["occurred_on"],
                          amount=row["amount"], category=None, account_id=1, to_account_id=None))
    archive = not one("SELECT id FROM users WHERE household_id=? AND id<>?", (hid, uid))
    return dict(hid=hid, items=items, skipped=skipped, archive=archive)


def detach(user, *, removed=False, data=None):
    db = get_db()
    hid, uid = user["household_id"], user["id"]
    if user["role"] not in ROLES:
        raise InvalidInput("已离开家庭")
    snap = exit_snapshot(user)
    if not removed and (data.get("revision") != revision(snap) or not isinstance(data.get("carry"), bool)):
        raise InvalidInput("退出清单已变化，请重新确认")
    if user["role"] == "household_admin" and not another_admin(hid, uid):
        if removed or not snap["archive"]:
            raise InvalidInput("请先将另一位可用成员设为家庭管理员")
        if data.get("archive") is not True:
            raise InvalidInput("请确认归档当前家庭")
        db.execute("INSERT INTO archived_books VALUES(?,?)", (hid, uid))
    book = personal(uid)
    if removed and snap["items"]:
        db.execute("INSERT INTO exit_packages(user_id,household_id,content,expires) VALUES(?,?,?,unixepoch()+2592000)",
                   (uid, hid, json.dumps(snap["items"])))
    elif not removed and data["carry"]:
        copy_records(snap["items"], book["household_id"], book["member_id"], uid)
    db.execute("UPDATE family_invites SET status='revoked' WHERE inviter=? AND household_id=?", (uid, hid))
    db.execute("UPDATE join_requests SET status='expired' WHERE user_id=? AND status='pending'", (uid,))
    db.execute("UPDATE applications SET status='cancelled' WHERE user_id=? AND household_id=? AND status='pending'", (uid, hid))
    activate(uid, book["household_id"], book["member_id"], "personal")
    db.execute("UPDATE users SET offer_merge=0 WHERE id=?", (uid,))
    if not one("SELECT id FROM users WHERE member_id=?", (user["member_id"],)):
        db.execute("UPDATE members SET retired=1 WHERE id=?", (user["member_id"],))
    expire()
    event(hid, "移除成员" if removed else "退出家庭", uid)


@bp.post("/api/family/leave/preview")
def preview_leave():
    user = actor()
    if user["role"] not in ROLES:
        return forbidden()
    snap = exit_snapshot(user)
    return done(revision=revision(snap), archive=snap["archive"], skipped=snap["skipped"],
                items=[{k: r[k] for k in ("occurred_on", "type", "amount")} for r in snap["items"]])


@bp.post("/api/family/leave")
def leave_family():
    detach(actor(), data=payload())
    return refresh_login()


@bp.post("/api/me/exit-packages/<int:key>/claim")
def claim_package(key):
    uid = session["user_id"]
    package = one("SELECT * FROM exit_packages WHERE id=? AND user_id=?", (key, uid))
    if not package:
        return forbidden()
    if package["claimed"]:
        return done(count=0)
    book = personal(uid)
    count = copy_records(json.loads(package["content"]), book["household_id"], book["member_id"], uid)
    if current_family(uid):
        offer_history(uid)
    get_db().execute("UPDATE exit_packages SET claimed=unixepoch(),content='[]' WHERE id=?", (key,))
    event(package["household_id"], "领取个人副本", uid)
    return done(count=count)

@bp.post("/api/me/merge-notice")
def dismiss_merge():
    get_db().execute("UPDATE users SET offer_merge=0 WHERE id=?", (session["user_id"],))
    return done()


@bp.get("/api/me/archives/<int:hid>")
def archived_records(hid):
    if not one("SELECT 1 FROM archived_books WHERE household_id=? AND owner=?", (hid, session["user_id"])):
        return forbidden()
    return jsonify(records(hid))


@bp.get("/api/merges/<int:key>/records")
def claim_records(key):
    item = one("SELECT * FROM applications WHERE id=? AND kind='claim'", (key,))
    user = actor()
    if (not item or item["status"] not in ("pending","approved") or user["household_id"] != item["household_id"]
            or (user["role"] != "household_admin" and user["id"] != item["user_id"])):
        return forbidden()
    ids = set(json.loads(item["selection"])["ids"])
    return jsonify([r for r in records(item["household_id"]) if r["id"] in ids])


@bp.post("/api/me/sessions")
def logout_others():
    get_db().execute("UPDATE users SET auth_version=auth_version+1 WHERE id=?", (session["user_id"],))
    return refresh_login()


@bp.post("/api/me/recovery")
def issue_recovery():
    user = actor()
    password = payload().get("password")
    if not isinstance(password, str) or len(password) > 128:
        raise InvalidInput("请验证当前密码")
    if not user["password_hash"] or not check_password_hash(user["password_hash"], password):
        raise InvalidInput("请验证当前密码")
    code = secrets.token_urlsafe(24)
    get_db().execute("INSERT OR REPLACE INTO recovery_codes VALUES(?,?)", (user["id"], digest(code)))
    return done(code=code)


@bp.post("/login/recover")
def recover():
    code = request.form.get("code", "").strip()
    password = request.form.get("new_password", "")
    if not 12 <= len(password.strip()) <= len(password) <= 128:
        return render_family_login("新密码长度需为 12 至 128 位")
    get_db().execute("BEGIN IMMEDIATE")
    user = one("""SELECT u.id FROM recovery_codes r JOIN users u ON u.id=r.user_id
                  WHERE r.digest=? AND u.enabled=1 AND u.role!='super_admin'""", (digest(code),))
    if not user:
        return render_family_login("恢复码无效或已使用")
    db = get_db()
    db.execute("DELETE FROM recovery_codes WHERE user_id=?", (user["id"],))
    db.execute("UPDATE users SET password_hash=?,auth_version=auth_version+1 WHERE id=?",
               (generate_password_hash(password), user["id"]))
    db.commit()
    set_login_session(one("SELECT * FROM users WHERE id=?", (user["id"],)))
    return redirect(url_for("mobile"))

@bp.post("/api/me/consolidate")
def consolidate():
    """Verify both logins on preview and again when committing the selected primary."""
    data = payload()
    main = actor()
    db = get_db()
    source = request.remote_addr or "local"
    db.execute("DELETE FROM login_failures WHERE at<unixepoch()-300")
    if one("SELECT count(*) n FROM login_failures WHERE source=?", (source,))["n"] >= 12:
        return jsonify(error="尝试过多，请五分钟后重试"), 429
    other = one("""SELECT * FROM users WHERE username=? AND enabled=1 AND activation=0
                   AND change_password=0 AND role!='super_admin' AND id<>?""",
                (text_value(data.get("username"), "另一个账号"), main["id"]))
    for account, field in [(main, "password"), (other, "other_password")]:
        password = data.get(field)
        if (not account or not account["password_hash"] or not isinstance(password, str)
                or len(password) > 128 or not check_password_hash(account["password_hash"], password)):
            db.execute("INSERT INTO login_failures VALUES(?,unixepoch())", (source,))
            db.commit()
            raise InvalidInput("请检查两个账号的密码，纯微信账号需先设置密码")
    uid, old = main["id"], other["id"]
    if other["role"] != "personal":
        raise InvalidInput("请先使用另一个账号退出原家庭，处理好个人数据")
    if one("""SELECT 1 FROM wechat_identities a JOIN wechat_identities b ON a.app_id=b.app_id
              WHERE a.user_id=? AND b.user_id=?""", (uid, old)):
        raise InvalidInput("两个账号在同一微信入口已有绑定，请先解除不再使用的绑定")
    if data.get("copy"):
        raise InvalidInput("请在账本数据中单独处理归档记录")
    hid = other["household_id"]
    identities = rows("SELECT * FROM wechat_identities WHERE user_id IN (?,?) ORDER BY app_id", (uid, old))
    version = revision([uid, old, main["auth_version"], other["auth_version"], identities])
    if not data.get("revision"):
        return done(revision=version, primary=main["username"], secondary=other["username"],
                    wechat=sum(r["user_id"] == old for r in identities))
    if version != data["revision"] or data.get("confirm") is not True:
        return jsonify(error="账号已变化，请重新核对"), 409
    db.execute("UPDATE wechat_identities SET user_id=? WHERE user_id=?", (uid, old))
    db.execute("UPDATE archived_books SET owner=? WHERE owner=?", (uid, old))
    db.execute("UPDATE households SET name=? WHERE id=?", ("原账号 · " + other["username"], hid))
    db.execute("INSERT INTO archived_books VALUES(?,?)", (hid, uid))
    db.execute("UPDATE exit_packages SET user_id=? WHERE user_id=?", (uid, old))
    db.execute("DELETE FROM recovery_codes WHERE user_id=?", (old,))
    db.execute("UPDATE join_requests SET status='cancelled' WHERE user_id=? AND status='pending'", (old,))
    db.execute("UPDATE users SET enabled=0,password_hash='',auth_version=auth_version+1 WHERE id=?", (old,))
    db.execute("UPDATE users SET auth_version=auth_version+1 WHERE id=?", (uid,))
    event(history_id(uid), "合并本人账号", old)
    return refresh_login()

@bp.post("/api/me/archives/<int:hid>/restore")
def restore_archive(hid):
    """Prepare a former account's records for the ordinary household review process."""
    uid = session["user_id"]
    if not one("""SELECT 1 FROM archived_books a JOIN personal_books p ON p.household_id=a.household_id
                  WHERE a.household_id=? AND a.owner=? AND p.user_id<>?""", (hid, uid, uid)):
        return forbidden()
    if one("SELECT 1 FROM import_origins WHERE kind='archive' AND origin=?", (str(hid),)):
        return done()
    book = personal(uid)
    target = book["household_id"]
    items = records(hid)
    accounts = rows("SELECT id,name,type,balance FROM accounts WHERE household_id=? AND historical=0 ORDER BY id", (hid,))
    assets = rows("SELECT * FROM assets WHERE household_id=? ORDER BY id", (hid,))
    active = [i for i in items if i["affects_balance"]]
    seen = known(target)
    if any(i["origin"] in seen for i in active):
        raise InvalidInput("发现重复流水，请保留原归档")
    copy_records(active, target, book["member_id"], uid, balances=accounts, notes=True)
    copy_records([i for i in items if not i["affects_balance"]], target, book["member_id"], uid, notes=True)
    db = get_db()
    for a in assets:
        db.execute("INSERT INTO assets(household_id,name,type,amount,note,owner_id) VALUES(?,?,?,?,?,?)",
                   (target, a["name"], a["type"], a["amount"], a["note"], uid))
    db.execute("INSERT INTO import_origins VALUES(?,?,?,?,NULL)", (target, "archive", str(hid), hid))
    if current_family(uid):
        offer_history(uid)
    return done()
