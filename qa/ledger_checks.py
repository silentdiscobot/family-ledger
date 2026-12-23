"""Run from the repository root with python -m unittest -v qa.ledger_checks.

Every test gets a fresh temporary SQLite file. Failures describe expectations,
including product decisions to review. No requests go to a running service.
"""
import csv
import gzip
import io
import json
import random
import re
import secrets
import shutil
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from docx import Document
from openpyxl import load_workbook
from PIL import Image, ImageChops, ImageSequence

import app as ledger
from ledger_logs import DailyLogs


class LedgerChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = ExitStack()
        cls.addClassCleanup(env.close)
        cls.root = Path(env.enter_context(tempfile.TemporaryDirectory(prefix="ledger-qa-")))
        cls.base = cls.root / "base.db"
        env.enter_context(patch.object(ledger, "DB_PATH", cls.base))
        env.enter_context(patch.dict(ledger.app.config, TESTING=True,
                                     PROPAGATE_EXCEPTIONS=False, SECRET_KEY=secrets.token_hex(32)))
        env.enter_context(patch.object(ledger.app, "log_exception"))
        ledger.init_db()
        cls.password = secrets.token_urlsafe(20)
        hashed = ledger.generate_password_hash(cls.password)
        with closing(sqlite3.connect(cls.base)) as db, db:
            db.execute("UPDATE users SET password_hash=?", (hashed,))
            for household, name in [(2, "青竹"), (3, "海棠")]:
                db.execute("INSERT INTO households VALUES(?,?,?)", (household, name, "2024-01-01"))
                owner = ledger.seed_household_defaults(db, household, "明明")
                for role in ["household_admin", "viewer", "editor"]:
                    member = owner
                    if role != "household_admin":
                        member = db.execute("INSERT INTO members(household_id,name) VALUES(?,?)",
                                            (household, role)).lastrowid
                    db.execute("""INSERT INTO users (household_id,username,password_hash,
                                  display_name,member_id,role,created_at) VALUES(?,?,?,?,?,?,?)""",
                               (household, role + str(household), hashed, "测试", member, role, "2024-01-01"))

    def setUp(self):
        self.path = self.root / (self._testMethodName + ".db")
        self.logs = DailyLogs(self.root / self._testMethodName)
        log_patch = patch.dict(ledger.app.extensions, ledger_logs=self.logs)
        log_patch.start()
        self.addCleanup(log_patch.stop)
        shutil.copyfile(self.base, self.path)
        p = patch.object(ledger, "DB_PATH", self.path)
        p.start()
        self.addCleanup(p.stop)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.c = self.client()
        self.bank, self.wallet, self.card, self.cash = [
            r[0] for r in self.db.execute("SELECT id FROM accounts WHERE household_id=2 ORDER BY id")]
        self.cats = dict(self.db.execute("SELECT name,id FROM categories WHERE household_id=2"))
        self.member = self.scalar("SELECT min(id) FROM members WHERE household_id=2")
        self.tx = dict(type="expense", amount=10, account_id=self.bank, member_id=self.member,
                       category_id=self.cats["餐饮"], occurred_on="2024-02-29", note="午餐")
        self.transfer = dict(self.tx, type="transfer", category_id=None, to_account_id=self.wallet, note="充值")
        self.rec = dict(self.tx, name="月费", day_of_month=15)

    def scalar(self, sql):
        return self.db.execute(sql).fetchone()[0]

    def client(self, name="household_admin2"):
        user = self.db.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone()
        client = ledger.app.test_client()
        with client.session_transaction() as s:
            for key in ("username", "display_name", "member_id", "household_id", "role"):
                s[key] = user[key]
            s.update(user_id=user["id"], last_active_at=datetime.now().isoformat(),
                     auth_version=user["auth_version"], csrf=secrets.token_urlsafe(32))
            client.environ_base["HTTP_X_CSRF_TOKEN"] = s["csrf"]
        return client

    def add(self, **changes):
        r = self.c.post("/api/transactions", json={**self.tx, **changes})
        self.assertEqual(r.status_code, 201)
        return r.json["id"]

    def balances(self, client=None):
        rows = (client or self.c).get("/api/bootstrap").json["accounts"]
        return [round(r["balance"], 2) for r in rows]

    def summary(self, month="2024-02"):
        return self.c.get("/api/summary", query_string={"month": month}).json

    def reject(self, response):
        self.assertIn(response.status_code, (400, 409, 422), "expected a validation response")

    def test_guest_pages_and_api(self):
        guest = ledger.app.test_client()
        self.assertEqual(guest.get("/admin").location, "/adminlogin")
        for url in ("/api/bootstrap", "/api/summary", "/api/transactions", "/api/export/transactions.csv"):
            self.assertEqual(guest.get(url).status_code, 401)

    def test_category_color_updates_household_statistics(self):
        self.add()
        category = self.cats["餐饮"]
        endpoint = f"/api/categories/{category}"
        self.assertEqual(self.client("viewer2").patch(endpoint, json={"color": "#ec4899"}).status_code, 403)
        foreign = self.scalar("SELECT min(id) FROM categories WHERE household_id=3")
        self.assertEqual(self.c.patch(f"/api/categories/{foreign}", json={"color": "#ec4899"}).status_code, 404)
        self.assertEqual(self.c.patch(endpoint, json={"color": "red"}).status_code, 400)
        self.assertEqual(self.c.patch(endpoint, json={}).status_code, 400)
        self.assertEqual(self.client("editor2").patch(endpoint, json={"color": "#ec4899"}).status_code, 403)
        self.assertEqual(self.c.patch(endpoint, json={"color": "#ec4899"}).status_code, 200)
        categories = self.c.get("/api/bootstrap").json["categories"]
        self.assertEqual(next(row for row in categories if row["id"] == category)["color"], "#ec4899")
        summary = self.summary()
        expense = next(row for row in summary["categoryTotals"] if row["category"] == "餐饮")
        self.assertEqual(expense["color"], "#ec4899")
        self.assertEqual(expense["total"], 10)

    def test_api_login_logout(self):
        client = ledger.app.test_client()
        r = client.post("/api/login", json={"username": "editor2", "password": self.password})
        self.assertEqual(r.json["role"], "editor")
        self.assertNotIn("password_hash", r.json)
        self.assertEqual(client.get("/api/summary").status_code, 200)
        self.assertEqual(client.post("/api/logout", headers={"X-CSRF-Token": r.json["csrf"]}).status_code, 200)
        self.assertEqual(client.get("/api/summary").status_code, 401)

    def test_form_login_routes(self):
        with patch.object(ledger, "make_captcha_code", return_value="TEST"):
            for page, user, target in [("/login", "editor2", "/mobile"), ("/adminlogin", "admin", "/admin")]:
                client = ledger.app.test_client()
                form = client.get(page)
                self.assertEqual(form.status_code, 200)
                csrf = re.search(r'name="_csrf" value="([^"]+)"', form.text)[1]
                if page == "/login":
                    self.assertIn("/static/login-rabbit-coin-v1.png", form.text)
                    with closing(client.get("/static/login-rabbit-coin-v1.png")) as mascot:
                        self.assertEqual(mascot.status_code, 200)
                        self.assertEqual(mascot.mimetype, "image/png")
                        self.assertIn("immutable", mascot.headers["Cache-Control"])
                self.assertEqual(client.get("/captcha.svg").mimetype, "image/svg+xml")
                icon = client.get("/favicon.ico")
                self.assertEqual(icon.status_code, 204)
                self.assertNotIn("Set-Cookie", icon.headers)
                r = client.post(page, data=dict(username=user, password=self.password, captcha="TEST", _csrf=csrf))
                self.assertEqual(r.location, target)
                self.assertEqual(client.get(target).status_code, 200)

    def test_recovery_form_requires_failed_password_login(self):
        client = ledger.app.test_client()
        label = "使用恢复码找回账号"
        for page in ("/login", "/login?expired=1", "/login?method=wechat&wechat_error=failed", "/adminlogin"):
            self.assertNotIn(label, client.get(page).text)
        with client.session_transaction() as state:
            fields = dict(_csrf=state["csrf"], username="editor2", password="bad-password", captcha="TEST")
        with patch.object(ledger, "make_captcha_code", return_value="TEST"):
            self.assertNotIn(label, client.post("/login", data=fields).text)
            client.get("/captcha.svg")
            self.assertIn(label, client.post("/login", data=fields).text)
            self.assertNotIn(label, client.get("/login").text)
            client.get("/captcha.svg")
            with patch.object(ledger, "authenticate", return_value=(None,429)):
                self.assertNotIn(label, client.post("/login", data=fields).text)
        errors = self.log_rows(self.logs.errors)
        self.assertEqual([r["error"] for r in errors], ["invalid_captcha","invalid_credentials","login_rate_limited"])
        self.assertNotIn("bad-password", str(errors))

    def log_rows(self, folder):
        return [json.loads(line) for p in sorted(folder.glob("*.log"))
                for line in p.read_text(encoding="utf-8").splitlines()]

    def test_log_coverage_and_redaction(self):
        response = self.c.get("/mobile")
        self.c.get("/join/privateinvite?token=privatequery")
        self.add(note="privatenote")
        self.reject(self.c.post("/api/transactions",json={"note":"privateinvalid"}))
        self.c.get("/privateunknown")
        with patch.object(ledger, "transaction_select", side_effect=RuntimeError("privateexception")):
            self.assertEqual(self.c.get("/api/transactions").status_code, 500)
        access = self.log_rows(self.logs.access)
        errors = self.log_rows(self.logs.errors)
        self.assertEqual([r["status"] for r in access], [200,302,201,400,404,500])
        self.assertEqual(errors, access[-3:])
        self.assertEqual(response.headers["X-Request-ID"], access[0]["request_id"])
        self.assertEqual(access[1]["route"], "/join/<code>")
        self.assertEqual(access[2]["household_id"], 2)
        self.assertEqual(errors[-1]["error"], "RuntimeError")
        self.assertTrue(errors[-1]["trace"])
        self.assertNotIn("private", str(access))

    def test_daily_log_archives(self):
        today = datetime.now().date()
        self.logs.archive(today)
        for folder in (self.logs.access,self.logs.errors):
            for days in (1,3):
                (folder / f"{today-timedelta(days=days)}.log").write_bytes(b"first\nsecond\n")
        self.logs.archive(today)
        self.logs.archive(today)
        for folder in (self.logs.access,self.logs.errors):
            self.assertEqual(list(folder.glob("*.log")), [folder / f"{today}.log"])
            self.assertEqual(len(list(folder.glob("*.gz"))),2)
            for path in folder.glob("*.gz"):
                self.assertEqual(gzip.decompress(path.read_bytes()), b"first\nsecond\n")

    def test_admin_login_is_separate_from_family_api(self):
        client = ledger.app.test_client()
        with patch.object(ledger, "make_captcha_code", return_value="TEST"):
            form = client.get("/adminlogin")
            csrf = re.search(r'name="_csrf" value="([^"]+)"', form.text)[1]
            client.get("/captcha.svg")
            result = client.post("/adminlogin", data=dict(username="editor2", password=self.password,
                                                           _csrf=csrf, captcha="TEST"))
        self.assertEqual(result.location, "/login")
        self.assertEqual(client.get("/api/admin/bootstrap").status_code, 401)
        api = client.post("/api/login", json=dict(username="admin", password=self.password))
        self.assertEqual(api.status_code, 403)
        self.assertNotIn("超级管理员", api.json["error"])

    def test_wechat_login_unconfigured_keeps_account_login(self):
        with patch.dict(ledger.app.config, WECHAT_APP_ID="", WECHAT_APP_SECRET="", WECHAT_OA_APP_ID="", WECHAT_OA_APP_SECRET="", WECHAT_CALLBACK_URL=""):
            client = ledger.app.test_client()
            page = client.get("/login?method=wechat")
            self.assertIn("微信登录暂未启用", page.text)
            self.assertIn("账号登录", page.text)
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            response = client.post("/login/wechat", data={"_csrf": csrf})
            self.assertIn("wechat_error=unavailable", response.location)
            self.assertIn("name=\"username\"", client.get("/login?method=account").text)

    def test_wechat_website_authorization_binding_and_login(self):
        config = dict(WECHAT_APP_ID="wx-test-web", WECHAT_APP_SECRET="test-secret", WECHAT_CALLBACK_URL="https://ledger.example.test/login/wechat/callback")
        token = json.dumps({"access_token": "mock-token", "openid": "test-openid", "scope": "snsapi_login"}).encode()
        with patch.dict(ledger.app.config, config), patch.object(ledger, "make_captcha_code", return_value="TEST"), \
                patch.object(ledger, "urlopen", side_effect=lambda *args, **kwargs: io.BytesIO(token)) as exchange:
            client = ledger.app.test_client()
            page = client.get("/login?method=wechat")
            self.assertIn("开启微信扫码", page.text)
            self.assertNotIn(config["WECHAT_APP_SECRET"], page.text)
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            self.assertEqual(client.post("/login/wechat", data={"_csrf": "wrong"}).status_code, 303)
            start = client.post("/login/wechat", data={"_csrf": csrf})
            authorization = urlsplit(start.location)
            query = parse_qs(authorization.query)
            self.assertEqual(authorization.netloc, "open.weixin.qq.com")
            self.assertEqual(authorization.path, "/connect/qrconnect")
            self.assertEqual(query["scope"], ["snsapi_login"])
            self.assertEqual(query["redirect_uri"], [config["WECHAT_CALLBACK_URL"]])
            self.assertNotIn(config["WECHAT_APP_SECRET"], start.location)
            state = query["state"][0]
            wrong = client.get("/login/wechat/callback?code=mock&state=" + "f" * 64)
            self.assertIn("wechat_error=expired", wrong.location)
            exchange.assert_not_called()
            callback = client.get("/login/wechat/callback", query_string={"code": "mock-code", "state": state})
            self.assertIn("method=wechat", callback.location)
            self.assertEqual(exchange.call_count, 1)
            token_url = urlsplit(exchange.call_args.args[0])
            self.assertEqual(token_url.netloc, "api.weixin.qq.com")
            self.assertEqual(token_url.path, "/sns/oauth2/access_token")
            self.assertEqual(parse_qs(token_url.query)["code"], ["mock-code"])
            replay = client.get("/login/wechat/callback", query_string={"code": "mock-code", "state": state})
            self.assertIn("wechat_error=expired", replay.location)
            self.assertEqual(exchange.call_count, 1)
            binding = client.get(callback.location)
            self.assertIn("微信授权成功", binding.text)
            self.assertIn('name="bind_wechat"', binding.text)
            bind_csrf = re.search(r'name="_csrf" value="([^"]+)"', binding.text)[1]
            client.get("/captcha.svg")
            bound = client.post("/login?method=wechat", data={"username": "editor2", "password": self.password,
                                "captcha": "TEST", "_csrf": bind_csrf, "bind_wechat": "1"})
            self.assertEqual(bound.location, "/mobile")
            bootstrap = client.get("/api/bootstrap").json
            self.assertEqual(bootstrap["currentUser"]["household_id"], 2)
            self.assertTrue(bootstrap["currentUser"]["wechat_bound"])
            self.assertEqual(self.scalar("SELECT count(*) FROM wechat_identities"), 1)
            another = ledger.app.test_client()
            page = another.get("/login?method=wechat")
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            start = another.post("/login/wechat", data={"_csrf": csrf})
            state = parse_qs(urlsplit(start.location).query)["state"][0]
            callback = another.get("/login/wechat/callback", query_string={"code": "next-code", "state": state})
            self.assertEqual(callback.location, "/mobile")
            self.assertEqual(another.get("/api/bootstrap").json["currentUser"]["username"], "editor2")

    def test_wechat_official_account_only_inside_wechat(self):
        config = dict(WECHAT_OA_APP_ID="wx-test-oa", WECHAT_OA_APP_SECRET="oa-secret", WECHAT_APP_ID="wx-test-web",
                      WECHAT_APP_SECRET="web-secret", WECHAT_CALLBACK_URL="https://ledger.example.test/login/wechat/callback")
        with patch.dict(ledger.app.config, config):
            client = ledger.app.test_client()
            page = client.get("/login?method=wechat", headers={"User-Agent": "Mozilla/5.0 MicroMessenger/8.0"})
            self.assertIn("微信授权登录", page.text)
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            start = client.post("/login/wechat", data={"_csrf": csrf}, headers={"User-Agent": "MicroMessenger/8.0"})
            parts = urlsplit(start.location)
            self.assertEqual(parts.path, "/connect/oauth2/authorize")
            self.assertEqual(parse_qs(parts.query)["scope"], ["snsapi_base"])
            self.assertEqual(parse_qs(parts.query)["appid"], ["wx-test-oa"])
            with patch.dict(ledger.app.config, WECHAT_APP_ID="", WECHAT_APP_SECRET=""):
                outside = client.get("/login?method=wechat", headers={"User-Agent": "Mozilla/5.0"})
                self.assertIn("请在微信内打开", outside.text)
                self.assertNotIn("尚未配置", outside.text)

    def test_wechat_disabled_identity_cannot_login_or_rebind(self):
        uid = self.scalar("SELECT id FROM users WHERE username='editor2'")
        with self.db:
            self.db.execute("INSERT INTO wechat_identities(app_id,openid,user_id) VALUES(?,?,?)", ("wx-test-web", "linked-openid", uid))
            self.db.execute("UPDATE users SET enabled=0 WHERE id=?", (uid,))
        with patch.dict(ledger.app.config, WECHAT_APP_ID="wx-test-web", WECHAT_APP_SECRET="test-secret",
                        WECHAT_CALLBACK_URL="https://ledger.example.test/login/wechat/callback"), \
                patch.object(ledger, "exchange_wechat_code", return_value="linked-openid"):
            client = ledger.app.test_client()
            page = client.get("/login?method=wechat")
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            start = client.post("/login/wechat", data={"_csrf": csrf})
            state = parse_qs(urlsplit(start.location).query)["state"][0]
            callback = client.get("/login/wechat/callback", query_string={"code": "mock", "state": state})
            self.assertIn("wechat_error=disabled", callback.location)
            self.assertNotIn('name="bind_wechat"', client.get(callback.location).text)
            self.assertEqual(client.get("/api/bootstrap").status_code, 401)

    def test_wechat_binding_cannot_claim_identity_bound_concurrently(self):
        config = dict(WECHAT_APP_ID="wx-test-web", WECHAT_APP_SECRET="test-secret", WECHAT_CALLBACK_URL="https://ledger.example.test/login/wechat/callback")
        with patch.dict(ledger.app.config, config), patch.object(ledger, "make_captcha_code", return_value="TEST"), \
                patch.object(ledger, "exchange_wechat_code", return_value="race-openid"):
            client = ledger.app.test_client()
            page = client.get("/login?method=wechat")
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            start = client.post("/login/wechat", data={"_csrf": csrf})
            state = parse_qs(urlsplit(start.location).query)["state"][0]
            callback = client.get("/login/wechat/callback", query_string={"code": "mock", "state": state})
            binding = client.get(callback.location)
            self.assertIn('name="bind_wechat"', binding.text)
            uid = self.scalar("SELECT id FROM users WHERE username='editor3'")
            with self.db:
                self.db.execute("INSERT INTO wechat_identities(app_id,openid,user_id) VALUES(?,?,?)", ("wx-test-web", "race-openid", uid))
            csrf = re.search(r'name="_csrf" value="([^"]+)"', binding.text)[1]
            client.get("/captcha.svg")
            result = client.post("/login?method=wechat", data={"username": "editor2", "password": self.password,
                                "captcha": "TEST", "_csrf": csrf, "bind_wechat": "1"})
            self.assertIn("该微信已关联其他账号", result.text)
            self.assertEqual(client.get("/api/bootstrap").status_code, 401)
            self.assertEqual(self.scalar("SELECT user_id FROM wechat_identities WHERE openid='race-openid'"), uid)

    def test_wechat_unlink_requires_own_password(self):
        uid = self.scalar("SELECT id FROM users WHERE username='editor2'")
        with self.db:
            self.db.execute("INSERT INTO wechat_identities(app_id,openid,user_id) VALUES(?,?,?)", ("wx-test", "openid", uid))
        owner = self.client("editor2")
        other_session = self.client("editor2")
        endpoint = f"/api/member-accounts/{uid}"
        self.assertEqual(self.c.patch(endpoint, json={"unlink_wechat": True}).status_code, 403)
        self.assertEqual(owner.patch(endpoint, json={"unlink_wechat": True}).status_code, 400)
        self.assertEqual(owner.patch(endpoint, json={"unlink_wechat": True, "current_password": self.password}).status_code, 200)
        self.assertEqual(self.scalar("SELECT count(*) FROM wechat_identities"), 0)
        self.assertFalse(owner.get("/api/bootstrap").json["currentUser"]["wechat_bound"])
        self.assertEqual(other_session.get("/api/bootstrap").status_code, 401)

    def test_anonymous_background_requests_preserve_login(self):
        client = ledger.app.test_client()
        with patch.object(ledger, "make_captcha_code", return_value="TEST"):
            page = client.get("/adminlogin")
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            client.get("/captcha.svg")
            self.assertEqual(client.get("/api/bootstrap").status_code, 401)
            self.assertEqual(client.get("/records").location, "/login")
            result = client.post("/adminlogin", data=dict(username="admin", password=self.password,
                                                      _csrf=csrf, captcha="TEST"))
            self.assertEqual(result.location, "/admin")

    def test_stale_login_form_recovers_without_authenticating(self):
        client = ledger.app.test_client()
        old_form = client.get("/adminlogin")
        token = re.search(r'name="_csrf" value="([^"]+)"', old_form.text)[1]
        with patch.dict(ledger.app.config, SECRET_KEY=secrets.token_hex(32)), patch.object(ledger, "authenticate") as auth:
            result = client.post("/adminlogin", data={"_csrf": token}, follow_redirects=True)
            auth.assert_not_called()
            self.assertEqual(result.history[0].status_code, 303)
            self.assertEqual(result.request.path, "/adminlogin")
            self.assertEqual(result.mimetype, "text/html")
            self.assertIn("登录页已更新", result.text)
            self.assertNotEqual(re.search(r'name="_csrf" value="([^"]+)"', result.text)[1], token)

    def test_idle_expiration(self):
        with self.c.session_transaction() as s:
            s["last_active_at"] = (datetime.now() - timedelta(minutes=31)).isoformat()
        self.assertEqual(self.c.get("/api/bootstrap").status_code, 401)

    def test_viewer_read_only(self):
        client = self.client("viewer2")
        self.assertEqual(client.get("/api/summary").status_code, 200)
        for path in ("transactions", "text-transactions", "budgets", "accounts", "categories",
                     "members", "member-accounts", "households", "recurring", "assets", "import/transactions"):
            self.assertEqual(client.post("/api/" + path, json={}).status_code, 403, path)
        self.assertEqual(client.delete("/api/transactions/1").status_code, 403)

    def test_editor_and_admin_roles(self):
        editor = self.client("editor2")
        self.assertEqual(editor.post("/api/transactions", json=dict(self.tx,member_id=editor.get("/api/me").json["family"]["member_id"])).status_code, 201)
        self.assertEqual(editor.post("/api/members", json={"name": "小小"}).status_code, 403)
        self.assertEqual(self.c.post("/api/members", json={"name": "小小"}).status_code, 201)
        self.assertEqual(self.c.get("/api/admin/bootstrap").status_code, 403)
        self.assertEqual(self.client("admin").get("/api/admin/bootstrap").status_code, 200)

    def test_independent_books(self):
        self.add()
        other = self.client("household_admin3")
        self.assertEqual(other.get("/api/transactions").json, [])
        self.assertEqual(other.get("/api/summary?month=2024-02").json["expense"], 0)
        self.assertEqual(self.balances(other), [0, 0, 0, 0])

    def test_account_removal_ends_session(self):
        editor = self.client("editor2")
        uid = self.scalar("SELECT id FROM users WHERE username='editor2'")
        self.assertEqual(self.c.delete(f"/api/member-accounts/{uid}").status_code, 200)
        self.assertEqual(editor.get("/api/bootstrap").status_code, 401)

    def test_own_account_edit_and_password_change(self):
        viewer = self.client("viewer2")
        user = viewer.get("/api/bootstrap").json["currentUser"]
        endpoint = f"/api/member-accounts/{user['id']}"
        other_session = self.client("viewer2")
        self.assertEqual(viewer.patch(endpoint, json={"display_name": "小竹"}).status_code, 200)
        self.assertEqual(viewer.patch(endpoint, json={"role": "household_admin"}).status_code, 403)
        self.assertEqual(viewer.patch(endpoint, json={"password": "new-password-123"}).status_code, 400)
        self.assertEqual(viewer.patch(endpoint, json={"username": "NewViewer", "password": "new-password-123",
                                                     "current_password": self.password}).status_code, 200)
        self.assertEqual(viewer.get("/api/bootstrap").json["currentUser"]["username"], "NewViewer")
        self.assertEqual(other_session.get("/api/bootstrap").status_code, 401)
        self.assertEqual(ledger.app.test_client().post("/api/login", json={"username": "NewViewer", "password": "new-password-123"}).status_code, 200)

    def test_family_admin_edit_permissions_and_password_reset(self):
        editor = self.client("editor2")
        user = editor.get("/api/bootstrap").json["currentUser"]
        foreign_id = self.scalar("SELECT id FROM users WHERE username='editor3'")
        foreign_member = self.scalar("SELECT member_id FROM users WHERE id=" + str(foreign_id))
        endpoint = f"/api/member-accounts/{user['id']}"
        self.assertEqual(editor.patch(f"/api/member-accounts/{foreign_id}", json={"display_name": "越权"}).status_code, 403)
        self.assertEqual(self.c.patch(f"/api/member-accounts/{foreign_id}", json={"display_name": "越权"}).status_code, 404)
        self.assertEqual(self.c.patch(endpoint, json={"member_id": foreign_member}).status_code, 403)
        self.assertEqual(self.c.patch(endpoint, json={"password": "admin-reset-123", "role": "viewer"}).status_code, 403)
        self.assertEqual(self.c.patch(endpoint, json={"role": "viewer"}).status_code, 200)
        self.assertEqual(editor.get("/api/bootstrap").status_code, 401)
        self.assertEqual(ledger.app.test_client().post("/api/login", json={"username": "editor2", "password": self.password}).json["role"], "viewer")

    def test_family_member_edit_permissions(self):
        viewer = self.client("viewer2")
        member_id = viewer.get("/api/bootstrap").json["currentUser"]["member_id"]
        endpoint = f"/api/members/{member_id}"
        self.assertEqual(viewer.patch(endpoint, json={"name": "新成员名"}).status_code, 200)
        self.assertEqual(viewer.patch(endpoint, json={"role": "管理员"}).status_code, 403)
        self.assertEqual(viewer.patch(f"/api/members/{self.member}", json={"name": "越权"}).status_code, 403)
        self.assertEqual(self.c.patch(endpoint, json={"name": "家庭成员", "role": "成员"}).status_code, 200)
        foreign = self.scalar("SELECT min(id) FROM members WHERE household_id=3")
        self.assertEqual(self.c.patch(f"/api/members/{foreign}", json={"name": "越权"}).status_code, 404)

    def test_home_image_loads_and_can_be_cached(self):
        page = self.c.get("/")
        self.assertIn("/static/home-rabbit-still-clear-v2.png", page.text)
        self.assertIn("青竹", page.text)
        self.assertIn('<span class="home-welcome">欢迎访问</span>', page.text)
        self.assertIn('<span class="home-name">兜乐兔账本</span>', page.text)
        self.assertIn('lang="en">DollaTU</p>', page.text)
        self.assertIn('兜里有数，生活有乐!', page.text)
        self.assertIn("no-store", page.headers["Cache-Control"])
        with closing(self.c.get("/static/home-rabbit-still-clear-v2.png")) as image:
            self.assertEqual(image.status_code, 200)
            self.assertEqual(image.mimetype, "image/png")
            self.assertIn("immutable", image.headers["Cache-Control"])
            self.assertLess(len(image.data), 200_000)
        with closing(self.c.get("/static/home-rabbit-1-clear-v2.webp")) as animation:
            self.assertEqual(animation.status_code, 200)
            self.assertEqual(animation.mimetype, "image/webp")
            self.assertIn("immutable", animation.headers["Cache-Control"])

    def test_home_rabbit_preserves_original_visible_colors_and_animation(self):
        static = ledger.BASE_DIR / "static"
        sources = [("home-rabbit-still.png", "home-rabbit-still-clear-v2.png")]
        sources.extend((f"home-rabbit-{index}.gif", f"home-rabbit-{index}-clear-v2.webp") for index in range(1, 5))
        for source_name, rendered_name in sources:
            with self.subTest(asset=rendered_name), Image.open(ledger.BASE_DIR / "qa" / "image-references" / source_name) as original, Image.open(static / rendered_name) as rendered:
                self.assertEqual(original.size, rendered.size)
                self.assertEqual(original.n_frames, rendered.n_frames)
                for index, frame in enumerate(ImageSequence.Iterator(rendered)):
                    original.seek(index)
                    rgba = frame.convert("RGBA")
                    alpha = rgba.getchannel("A")
                    self.assertEqual(alpha.getextrema(), (0, 255))
                    # The original artwork is centered, with empty side margins.
                    # Checkerboard residue used to leave opaque pixels in those margins.
                    self.assertIsNone(alpha.crop((0, 0, 100, rgba.height)).getbbox())
                    self.assertIsNone(alpha.crop((rgba.width - 100, 0, rgba.width, rgba.height)).getbbox())
                    difference = ImageChops.difference(original.convert("RGB"), rgba.convert("RGB"))
                    self.assertIsNone(ImageChops.multiply(difference, alpha.convert("RGB")).getbbox(), f"frame {index}")
                    self.assertEqual(original.info.get("duration"), frame.info.get("duration"))

    def test_entry_images_are_lossless_static_and_cached(self):
        static = ledger.BASE_DIR / "static"
        sources = [
            ("home-rabbit-4-clear-v2.webp", "entry-rabbit-text.webp"),
            ("home-rabbit-still-clear-v2.png", "entry-rabbit-import.webp"),
            ("login-rabbit-coin-v1.png", "entry-rabbit-manual.webp"),
        ]
        html = self.c.get("/mobile").text
        self.assertIn("entry-rabbit-text.webp", html)
        for source, target in sources:
            with Image.open(static / source) as original, Image.open(static / target) as optimized:
                self.assertEqual(optimized.n_frames, 1)
                self.assertEqual(original.size, optimized.size)
                self.assertEqual(original.convert("RGBA").tobytes(), optimized.convert("RGBA").tobytes())
            with closing(self.c.get("/static/" + target)) as asset:
                self.assertIn("immutable", asset.headers["Cache-Control"])
                self.assertLess(len(asset.data), 100_000)

    def test_no_deletion_of_active_member_identity(self):
        self.reject(self.c.delete(f"/api/members/{self.member}"))

    def test_member_with_transactions_protected(self):
        self.add()
        self.assertEqual(self.c.delete(f"/api/members/{self.member}").status_code, 409)

    def test_platform_cannot_delete_household(self):
        self.add()
        status = self.client("admin").delete("/api/households/2").status_code
        self.assertEqual(status, 409)
        self.assertEqual(self.scalar("SELECT count(*) FROM transactions WHERE household_id=2"), 1)

    def test_mobile_ledger_and_desktop_removal(self):
        for path in ("/", "/mobile", "/home", "/dashboard", "/?desktop=1"):
            page = self.c.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn("mobile.js", page.text)
            self.assertIn('data-module-target="home"', page.text)
            self.assertNotIn("static/app.js", page.text)
            bills = page.text.split('data-module="bills">', 1)[1].split('data-module="settings">', 1)[0]
            for marker in ('id="mRecords"', 'data-export-open', 'id="recordExportDialog"', '<form data-export>'):
                self.assertIn(marker, bills)
            for marker in ('data-create-record', 'mRecurringList', 'mAssetList', 'data-subtab='):
                self.assertNotIn(marker, bills)
            self.assertNotIn('data-subtab="overview"', page.text)
            self.assertIn('id="mImportForm"', page.text.split('data-module="entry">', 1)[1].split('data-module="bills">', 1)[0])
        self.assertEqual(self.c.get("/records").location, "/dashboard#records")
        self.assertEqual(self.c.get("/static/app.js").status_code, 404)
        self.assertEqual(self.c.get("/entry").status_code, 404)

    def test_round_trip_edit_and_delete(self):
        key = self.add()
        self.assertEqual(self.balances(), [-10, 0, 0, 0])
        url = f"/api/transactions/{key}"
        self.assertEqual(self.c.patch(url, json=self.transfer).status_code, 200)
        self.assertEqual(self.balances(), [-10, 10, 0, 0])
        income = dict(self.tx, amount=52.33, account_id=self.cash, type="income", category_id=self.cats["工资"])
        self.assertEqual(self.c.patch(url, json=income).status_code, 200)
        self.assertEqual(self.balances(), [0, 0, 0, 52.33])
        self.assertEqual(self.c.delete(url).status_code, 200)
        self.assertEqual(self.balances(), [0, 0, 0, 0])
        self.assertEqual(self.c.delete(url).status_code, 404)

    def test_month_cutoff_summary_and_transfer(self):
        self.add()
        self.add(type="income", amount=100, category_id=self.cats["工资"], occurred_on="2024-02-01")
        self.add(**self.transfer)
        self.add(occurred_on="2024-03-01")
        self.add(occurred_on="2024-01-31")
        s = self.summary()
        self.assertEqual((s["income"], s["expense"], s["net"]), (100, 10, 90))
        self.assertEqual(sum(x["expense"] for x in s["memberTotals"]), 10)
        self.assertEqual(s["netWorth"], 70)

    def test_statistics_periods_and_cross_year_week(self):
        for day, value in [("2024-12-29", 40), ("2024-12-30", 1.21), ("2025-01-01", 2.07),
                           ("2025-01-05", 5), ("2025-01-06", 10), ("2025-02-01", 8)]:
            self.add(occurred_on=day, amount=value)
        self.add(occurred_on="2025-01-01", type="income", amount=100, category_id=self.cats["工资"])
        self.add(**dict(self.transfer, occurred_on="2025-01-01"))
        for period, first, last, expense, count in [
            ("year", "2025-01-01", "2025-12-31", 25.07, 6),
            ("month", "2025-01-01", "2025-01-31", 17.07, 5),
            ("week", "2024-12-30", "2025-01-05", 8.28, 5),
            ("day", "2025-01-01", "2025-01-01", 2.07, 3)
        ]:
            with self.subTest(period=period):
                query = {"period": period, "date": "2025-01-01"}
                summary = self.c.get("/api/summary", query_string=query).json
                self.assertEqual((summary["period"], summary["start"], summary["end"]), (period, first, last))
                self.assertEqual((summary["income"], summary["expense"]), (100, expense))
                self.assertEqual(summary["net"], round(100 - expense, 2))
                self.assertEqual(len(summary["recent"]), count)
                self.assertEqual(sum(x["expense"] for x in summary["memberTotals"]), expense)
                self.assertEqual(sum(x["total"] for x in summary["categoryTotals"] if x["type"] == "expense"), expense)
                self.assertTrue(all(first <= x["occurred_on"] <= last for x in summary["trend"]))
                self.assertEqual(len(self.c.get("/api/transactions", query_string=query).json), count)
                self.assertEqual(self.client("household_admin3").get("/api/summary", query_string=query).json["expense"], 0)
        self.assertEqual(summary["periodNetWorth"], 56.72)
        self.assertEqual(summary["netWorth"], 33.72)

    def test_statistics_leap_day_and_bad_selectors(self):
        self.add()
        self.add(occurred_on="2024-03-01", amount=4)
        for period in ("month", "day"):
            result = self.c.get(f"/api/summary?period={period}&date=2024-02-29").json
            self.assertEqual((result["end"], result["expense"]), ("2024-02-29", 10))
        week = self.c.get("/api/summary?period=week&date=2024-02-29").json
        self.assertEqual((week["start"], week["end"], week["expense"]), ("2024-02-26", "2024-03-03", 14))
        for query in ["period=other", "period=day&date=2025-02-29", "period=year&date=9999-01-01",
                      "period=week&date=invalid", "period=day&date=9999-12-31"]:
            for path in ("/api/summary", "/api/transactions"):
                self.assertEqual(self.c.get(path + "?" + query).status_code, 400)

    def test_search_and_inclusive_dates(self):
        self.add(occurred_on="2024-03-01")
        key = self.add(note="面包早餐")
        r = self.c.get("/api/transactions", query_string=dict(q="面包", start="2024-02-29",
                       end="2024-02-29", member_id=self.member, type="expense", account_id=self.bank))
        self.assertEqual([t["id"] for t in r.json], [key])

    def test_partial_edit_retains_note_and_category(self):
        key = self.add()
        self.c.patch(f"/api/transactions/{key}", json={"amount": 8})
        row = self.c.get("/api/transactions").json[0]
        self.assertEqual((row["category_name"], row["note"]), ("餐饮", "午餐"))

    def test_overlapping_edits_reconcile(self):
        key = self.add()
        clients = [self.client(), self.client()]
        start = Barrier(2, timeout=5)

        def change(i):
            start.wait()
            return clients[i].patch(f"/api/transactions/{key}", json=dict(self.tx, version=1, amount=(20, 30)[i])).status_code

        with ThreadPoolExecutor(2) as pool:
            statuses = list(pool.map(change, [0, 1]))
        self.assertCountEqual(statuses, [200, 409])
        self.assertEqual(self.balances()[0], -self.summary()["expense"], str(statuses))
        self.assertEqual(self.client("editor2").delete(f"/api/transactions/{key}").status_code, 403)

    def test_balance_precision(self):
        self.add(amount=0.1)
        self.add(amount=0.2)
        self.assertEqual(self.summary()["expense"], 0.30)

    def test_create_transfer_requires_target(self):
        self.reject(self.c.post("/api/transactions", json=dict(self.transfer, to_account_id=None)))

    def test_create_transfer_different_accounts(self):
        self.reject(self.c.post("/api/transactions", json=dict(self.transfer, to_account_id=self.bank)))

    def test_non_transfer_ignores_hidden_target(self):
        self.add(to_account_id=self.wallet)
        self.assertIsNone(self.c.get("/api/transactions").json[0]["to_account_id"])

    def test_inbound_transfer_filter(self):
        self.add(**self.transfer)
        self.assertEqual(len(self.c.get(f"/api/transactions?account_id={self.wallet}").json), 1)

    def test_invalid_edit_preserves_balance(self):
        tid = self.add()
        self.reject(self.c.patch(f"/api/transactions/{tid}", json=dict(self.transfer, to_account_id=self.bank)))
        self.assertEqual(self.balances(), [-10, 0, 0, 0])

    def test_budget_update(self):
        for cat in (None, self.cats["教育"]):
            for amount in (500, 600):
                self.assertEqual(self.c.post("/api/budgets", json=dict(
                    month="2024-02", category_id=cat, amount=amount)).status_code, 200)
        self.assertEqual(self.summary()["budget"], 600)
        self.assertEqual(self.summary("2024-03")["budget"], 0)
        rows = self.c.get("/api/bootstrap?month=2024-02").json["budgets"]
        self.assertEqual([b["amount"] for b in rows], [600, 600])

    def test_negative_budget(self):
        self.reject(self.c.post("/api/budgets", json={"amount": -1, "month": "2024-12"}))

    def test_assets_liabilities_and_accounts(self):
        for kind, amount in (("asset", 4800), ("liability", 3000)):
            self.assertEqual(self.c.post("/api/assets", json=dict(
                name="测试", type=kind, amount=amount)).status_code, 201)
        self.add()
        self.assertEqual(self.summary()["netWorth"], 1790)

    def test_invalid_month_returns_validation_error(self):
        self.reject(self.c.get("/api/summary?month=2024-13"))

    def test_recurring_monthly(self):
        r = self.c.post("/api/recurring", json=self.rec)
        for month in ("2024-02", "2024-03"):
            resp = self.c.post(f"/api/recurring/{r.json['id']}/generate", json={"month": month})
            self.assertEqual(resp.json["occurred_on"], month + "-15")
        self.assertEqual(self.balances(), [-20, 0, 0, 0])

    def test_recurring_same_month_only_once(self):
        r = self.c.post("/api/recurring", json=self.rec)
        for _ in range(2):
            self.c.post(f"/api/recurring/{r.json['id']}/generate", json={"month": "2024-02"})
        self.assertEqual(self.summary()["expense"], 10)

    def test_recurring_paused(self):
        r = self.c.post("/api/recurring", json=dict(self.rec, active=False))
        self.c.post(f"/api/recurring/{r.json['id']}/generate", json={"month": "2024-02"})
        self.assertEqual(self.summary()["expense"], 0)

    def test_new_resources(self):
        for path, body in [("accounts", dict(name="零钱", balance=5.5)),
                           ("categories", dict(name="宠物", type="expense")),
                           ("members", dict(name="乐乐"))]:
            self.assertEqual(self.c.post("/api/" + path, json=body).status_code, 201)
            self.assertIn(body["name"], [r["name"] for r in self.c.get("/api/bootstrap").json[path]])
        self.assertEqual(self.summary()["netWorth"], 5.5)

    def test_household_lifecycle(self):
        admin = self.client("admin")
        data = dict(name="松柏", username="pine", password=self.password, display_name="小林")
        self.assertEqual(admin.post("/api/households", json=data).status_code, 201)
        self.assertEqual(admin.post("/api/households", json=data).status_code, 409)
        new = self.client("pine")
        self.assertEqual(new.patch("/api/household", json={"name": "云杉"}).status_code, 200)
        self.assertEqual(new.get("/api/bootstrap").json["household"]["name"], "云杉")
        self.assertEqual(self.balances(new), [0, 0, 0, 0])
        self.assertEqual(admin.delete("/api/households/1").status_code, 409)

    def test_super_admin_household_management_and_account_removal(self):
        admin = self.client("admin")
        self.add()
        data = dict(name="青竹", username="OtherOwner", password=self.password, display_name="新主人")
        self.assertEqual(admin.post("/api/households", json=data).status_code, 409)
        self.assertEqual(admin.patch("/api/households/2", json={"name": "新青竹"}).status_code, 403)
        self.assertEqual(self.c.patch("/api/household", json={"name": "海棠"}).status_code, 409)
        self.assertEqual(self.c.patch("/api/household", json={"name": "新青竹"}).status_code, 200)
        self.assertEqual(self.c.get("/api/bootstrap").json["household"]["name"], "新青竹")
        self.assertEqual(admin.post("/api/households/2/members", json={"name": "新成员"}).status_code, 403)
        member_id = self.c.post("/api/members", json={"name": "新管理员"}).json["id"]
        account = self.c.post("/api/member-accounts", json={
            "member_id": member_id, "role": "household_admin",
            "username": "OtherOwner", "display_name": "新主人", "password": self.password,
        })
        self.assertEqual(account.status_code, 201)
        user_id = account.json["id"]
        bootstrap = admin.get("/api/admin/bootstrap").json
        self.assertEqual(sum(h["id"] == 2 for h in bootstrap["households"]), 1)
        self.assertEqual(sum(u["household_id"] == 2 for u in bootstrap["householdAdmins"]), 2)
        self.assertEqual(next(u["member_name"] for u in bootstrap["users"] if u["id"] == user_id), "新管理员")
        other = self.client("OtherOwner")
        with self.db:
            self.db.execute("INSERT INTO wechat_identities VALUES (?,?,?)", ("test-app", "test-user", user_id))
        self.assertEqual(self.c.delete(f"/api/member-accounts/{user_id}").status_code, 200)
        self.assertEqual(self.scalar(f"SELECT count(*) FROM users WHERE id={user_id}"), 1)
        self.assertEqual(self.scalar(f"SELECT count(*) FROM wechat_identities WHERE user_id={user_id}"), 1)
        self.assertEqual(other.get("/api/bootstrap").status_code, 401)
        refreshed = admin.get("/api/admin/bootstrap").json
        self.assertNotIn(user_id, [u["id"] for u in refreshed["users"]])
        self.assertNotIn(user_id, [u["id"] for u in refreshed["householdAdmins"]])
        self.assertEqual(sum(h["id"] == 2 for h in refreshed["households"]), 1)
        self.assertEqual(self.scalar("SELECT count(*) FROM transactions WHERE household_id=2"), 1)

    def test_admin_background_refresh_does_not_extend_session(self):
        admin = self.client("admin")
        with admin.session_transaction() as state:
            last_active = (datetime.now() - timedelta(minutes=20)).isoformat()
            state["last_active_at"] = last_active
        self.assertEqual(admin.get("/api/admin/bootstrap?background=1").status_code, 200)
        with admin.session_transaction() as state:
            self.assertEqual(state["last_active_at"], last_active)

    def test_empty_member_name(self):
        self.reject(self.c.post("/api/members", json={"name": "  "}))

    def test_text_decimal(self):
        row = self.c.post("/api/text-transactions", json=dict(text="现金早餐12.50元")).json
        self.assertEqual((row["account"], row["category"], row["amount"]), ("现金", "餐饮", 12.5))
        self.assertEqual(self.balances(), [0, 0, 0, -12.5])

    def test_text_explicit_currency(self):
        row = self.c.post("/api/text-transactions", json=dict(text="午餐38元，共2人")).json
        self.assertEqual(row["amount"], 38)

    def test_text_missing_amount(self):
        self.reject(self.c.post("/api/text-transactions", json=dict(text="午餐")))

    def test_text_existing_wallet(self):
        row = self.c.post("/api/text-transactions", json=dict(text="微信钱包早餐12元")).json
        self.assertEqual(row["account"], "微信钱包")

    def test_text_returns_category(self):
        row = self.c.post("/api/text-transactions", json=dict(text="基金分红120元")).json
        self.assertEqual((row["type"], row["category"]), ("income", "理财"))

    def export(self):
        return self.c.get("/api/export/transactions.csv").text

    def upload(self, data, filename, *, preview=False, client=None):
        return (client or self.c).post("/api/import/transactions" + ("?preview=1" if preview else ""),
                                       data={"file": (io.BytesIO(data), filename)})

    def test_csv_excel_bom_and_chinese_headers(self):
        self.add(note="餐饮，午饭")
        download = self.c.get("/api/export/transactions.csv")
        self.assertTrue(download.data.startswith(b"\xef\xbb\xbfdate,"))
        self.assertIn("餐饮，午饭", download.data.decode("utf-8-sig"))
        other = self.client("household_admin3")
        self.assertEqual(self.upload(download.data, "流水.CSV", client=other).json["created"], 1)
        self.assertEqual(self.balances(other), [-10, 0, 0, 0])
        content = "日期,类型,金额,账户,成员,分类,备注\n2024-02-01,收入,10.01,现金,明明,工资,工资到账"
        self.assertEqual(self.upload(content.encode("gbk"), "导入.csv").json["created"], 1)
        self.assertEqual(self.balances(), [-10, 0, 0, 10.01])

    def test_excel_preview_and_roundtrip(self):
        self.add(**self.transfer)
        self.add(amount=12.15, note="=不应作为公式\n第二行")
        self.add(type="income", amount=50.32, category_id=self.cats["工资"])
        export = self.c.get("/api/export/transactions.xlsx")
        sheet = load_workbook(io.BytesIO(export.data)).active
        self.assertEqual(sheet["A2"].value.date().isoformat(), "2024-02-29")
        self.assertEqual(sheet["C3"].value, 12.15)
        self.assertEqual(sheet["H3"].data_type, "s")
        self.assertEqual(sheet["F4"].value, "微信钱包")
        other = self.client("household_admin3")
        preview = self.upload(export.data, "流水.xlsx", preview=True, client=other)
        self.assertEqual(preview.json, dict(count=3, totals=dict(expense=12.15, income=50.32, transfer=10)))
        self.assertEqual(other.get("/api/transactions").json, [])
        self.assertEqual(self.balances(other), [0] * 4)
        self.assertEqual(self.upload(export.data, "流水.xlsx", client=other).json["created"], 3)
        self.assertEqual(self.balances(other), [28.17, 10, 0, 0])
        self.assertIn("=不应作为公式\n第二行", [t["note"] for t in other.get("/api/transactions").json])

    def test_excel_template_and_rollback(self):
        book = load_workbook(io.BytesIO(self.c.get("/api/import/template.xlsx").data))
        self.assertEqual(book.active.max_row, 1)
        book.active.append(["2024-03-01", "支出", 10, "餐饮", "现金", None, "明明"])
        book.active.append(["2024-03-01", "支出", 12, "餐饮", "未设置账户", None, "明明"])
        for account in ("未设置账户", "=A1"):
            book.active["E3"].value = account
            stream = io.BytesIO()
            book.save(stream)
            result = self.upload(stream.getvalue(), "自填.xlsx")
            self.assertEqual(result.status_code, 400)
            self.assertIn("第 3 行", result.json["error"])
            self.assertEqual(self.balances(), [0] * 4)
            self.assertEqual(self.c.get("/api/transactions").json, [])

    def test_upload_errors_permissions_and_csrf(self):
        content = "日期,类型,金额,账户,成员\n2024-02-01,收入,10,现金,明明".encode()
        for name in ("错误.xlsx", "错误.xls", "错误.pdf", "错误.docx"):
            self.assertEqual(self.upload(content, name).status_code, 400)
        viewer = self.client("viewer2")
        self.assertEqual(self.upload(content, "test.csv", client=viewer).status_code, 403)
        self.c.environ_base.pop("HTTP_X_CSRF_TOKEN")
        self.assertEqual(self.upload(content, "test.csv").status_code, 403)
        self.assertEqual(self.balances(), [0] * 4)

    def test_file_upload_with_wechat_temporary_filename(self):
        self.add(note="测试\x0b备注")
        book = self.c.get("/api/export/transactions.xlsx")
        result = self.c.post("/api/import/transactions?preview=1",
                             data={"file": (io.BytesIO(book.data), "wx.tmp"), "format": "xlsx"})
        self.assertEqual(result.json["count"], 1)
        word = self.c.get("/api/export/transactions.docx")
        self.assertEqual(Document(io.BytesIO(word.data)).tables[0].cell(1, 7).text, "测试�备注")

    def test_reports_formats_month_and_ownership(self):
        self.add(note="本月明细")
        self.add(**self.transfer)
        self.add(occurred_on="2024-03-01", note="下月明细")
        for extension in ("pdf", "docx", "xlsx", "csv"):
            endpoint = f"/api/export/transactions.{extension}?month=2024-02"
            response = self.c.get(endpoint)
            self.assertEqual(response.status_code, 200)
            self.assertIn(f"2024-02.{extension}", response.headers["Content-Disposition"])
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(ledger.app.test_client().get(endpoint).status_code, 401)
            if extension == "pdf":
                self.assertTrue(response.data.startswith(b"%PDF-"))
                self.assertTrue(response.data.rstrip().endswith(b"%%EOF"))
            elif extension == "docx":
                document = Document(io.BytesIO(response.data))
                self.assertEqual(len(document.tables[0].rows), 3)
                self.assertEqual(document.tables[0].cell(2, 7).text, "本月明细")
                self.assertIn("结余 -10.00 元", document.paragraphs[1].text)
                self.assertIn("转账 10.00 元", document.paragraphs[1].text)
                other = Document(io.BytesIO(self.client("household_admin3").get(endpoint).data))
                self.assertEqual(len(other.tables[0].rows), 1)
            elif extension == "xlsx":
                self.assertEqual(load_workbook(io.BytesIO(response.data)).active.max_row, 3)
            else:
                self.assertNotIn("下月明细", response.text)
        self.assertEqual(self.c.get("/api/export/transactions.pdf?month=wrong").status_code, 400)

    def test_csv_quoting_and_balance(self):
        note = '茶, "咖啡"\n点心'
        self.add(note=note)
        other = self.client("household_admin3")
        self.assertEqual(other.post("/api/import/transactions", json=dict(csv=self.export())).json["created"], 1)
        self.assertEqual(other.get("/api/transactions").json[0]["note"], note)
        self.assertEqual(self.balances(other), [-10, 0, 0, 0])

    def test_csv_transfer_round_trip(self):
        self.add(**self.transfer)
        other = self.client("household_admin3")
        self.assertEqual(other.post("/api/import/transactions", json=dict(csv=self.export())).json["created"], 1)
        self.assertEqual(self.balances(other), self.balances())

    def test_csv_utf8_bom(self):
        self.add()
        other = self.client("household_admin3")
        other.post("/api/import/transactions", json=dict(csv="\ufeff" + self.export()))
        self.assertEqual(other.get("/api/transactions").json[0]["occurred_on"], "2024-02-29")

    def test_csv_unmatched_account(self):
        r = self.c.post("/api/import/transactions", json={"csv": "date,type,amount,account\n2024-02-01,expense,20,旧存折"})
        self.assertEqual(self.balances(), [0] * 4, r.text)

    def test_csv_invalid_amount(self):
        r = self.c.post("/api/import/transactions", json={"csv": "date,type,amount\n2024-02-01,expense,20\n2024-02-02,expense,待填"})
        self.assertEqual(self.balances(), [0] * 4)
        self.reject(r)

    def test_csv_large_export(self):
        with self.db:
            self.db.executemany("""INSERT INTO transactions
                (household_id,type,amount,category_id,account_id,member_id,occurred_on,created_at)
                VALUES(2,'expense',1,?,?,?,'2024-02-01','2024-02-01')""",
                [(self.cats["购物"], self.bank, self.member)] * 5001)
        self.assertEqual(len(list(csv.DictReader(io.StringIO(self.export())))), 5001)

    def test_init_repeated(self):
        self.add()
        ledger.init_db()
        ledger.init_db()
        self.assertEqual(self.summary()["expense"], 10)
        self.assertEqual(len(self.c.get("/api/bootstrap").json["categories"]), len(self.cats))
        self.assertEqual(self.scalar("PRAGMA integrity_check"), "ok")

    def test_session_cookie_and_cache(self):
        r = self.c.get("/api/bootstrap")
        self.assertTrue(ledger.app.config["SESSION_COOKIE_HTTPONLY"])
        self.assertIn("no-store", r.headers["Cache-Control"])
        self.assertIn("Cookie", r.vary)
        self.assertNotIn("password_hash", r.text)

    def test_database_enforces_foreign_keys(self):
        with ledger.app.app_context():
            self.assertEqual(ledger.get_db().execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_invalid_member_account_name(self):
        payload = dict(username="123", member_id=self.member, display_name="小雨", password=self.password)
        self.reject(self.c.post("/api/member-accounts", json=payload))

    def test_member_account_lifecycle(self):
        member = self.c.post("/api/members", json=dict(name="小雨")).json["id"]
        payload = dict(username="rain", display_name="小雨", password=self.password, member_id=member, role="viewer")
        uid = self.c.post("/api/member-accounts", json=payload).json["id"]
        self.assertEqual(self.c.post("/api/member-accounts", json=payload).status_code, 409)
        self.assertEqual(self.c.delete(f"/api/member-accounts/{uid}").status_code, 200)
        self.assertIn(member, [m["id"] for m in self.c.get("/api/bootstrap").json["members"]])

    def test_summary_year_boundary(self):
        self.add(occurred_on="2024-12-31", amount=30)
        self.add(occurred_on="2025-01-01", amount=25)
        self.assertEqual(self.summary("2024-12")["expense"], 30)
        self.assertEqual(self.summary("2025-01")["expense"], 25)

    def test_backup_restores_balances_and_history(self):
        self.add()
        self.add(**self.transfer)
        saved = self.root / "restore.db"
        with closing(sqlite3.connect(saved)) as copy:
            self.db.backup(copy)
        self.add(amount=20)
        with patch.object(ledger, "DB_PATH", saved):
            self.assertEqual(self.balances(), [-20, 10, 0, 0])
            self.assertEqual(len(self.c.get("/api/transactions").json), 2)
        self.assertEqual(self.balances(), [-40, 10, 0, 0])

    def test_list_complete_or_paginated(self):
        with self.db:
            self.db.executemany("""INSERT INTO transactions
                (household_id,type,amount,category_id,account_id,member_id,occurred_on,created_at)
                VALUES(2,'expense',1,?,?,?,'2024-02-01','2024-02-01')""",
                [(self.cats["购物"], self.bank, self.member)] * 501)
        r = self.c.get("/api/transactions")
        if "next" not in r.headers.get("Link", "") and "X-Total-Count" not in r.headers:
            self.assertEqual(len(r.json), 501)

    def test_no_unexpected_loss_on_blank_optional_balance(self):
        r = self.c.post("/api/accounts", json=dict(type="cash", name="备用现金", balance=""))
        self.assertIn(r.status_code, (201, 400, 422))

    def test_invalid_csv_rolls_back_all_rows(self):
        csv_text = ("date,type,amount,account,member\n2024-02-01,expense,20,现金,明明\n"
                    "2024-02-02,expense,待填,现金,明明")
        result = self.c.post("/api/import/transactions", json=dict(csv=csv_text))
        self.assertEqual(result.status_code, 400)
        self.assertIn("第 3 行", result.json["error"])
        self.assertEqual(self.balances(), [0] * 4)
        self.assertEqual(self.c.get("/api/transactions").json, [])

    def test_csrf_required(self):
        self.c.environ_base.pop("HTTP_X_CSRF_TOKEN")
        self.assertEqual(self.c.post("/api/transactions", json=self.tx).status_code, 403)
        self.assertEqual(self.c.get("/api/transactions").json, [])

    def test_api_session_token(self):
        c = ledger.app.test_client()
        login = c.post("/api/login", json=dict(username="editor2", password=self.password))
        data = self.tx.copy()
        del data["member_id"]
        r = c.post("/api/transactions", json=data, headers={"X-CSRF-Token": login.json["csrf"]})
        self.assertEqual(r.status_code, 201)

    def test_admin_password_upgrade(self):
        with self.db:
            self.db.execute("UPDATE users SET change_password=1 WHERE role='super_admin'")
        c = ledger.app.test_client()
        with patch.object(ledger, "make_captcha_code", return_value="TEST"):
            c.get("/adminlogin")
            c.get("/captcha.svg")
            with c.session_transaction() as state:
                fields = dict(username="admin", password=self.password, captcha="TEST", _csrf=state["csrf"])
            page = c.post("/adminlogin", data=fields)
            self.assertIn('name="new_password"', page.text)
            self.assertEqual(c.get("/api/admin/bootstrap").status_code, 401)
            c.get("/adminlogin")
            c.get("/captcha.svg")
            with c.session_transaction() as state:
                fields["_csrf"] = state["csrf"]
            new = secrets.token_urlsafe(20)
            fields.update(new_password=new, confirm_password=new)
            self.assertEqual(c.post("/adminlogin", data=fields).location, "/admin")
            self.assertEqual(c.get("/api/admin/bootstrap").status_code, 200)
            self.assertTrue(ledger.check_password_hash(
                self.scalar("SELECT password_hash FROM users WHERE username='admin'"), new))

    def test_last_admin_deactivation_and_reactivation(self):
        self.add()
        admin = self.client("admin")
        key = self.scalar("SELECT id FROM users WHERE username='household_admin2'")
        url = f"/api/admin/accounts/{key}"
        old = self.client()
        self.assertEqual(admin.patch(url, json={"enabled": False}).status_code, 409)
        successor = self.scalar("SELECT id FROM users WHERE username='editor2'")
        self.assertEqual(self.c.patch(f"/api/member-accounts/{successor}", json={"role":"household_admin"}).status_code, 200)
        self.assertEqual(admin.patch(url, json={"enabled": False}).status_code, 200)
        self.assertEqual(self.c.get("/api/bootstrap").status_code, 401)
        self.assertEqual(admin.patch(url, json={"enabled": True}).status_code, 200)
        self.assertEqual(old.get("/api/bootstrap").status_code, 401)
        self.assertEqual(len(self.client().get("/api/transactions").json), 1)

    def test_super_admin_account_management(self):
        self.add()
        admin = self.client("admin")
        users = admin.get("/api/admin/bootstrap").json["users"]
        self.assertEqual({user["household_id"] for user in users}, {2, 3})
        self.assertEqual({user["role"] for user in users}, {"viewer", "editor", "household_admin"})
        user = next(user for user in users if user["username"] == "household_admin2")
        url = f"/api/admin/accounts/{user['id']}"
        foreign_member = self.scalar("SELECT min(id) FROM members WHERE household_id=3")
        self.assertEqual(self.c.patch(url, json={"enabled": False}).status_code, 403)
        self.assertEqual(admin.patch(url, json={"member_id": foreign_member}).status_code, 403)
        self.assertEqual(admin.patch(url, json={"role":"editor"}).status_code, 403)
        self.assertEqual(admin.patch(url, json={"password":"replacement-password"}).status_code, 403)
        self.assertEqual(admin.delete(url).status_code, 403)
        self.assertEqual(admin.get("/api/export/transactions.csv").status_code, 403)
        self.assertEqual(admin.post("/api/admin/accounts", json={"household_id":2}).status_code, 403)
        super_id = self.scalar("SELECT id FROM users WHERE role='super_admin'")
        self.assertEqual(admin.delete(f"/api/admin/accounts/{super_id}").status_code, 404)

    def submit_batch(self, client, **options):
        preview = client.post("/api/merges/preview", json=options)
        self.assertEqual(preview.status_code, 200, preview.json)
        options["revision"] = preview.json["revision"]
        result = client.post("/api/merges", json=options)
        self.assertEqual(result.status_code, 200, result.json)
        return "/api/merges/%s/decision" % result.json["id"]

    def test_global_personal_and_family_views(self):
        editor = self.client("editor2")
        member = editor.get("/api/bootstrap").json["currentUser"]["member_id"]
        self.add(amount=21)
        tx = dict(self.tx, member_id=member,amount=15)
        key = editor.post("/api/transactions",json=tx).json["id"]
        self.c.post("/api/assets",json=dict(name="电脑",amount=50))
        self.c.post("/api/budgets",json=dict(month="2024-02",amount=200))
        self.assertEqual(self.summary()["expense"],36)
        self.assertEqual(editor.post("/api/me/active-ledger", json={"kind":"personal"}).status_code,200)
        summary = editor.get("/api/summary?month=2024-02").json
        self.assertEqual(summary["expense"],15)
        self.assertEqual(summary["periodNetWorth"],-15)
        self.assertEqual(summary["assetTotal"],0)
        self.assertEqual([r["id"] for r in summary["recent"]],[key])
        self.assertEqual(summary["trend"][0]["total"],15)
        self.assertEqual(len(summary["memberTotals"]),1)
        self.assertEqual(sum(self.balances(editor)),-15)
        self.assertEqual(editor.get("/api/bootstrap?month=2024-02").json["budgets"],[])
        self.assertEqual(editor.get(f"/api/transactions?member_id={self.member}").json,[])
        self.assertEqual(editor.post("/api/text-transactions",json={"text":"早餐10元","occurred_on":"2024-02-29"}).status_code,201)
        self.assertEqual(self.summary()["expense"],46)
        self.assertEqual(self.c.post("/api/me/active-ledger",json={"kind":"personal"}).status_code,200)
        self.assertEqual(self.summary()["expense"],21)
        self.assertEqual(self.summary()["netWorth"],29)
        self.assertEqual(len(self.c.get("/api/export/transactions.csv").data.decode("utf-8-sig").splitlines()),2)
        self.assertEqual(editor.post("/api/me/active-ledger",json={"kind":"family"}).status_code,200)
        self.assertEqual(len(editor.get("/api/transactions").json),3)
        self.assertEqual(sum(self.balances(editor)),-46)
        self.assertEqual(self.scalar("SELECT count(*) FROM personal_books"),0)

    def test_personal_balances_transfers_and_budgets(self):
        editor = self.client("editor2")
        member = editor.get("/api/bootstrap").json["currentUser"]["member_id"]
        editor.post("/api/transactions",json=dict(self.tx,member_id=member,amount=5))
        self.c.post("/api/me/active-ledger",json={"kind":"personal"})
        self.add(**self.transfer)
        self.c.post("/api/accounts",json=dict(name="储蓄",balance=500))
        self.c.post("/api/budgets",json=dict(month="2024-02",amount=40))
        self.assertEqual(self.balances(), [-10,10,0,0,500])
        self.assertEqual(self.summary()["netWorth"],500)
        self.assertEqual(self.summary()["budget"],40)
        self.assertEqual(self.balances(editor), [-15,10,0,0,500])
        editor.post("/api/me/active-ledger",json={"kind":"personal"})
        self.assertEqual(self.balances(editor), [-5,0,0,0])
        self.assertEqual(editor.get("/api/summary?month=2024-02").json["budget"], 0)
        self.c.post("/api/me/active-ledger",json={"kind":"family"})
        self.assertEqual(self.summary()["netWorth"],495)
        self.assertEqual(self.summary()["budget"],40)
        self.c.post("/api/budgets",json=dict(month="2024-02",amount=200))
        self.assertEqual(self.summary()["budget"],200)

    def test_new_income_expenses_are_portable(self):
        self.assertNotIn('name="portable"', self.c.get("/mobile").text)
        self.add()
        self.add(type="income", category_id=None, portable=False)
        self.assertEqual(self.c.post("/api/text-transactions", json={"text":"早餐15元"}).status_code, 201)
        csv_text = "日期,类型,金额,账户,成员\n2024-02-01,支出,20,家庭银行卡,明明"
        self.assertEqual(self.c.post("/api/import/transactions", json={"csv":csv_text}).json["created"], 1)
        key = self.c.post("/api/recurring",json=self.rec).json["id"]
        self.assertEqual(self.c.post(f"/api/recurring/{key}/generate",json={"month":"2024-02"}).status_code, 201)
        transfer = self.c.post("/api/transactions",json=self.transfer).json["id"]
        def portable_count():
            return len(self.c.post("/api/family/leave/preview",json={}).json["items"])
        self.assertEqual(portable_count(), 5)
        self.c.patch(f"/api/transactions/{transfer}",json={"type":"income"})
        self.assertEqual(portable_count(), 6)
        self.c.patch(f"/api/transactions/{transfer}",json=self.transfer)
        self.assertEqual(portable_count(), 5)

    def test_no_proxy_entries(self):
        editor = self.client("editor2")
        member = editor.get("/api/bootstrap").json["currentUser"]["member_id"]
        for path,data in [("transactions",self.tx),("text-transactions",dict(text="早餐15元",member_id=self.member))]:
            self.reject(editor.post("/api/"+path,json=data))
        self.reject(self.c.post("/api/transactions",json=dict(self.tx,member_id=member)))
        self.reject(self.c.post("/api/recurring",json=dict(self.rec,member_id=member)))
        csv_data = "日期,类型,金额,账户,成员\n2024-02-15,支出,15,家庭银行卡,editor"
        self.reject(self.c.post("/api/import/transactions", json={"csv":csv_data}))
        self.reject(self.c.post("/api/import/transactions?preview=1", json={"csv":csv_data}))
        self.assertEqual(len(self.c.get("/api/transactions").json),0)
        key = self.add()
        self.reject(self.c.patch(f"/api/transactions/{key}",json={"member_id":member}))
        key = editor.post("/api/transactions",json=dict(self.tx,member_id=member)).json["id"]
        self.assertEqual(self.c.patch(f"/api/transactions/{key}",json={"amount":52}).status_code,403)
        self.assertEqual(self.c.delete(f"/api/transactions/{key}").status_code,403)
        self.assertEqual(sum(self.balances()),-20)

    def sync_csrf(self, client):
        with client.session_transaction() as s:
            client.environ_base["HTTP_X_CSRF_TOKEN"] = s["csrf"]

    def test_migration_repeatable(self):
        self.add()
        ledger.init_db()
        ledger.init_db()
        self.assertEqual(self.scalar("SELECT count(*) FROM personal_books"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM household_memberships"), 6)
        self.assertEqual(self.scalar("SELECT count(*) FROM transactions WHERE household_id=2"), 1)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(len(self.client("admin").get("/api/admin/bootstrap").json["households"]), 3)

    def test_leave_before_join_approval_and_merge(self):
        editor = self.client("editor2")
        inviter = self.client("viewer3")
        target = self.client("household_admin3")
        invite = inviter.post("/api/family/invites", json={"username":"editor2"}).json
        data = {"code":invite["code"]}
        self.assertEqual(self.c.post("/api/join-requests",json=data).status_code, 400)
        self.assertEqual(editor.get("/api/me").json["received"], [])
        editor.post("/api/me/active-ledger", json={"kind":"personal"})
        for payload in (data, {"invite_id":invite["id"]}):
            for endpoint in ("/api/invites/preview", "/api/join-requests"):
                self.assertIn("请先退出", editor.post(endpoint, json=payload).json["error"])
        self.assertEqual(self.scalar("SELECT count(*) FROM join_requests"), 0)
        old = self.client("editor2")
        book = editor.get("/api/bootstrap").json
        self.assertEqual(book["household"]["id"], 2)
        tx = dict(self.tx,member_id=book["currentUser"]["member_id"], account_id=book["accounts"][0]["id"],category_id=None)
        editor.post("/api/transactions",json=dict(tx,portable=True))
        exit_data = editor.post("/api/family/leave/preview",json={}).json
        self.assertEqual(editor.post("/api/family/leave", json=dict(exit_data,carry=True)).status_code,200)
        self.sync_csrf(editor)
        self.assertEqual(old.get("/api/bootstrap").status_code,401)
        me = editor.get("/api/me").json
        self.assertIsNone(me["family"])
        self.assertEqual(me["received"][0]["id"], invite["id"])
        self.assertEqual(editor.post("/api/invites/preview",json=data).json["name"], "海棠")
        req = editor.post("/api/join-requests",json=data).json["id"]
        self.assertEqual(editor.post("/api/join-requests",json=data).status_code, 400)
        path = f"/api/join-requests/{req}"
        grant = dict(approve=True,role="viewer")
        for client in [editor, inviter, self.c]:
            self.assertEqual(client.post(path+"/decision",json=grant).status_code, 403)
        self.assertEqual(target.post(path+"/decision",json=grant).json["status"],"joined")
        self.assertEqual(editor.get("/api/bootstrap").status_code,401)
        editor = self.client("editor2")
        self.assertEqual(editor.get("/api/bootstrap").json["household"]["id"],3)
        self.assertEqual(editor.get("/api/bootstrap").json["currentUser"]["role"],"viewer")
        self.assertEqual(editor.post("/api/transactions",json=tx).status_code,403)
        key = editor.get("/api/merges/items").json["items"][0]["id"]
        batch = self.submit_batch(editor, ids=[key])
        self.assertEqual(target.get("/api/transactions").json,[])
        self.assertEqual(self.c.post(batch,json=grant).status_code,403)
        self.assertEqual(editor.post(batch,json=grant).status_code,403)
        for _ in range(2):
            self.assertEqual(target.post(batch,json=grant).json["status"],"approved")
        records = target.get("/api/transactions").json
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]["note"],"")
        self.assertEqual(self.balances(target),[0]*5)
        self.assertEqual(target.get("/api/summary?month=2023-01").json["periodNetWorth"],0)
        self.assertEqual(editor.get("/api/merges/items").json["skipped"],1)
        preview = editor.post("/api/family/leave/preview",json={}).json
        self.assertEqual(preview["skipped"],1)
        self.assertEqual(editor.post("/api/family/leave",json=dict(preview,carry=True)).status_code,200)
        self.assertEqual(len(editor.get("/api/transactions").json),1)
        self.assertEqual(len(target.get("/api/transactions").json),1)

    def test_legacy_cross_family_requests_expire(self):
        target = self.client("household_admin3")
        for name, status in [("editor2", "switch"), ("viewer2", "pending")]:
            member = self.client(name)
            uid = member.get("/api/me").json["uid"]
            invite = target.post("/api/family/invites", json={}).json
            with self.db:
                key = self.db.execute("""INSERT INTO join_requests(invite,user_id,household_id,status,expires)
                                         VALUES(?,?,3,?,unixepoch()+600)""", (invite["id"],uid,status)).lastrowid
            path = f"/api/join-requests/{key}"
            self.assertEqual(member.post(path+"/switch", json={}).status_code, 404)
            if status == "pending":
                self.reject(target.post(path+"/decision", json=dict(approve=True,role="viewer")))
            ledger.init_db()
            self.assertEqual(target.post(path+"/decision", json=dict(approve=True,role="viewer")).json["status"], "expired")
            self.assertEqual(member.get("/api/me").json["family"]["household_id"], 2)

    def test_creating_family_closes_pending_join(self):
        client = self.client("viewer2")
        preview = client.post("/api/family/leave/preview",json={}).json
        client.post("/api/family/leave",json=dict(preview,carry=False))
        self.sync_csrf(client)
        invite = self.c.post("/api/family/invites",json={}).json
        key = client.post("/api/join-requests",json={"code":invite["code"]}).json["id"]
        self.assertEqual(client.post("/api/me/families",json={"name":"新家庭"}).status_code, 200)
        result = self.c.post(f"/api/join-requests/{key}/decision",json=dict(approve=True,role="editor"))
        self.assertEqual(result.json["status"], "expired")
        self.assertEqual(client.get("/api/me").json["family"]["name"], "新家庭")

    def test_approved_balances_and_stale_source(self):
        viewer = self.client("viewer2")
        uid = viewer.get("/api/me").json["uid"]
        self.c.delete(f"/api/member-accounts/{uid}")
        viewer = self.client("viewer2")
        book = viewer.get("/api/bootstrap").json
        tx = dict(self.tx,member_id=book["currentUser"]["member_id"], account_id=book["accounts"][0]["id"],category_id=None)
        key = viewer.post("/api/transactions",json=tx).json["id"]
        invite = self.c.post("/api/family/invites",json={}).json
        req = viewer.post("/api/join-requests",json={"code":invite["code"]}).json["id"]
        self.c.post(f"/api/join-requests/{req}/decision",json={"approve":True,"role":"viewer"})
        viewer = self.client("viewer2")
        batch = self.submit_batch(viewer, ids=[key], balances=True)
        self.assertEqual(viewer.patch(f"/api/transactions/{key}",json={"amount":30}).status_code,403)
        with self.db:
            self.db.execute("UPDATE transactions SET amount=30 WHERE id=?",(key,))
            self.db.execute("UPDATE accounts SET balance=-30 WHERE id=?",(tx["account_id"],))
        self.assertEqual(self.c.post(batch,json={"approve":True}).status_code,409)
        self.assertEqual(self.c.post(batch,json={"approve":False}).json["status"],"rejected")
        self.assertEqual(self.balances(),[0]*4)
        batch = self.submit_batch(viewer,ids=[key],balances=True,notes=True)
        self.assertEqual(self.c.post(batch,json={"approve":True}).status_code,200)
        self.assertEqual(sum(self.balances()),-30)
        self.assertEqual(self.c.post(batch.replace("decision","reverse"),json={}).status_code,200)
        self.assertEqual(sum(self.balances()),0)

    def test_removal_private_copy_only(self):
        client = self.client("editor2")
        user = client.get("/api/bootstrap").json["currentUser"]
        self.reject(client.post("/api/transactions",json=dict(self.tx,portable=True)))
        self.add(portable=True)
        client.post("/api/transactions",json=dict(self.tx,portable=True,member_id=user["member_id"]))
        self.assertEqual(self.c.delete("/api/member-accounts/%s" % user["id"]).status_code,200)
        self.assertEqual(client.get("/api/bootstrap").status_code,401)
        client = self.client("editor2")
        package = client.get("/api/me").json["packages"][0]
        path = "/api/me/exit-packages/%s/claim" % package["id"]
        self.assertEqual(self.c.post(path,json={}).status_code,403)
        self.assertEqual(client.post(path,json={}).json["count"],1)
        self.assertEqual(client.post(path,json={}).json["count"],0)
        self.assertEqual(client.get("/api/transactions").json[0]["note"],"")
        self.assertEqual(len(self.c.get("/api/transactions").json),2)

    def test_new_wechat_login_joins_existing_family(self):
        invite = self.c.post("/api/family/invites", json={}).json
        client = ledger.app.test_client()
        client.get("/join/" + invite["code"])
        config = dict(WECHAT_APP_ID="wx-test-web", WECHAT_APP_SECRET="test-secret",
                      WECHAT_CALLBACK_URL="https://ledger.example.test/login/wechat/callback")
        token = json.dumps({"access_token": "mock-token", "openid": "new-openid"}).encode()
        with patch.dict(ledger.app.config, config), patch.object(ledger, "urlopen", return_value=io.BytesIO(token)):
            page = client.get("/login?method=wechat")
            csrf = re.search(r'name="_csrf" value="([^"]+)"', page.text)[1]
            start = client.post("/login/wechat", data={"_csrf":csrf})
            state = parse_qs(urlsplit(start.location).query)["state"][0]
            client.get("/login/wechat/callback", query_string={"code":"mock", "state":state})
            result = client.post("/login/wechat/create", data={"_csrf":csrf, "name":"小雨"})
            self.assertEqual(result.location,"/mobile")
        self.sync_csrf(client)
        me = client.get("/api/me").json
        self.assertTrue(me["personal"])
        self.assertEqual(me["invite"], invite["code"])
        uid = me["uid"]
        password = "sample-unique-password"
        result = client.patch(f"/api/member-accounts/{uid}", json=dict(username="Rain",password=password))
        self.assertEqual(result.status_code,200,result.json)
        join = client.post("/api/join-requests",json={"code":invite["code"]}).json["id"]
        path = f"/api/join-requests/{join}/decision"
        self.assertEqual(self.c.post(path,json={"approve":True,"role":"editor"}).json["status"],"joined")
        self.assertEqual(client.post("/api/login",json={"username":"Rain","password":password}).json["id"],uid)
        self.assertTrue(client.get("/api/bootstrap").json["currentUser"]["wechat_bound"])
        self.sync_csrf(client)
        preview = client.post("/api/family/leave/preview",json={}).json
        self.assertEqual(client.post("/api/family/leave",json=dict(preview,carry=False)).status_code,200)
        self.assertTrue(client.get("/api/me").json["personal"])

    def test_claim_requires_household_approval_and_exit_preview(self):
        viewer = self.client("viewer2")
        key = self.add()
        with self.db:
            self.db.execute("UPDATE transactions SET creator_id=NULL,portable_by=NULL WHERE id=?", (key,))
        batch = self.submit_batch(viewer,kind="claim",ids=[key])
        preview = viewer.post("/api/family/leave/preview",json={}).json
        self.assertEqual(preview["items"],[])
        self.assertEqual(self.client("household_admin3").post(batch,json={"approve":True}).status_code,403)
        self.assertEqual(self.c.post(batch,json={"approve":True}).status_code,200)
        self.assertEqual(viewer.post("/api/family/leave",json=dict(preview,carry=True)).status_code,400)
        fresh = viewer.post("/api/family/leave/preview",json={}).json
        self.assertEqual(len(fresh["items"]),1)
        self.assertEqual(viewer.post("/api/family/leave",json=dict(fresh,carry=True)).status_code,200)
        self.assertEqual(len(viewer.get("/api/transactions").json),1)
        self.assertEqual(len(self.c.get("/api/transactions").json),1)

    def test_recovery_and_consolidation(self):
        client = self.client("editor2")
        old = client.get("/api/me").json["uid"]
        with self.db:
            self.db.execute("INSERT INTO wechat_identities VALUES (?,?,?)", ("test-app", "test-user", old))
        self.c.delete(f"/api/member-accounts/{old}")
        client = self.client("editor2")
        book = client.get("/api/bootstrap").json
        tx = dict(self.tx, member_id=book["currentUser"]["member_id"], account_id=book["accounts"][0]["id"],category_id=None)
        self.assertEqual(client.post("/api/transactions",json=tx).status_code,201)
        data = {"password":self.password, "username":"editor2", "other_password":self.password}
        preview = self.c.post("/api/me/consolidate",json=data).json
        self.assertNotIn("balance",preview)
        self.assertEqual(self.c.post("/api/me/consolidate",json=dict(data,copy=True)).status_code,400)
        result = self.c.post("/api/me/consolidate",json=dict(data,confirm=True,revision=preview["revision"]))
        self.assertEqual(result.status_code,200,result.json)
        self.assertEqual(client.get("/api/me").status_code,401)
        self.assertEqual(self.c.get("/api/transactions").json,[])
        self.sync_csrf(self.c)
        archive = self.c.get("/api/me").json["archives"][0]
        self.assertEqual(self.c.get("/api/merges/items").json["items"],[])
        url = "/api/me/archives/%s/restore" % archive["id"]
        self.assertEqual(self.client("viewer2").post(url,json={}).status_code,403)
        for _ in range(2):
            self.assertEqual(self.c.post(url,json={}).status_code,200)
        self.assertEqual(len(self.c.get("/api/merges/items").json["items"]),1)
        self.assertEqual(self.c.get("/api/transactions").json,[])
        self.assertTrue(self.c.get("/api/bootstrap").json["currentUser"]["wechat_bound"])
        code = self.c.post("/api/me/recovery",json={"password":self.password}).json["code"]
        with self.c.session_transaction() as session:
            csrf = session["csrf"]
        result = self.c.post("/login/recover",data={"code":code,"new_password":"recovery-test-pw","_csrf":csrf})
        self.assertEqual(result.location,"/mobile")
        self.assertEqual(self.scalar("SELECT count(*) FROM recovery_codes"),0)

    def test_household_reference_integrity(self):
        other = self.scalar("SELECT min(id) FROM accounts WHERE household_id=3")
        self.reject(self.c.post("/api/transactions", json=dict(self.transfer, to_account_id=other)))
        self.reject(self.c.post("/api/recurring", json=dict(self.rec, account_id=other)))
        other_category = self.scalar("SELECT min(id) FROM categories WHERE household_id=3")
        self.reject(self.c.post("/api/budgets", json=dict(amount=30, category_id=other_category)))
        self.assertEqual(self.balances(), [0, 0, 0, 0])
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("INSERT INTO budgets(household_id,month,category_id,amount) VALUES(2,'2024-03',?,30)",
                            (other_category,))

    def test_stale_revision_conflict(self):
        url = f"/api/transactions/{self.add()}"
        self.assertEqual(self.c.patch(url, json=dict(amount=25, version=1)).status_code, 200)
        self.assertEqual(self.c.patch(url, json=dict(amount=30, version=1)).status_code, 409)
        self.assertEqual(self.c.delete(url + "?version=1").status_code, 409)
        self.assertEqual(self.balances(), [-25, 0, 0, 0])

    def test_csv_unknown_account_with_complete_header(self):
        raw = "date,type,amount,account,member\n2024-04-01,expense,20,旧存折,明明"
        r = self.c.post("/api/import/transactions", json=dict(csv=raw))
        self.assertEqual(r.status_code, 400)
        self.assertIn("账户", r.json["error"])
        self.assertEqual(self.balances(), [0, 0, 0, 0])

    def test_safe_csv_text_roundtrip(self):
        self.add(note="+补记")
        exported = self.export()
        self.assertEqual(next(csv.DictReader(io.StringIO(exported)))["note"], "'+补记")
        other = self.client("household_admin3")
        result = other.post("/api/import/transactions", json=dict(csv=exported))
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json["created"], 1)
        self.assertEqual(other.get("/api/transactions").json[0]["note"], "+补记")

    def test_text_transfer_reuses_accounts(self):
        r = self.c.post("/api/text-transactions", json={"text": "从家庭银行卡转账到微信钱包45.5元"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.balances(), [-45.5, 45.5, 0, 0])

    def test_legacy_recurring_matches(self):
        self.add(occurred_on="2024-02-15")
        key = self.c.post("/api/recurring", json=self.rec).json["id"]
        r = self.c.post(f"/api/recurring/{key}/generate", json=dict(month="2024-02"))
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.summary()["expense"], 10)

    def test_mixed_operations_reconcile_to_cent(self):
        rng = random.Random(5727891)
        accounts = [self.bank, self.wallet, self.card, self.cash]
        saved = {}
        for i in range(120):
            kind = rng.choice(["expense", "income", "transfer"])
            cents = rng.randint(1, 200000)
            source, target = rng.sample(accounts, 2)
            category = {"expense": self.cats["购物"], "income": self.cats["工资"], "transfer": None}[kind]
            payload = dict(self.tx, type=kind, amount=cents / 100, account_id=source,
                           category_id=category, to_account_id=target if kind == "transfer" else None)
            if not saved or i % 4 in (0, 1):
                key = self.add(**payload)
            else:
                key = rng.choice(list(saved))
                url = f"/api/transactions/{key}"
                if i % 4 == 3:
                    self.assertEqual(self.c.delete(url).status_code, 200)
                    del saved[key]
                else:
                    self.assertEqual(self.c.patch(url, json=payload).status_code, 200)
            if i % 4 != 3:
                saved[key] = (kind, cents, source, target)
            expected = dict.fromkeys(accounts, 0)
            for t, n, a, b in saved.values():
                expected[a] += n if t == "income" else -n
                if t == "transfer":
                    expected[b] += n
            self.assertEqual([round(v * 100) for v in self.balances()], list(expected.values()), i)


def invalid_creation(**changes):
    def check(self):
        values = dict(self.tx, **changes)
        if changes.get("category_id") == "income":
            values["category_id"] = self.cats["工资"]
        self.reject(self.c.post("/api/transactions", json=values))
        self.assertEqual(self.balances(), [0, 0, 0, 0])
    return check


for case, changes in {
    "zero": dict(amount=0), "negative": dict(amount=-5), "sub_cent": dict(amount=0.001),
    "missing_amount": dict(amount=None), "wrong_category_type": dict(category_id="income"),
    "invalid_calendar_day": dict(occurred_on="2024-02-30"), "unknown_type": dict(type="other"),
    "missing_member": dict(member_id=0), "missing_account": dict(account_id=0),
}.items():
    setattr(LedgerChecks, "test_reject_" + case, invalid_creation(**changes))
