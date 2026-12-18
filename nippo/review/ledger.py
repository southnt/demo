"""Persistent send limits and daily summary reservations, independent of review checkpoints.

A send reserves its row inside one IMMEDIATE transaction that also re-checks the limits; only then does the send call
start. A row stays "sending" until the call answers; a timeout or unreadable answer makes it "unknown", which counts
against the limits and is never retried until a human checks Backlog.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from nippo.delivery import LIVE_SEND
from nippo.review.config import Limits
from nippo.review.rules import DAY

COUNTED = ("sending", "sent", "unknown")


class LimitHit(Exception):
    """A limit or an earlier send refuses this one: nothing was reserved."""


class Ledger:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.lock = threading.Lock()
        self.conn.execute("""CREATE TABLE IF NOT EXISTS sends (
            approval_id TEXT PRIMARY KEY, run_id TEXT, project TEXT, issue_key TEXT, assignee_id INTEGER,
            state TEXT, at REAL, body_sha TEXT, receipt TEXT DEFAULT '', error TEXT DEFAULT '', pid INTEGER)""")

        self.conn.execute("""CREATE TABLE IF NOT EXISTS daily_summaries (
            run_id TEXT PRIMARY KEY, result TEXT)""")

    def reserve_summary(self, run: str) -> bool:
        """Commit before inference. A crash consumes the attempt even across forks."""
        with self.lock:
            return self.conn.execute("INSERT OR IGNORE INTO daily_summaries(run_id) VALUES (?)",
                                     (run,)).rowcount == 1

    def save_summary(self, run: str, result: dict) -> None:
        """Persist only checked lines, never raw output or prompts."""
        with self.lock:
            self.conn.execute("UPDATE daily_summaries SET result=? WHERE run_id=? AND result IS NULL",
                              (json.dumps(result, ensure_ascii=False), run))

    def cached_summary(self, run: str) -> dict | None:
        """None means unused, an empty dict means reserved without a result."""
        with self.lock:
            row = self.conn.execute("SELECT result FROM daily_summaries WHERE run_id=?", (run,)).fetchone()
        return json.loads(row[0] or "{}") if row else None

    def confirmed(self, project: str, start: float, end: float) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT approval_id,run_id,issue_key,at,body_sha,receipt FROM sends "
                "WHERE project=? AND state='sent' AND at BETWEEN ? AND ? ORDER BY at DESC, approval_id",
                (project, start, end)).fetchall()
        fields = ("approval_id", "run_id", "key", "at", "sha", "receipt")
        return [dict(zip(fields, row, strict=True)) for row in rows]

    def history(self, project: str, since: float) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(
                f"SELECT issue_key, assignee_id, at, state FROM sends WHERE project=? AND at>=? AND state IN {COUNTED}",
                (project, since)).fetchall()
        return [{"key": k, "assignee_id": a, "at": at, "state": s} for k, a, at, s in rows]

    def get(self, approval_id: str) -> dict:
        with self.lock:
            row = self.conn.execute("SELECT state, at, receipt, error, pid FROM sends WHERE approval_id=?",
                                    (approval_id,)).fetchone()
        return {} if row is None else dict(zip(("state", "at", "receipt", "error", "pid"), row, strict=True))

    def reserve(self, rec: dict, limits: Limits, *, now: float | None = None) -> None:
        """Check every limit and write the row in one transaction; raise LimitHit instead of writing."""
        now = time.time() if now is None else now
        with self.lock:
            c = self.conn
            c.execute("BEGIN IMMEDIATE")
            try:
                if c.execute("SELECT 1 FROM sends WHERE approval_id=?", (rec["approval_id"],)).fetchone():
                    raise LimitHit("Bản duyệt này đã được gửi hoặc đang gửi; không gửi lần nữa.")
                q = f"SELECT COUNT(*) FROM sends WHERE project=? AND at>=? AND state IN {COUNTED}"
                if c.execute(q + " AND issue_key=?", (rec["project"], now - limits.ticket_days * DAY,
                                                     rec["key"])).fetchone()[0]:
                    raise LimitHit(f'{rec["key"]} đã được nhắc trong {limits.ticket_days} ngày qua.')
                if limits.person_per_day and c.execute(q + " AND assignee_id=?", (rec["project"], now - DAY,
                                                       rec["assignee_id"])).fetchone()[0] >= limits.person_per_day:
                    raise LimitHit(f'{rec["assignee"]} đã nhận đủ {limits.person_per_day} comment nhắc trong 24 giờ.')
                if limits.project_per_day and c.execute(q, (rec["project"], now - DAY)).fetchone()[0] >= limits.project_per_day:
                    raise LimitHit(f'Dự án {rec["project"]} đã gửi đủ {limits.project_per_day} comment nhắc trong 24 giờ.')
                c.execute("INSERT INTO sends (approval_id, run_id, project, issue_key, assignee_id, state, at, body_sha, pid) "
                          "VALUES (?,?,?,?,?,?,?,?,?)", (rec["approval_id"], rec["run_id"], rec["project"], rec["key"],
                                                         rec["assignee_id"], "sending", now, rec["sha"], _pid()))
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    def finish(self, approval_id: str, state: str, receipt: str = "", error: str = "") -> None:
        with self.lock:
            self.conn.execute("UPDATE sends SET state=?, receipt=?, error=? WHERE approval_id=?",
                              (state, receipt, error, approval_id))

    def reconcile(self, approval_id: str, verdict: str, now: float | None = None) -> str:
        """After "unknown", the human looked at Backlog: mark it sent, or free the approval for one more send.

        Read, check and update under the lock, and update only if the state is still the one checked. A "sending"
        row that another live process claimed less than LIVE_SEND ago may still finish: refuse, so its comment is
        not freed for a second send."""
        if verdict not in ("sent", "retry"):
            raise LimitHit("Thao tác không hợp lệ.")
        now = time.time() if now is None else now
        with self.lock:
            row = self.conn.execute("SELECT state, at, pid FROM sends WHERE approval_id=?", (approval_id,)).fetchone()
            if row is None or row[0] not in ("unknown", "sending"):
                raise LimitHit("Bản này không ở trạng thái “không rõ”; không làm gì.")
            state, at, pid = row
            if state == "sending" and _other_live(pid) and now - float(at or 0) < LIVE_SEND:
                raise LimitHit("Một tiến trình khác đang gửi bản này; chờ vài phút rồi xem lại.")
            if verdict == "sent":
                cur = self.conn.execute("UPDATE sends SET state='sent', error='người dùng xác nhận' "
                                        "WHERE approval_id=? AND state=?", (approval_id, state))
            else:
                cur = self.conn.execute("UPDATE sends SET state='retracted', approval_id=approval_id||'.'||? "
                                        "WHERE approval_id=? AND state=?", (str(time.time_ns()), approval_id, state))
            if cur.rowcount != 1:
                raise LimitHit("Trạng thái vừa đổi; xem lại trang.")
        return "Đã đánh dấu là đã gửi (bạn xác nhận)." if verdict == "sent" else "Đã mở lại: có thể bấm Gửi lần nữa."


def _pid() -> int:
    return os.getpid()


def _other_live(pid: Any) -> bool:
    """Another process with this pid still runs (this server's own sends are guarded by the web layer's busy())."""
    if not isinstance(pid, int) or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # exists, owned by someone else
        return True
    return True
