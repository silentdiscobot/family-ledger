"""Request logs with local-date files and automatic gzip archives."""
import gzip
import json
import logging
import secrets
import shutil
import threading
import time
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

from flask import g, request, session


class DailyLogs:
    def __init__(self, root):
        self.access = Path(root) / "access-log"
        self.errors = Path(root) / "error-log"
        self.lock = threading.Lock()
        self.started = False

    def start(self):
        with self.lock:
            if not self.started:
                threading.Thread(target=self._schedule, name="ledger-log-archive", daemon=True).start()
                self.started = True

    def _schedule(self):
        while True:
            today = date.today()
            try:
                self.archive(today)
                midnight = datetime.combine(today + timedelta(days=1), datetime.min.time())
                time.sleep(max(1, midnight.timestamp() - time.time()))
            except OSError:
                logging.exception("Ledger log rotation failed, retrying in one minute")
                time.sleep(60)

    def archive(self, today):
        for folder in (self.access, self.errors):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{today}.log").touch(exist_ok=True)
            for source in folder.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].log"):
                if source.stem >= today.isoformat():
                    continue
                # Wait for a final pre-midnight append, then compress off the request lock.
                with self.lock:
                    if not source.is_file() or source.is_symlink():
                        continue
                archive = source.with_suffix(".log.gz")
                temp = source.with_suffix(".log.gz.tmp")
                with source.open("rb") as src, gzip.open(temp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                temp.replace(archive)
                source.unlink()

    def write(self, record):
        with self.lock:
            now = datetime.now().astimezone()
            line = json.dumps(dict(time=now.isoformat(timespec="milliseconds"), **record),
                              ensure_ascii=False, separators=(",", ":")) + "\n"
            folders = (self.access, self.errors) if "error" in record else (self.access,)
            for folder in folders:
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    with (folder / f"{now.date()}.log").open("a", encoding="utf-8") as stream:
                        stream.write(line)
                except OSError:
                    logging.exception("Cannot append ledger log in %s", folder)


def install_logs(app, root):
    app.extensions["ledger_logs"] = DailyLogs(root)

    @app.before_request
    def begin_log():
        if not app.testing:
            app.extensions["ledger_logs"].start()
        g.log_started = time.perf_counter()
        g.log_user = session.get("user_id")
        g.log_household = session.get("household_id")
        g.log_id = secrets.token_hex(8)

    @app.after_request
    def capture_status(response):
        g.log_status = response.status_code
        if g.get("log_id"):
            response.headers["X-Request-ID"] = g.log_id
        return response

    @app.teardown_request
    def finish_log(exc):
        started = g.pop("log_started", None)
        if started is None:
            return
        status = g.get("log_status", 500)
        # Only log route templates and numeric identifiers. URLs, payloads, exception
        # messages and source lines can include credentials, invite codes or ledger data.
        record = dict(request_id=g.log_id, method=request.method,
                      route=request.url_rule.rule if request.url_rule else None,
                      endpoint=request.endpoint, status=status,
                      user_id=g.log_user or session.get("user_id"),
                      household_id=g.log_household or session.get("household_id"),
                      duration_ms=round((time.perf_counter() - started) * 1000, 2))
        ids = {k: v for k, v in (request.view_args or {}).items() if isinstance(v, int)}
        if ids:
            record["ids"] = ids
        if session.get("ledger_view") in ("personal", "family"):
            record["view"] = session["ledger_view"]
        if g.get("log_actions"):
            record["actions"] = g.log_actions
        if exc is not None:
            record["error"] = type(exc).__name__
            record["trace"] = [f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                               for f in traceback.extract_tb(exc.__traceback__, limit=-12)]
        elif status >= 400 or g.get("log_error"):
            record["error"] = g.get("log_error", f"http_{status}")
        app.extensions["ledger_logs"].write(record)
