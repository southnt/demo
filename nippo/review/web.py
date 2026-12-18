"""The /review pages inside `nippo web`: same server, same token cookie, CSP and Host checks (nippo/web.py).

Buttons resume the run's pending interrupt with a decision, bound to the interrupt id the page showed (an old tab
gets a warning, not a wrong decision). Steps that may call a model or M-HUB (start, say, daily_summary, yes, continue, send) run in
one background thread while the page polls /review/status; code-only steps run inside the request.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from langgraph.types import Command

from nippo.review import config, daily, delta
from nippo.review.graph import RDeps, thread
from nippo.review.ledger import Ledger, LimitHit
from nippo.review.send import NotSent, OpenTools, Unknown, send
from nippo.sources import ICT, has_secret
from nippo.webrun import Err, Warn

logger = logging.getLogger("nippo.review")
PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]{1,30}")
RUN_ID = re.compile(r"[A-Z][A-Z0-9_]{1,30}-\d{8}-\d{6}-[0-9a-f]{4}")
Say = Callable[..., None]


@dataclass
class ReviewSite:
    root: Path
    app: Any                                    # compiled review graph with its SqliteSaver
    make_deps: Callable[[Callable[[str], None]], RDeps]
    ledger: Ledger
    sender: OpenTools | None = None             # M-HUB tools for 📤; None = real sending off
    projects: list[tuple[str, str]] = field(default_factory=list)  # (key, name) from M-HUB for the picker
    job: dict[str, Any] = field(default_factory=dict)
    flash: dict[str, str] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def busy(self, run: str | None = None) -> bool:
        return bool(self.job.get("running")) and (run is None or self.job.get("run") == run)

    def runs(self) -> list[str]:
        ids = delta.run_ids(self.app.checkpointer)
        return sorted(ids, key=lambda r: r.rsplit("-", 3)[-3:], reverse=True)

    # ---------- HTTP glue (called by nippo/web.py) ----------

    def get(self, path: str, q: dict[str, str], token: str) -> tuple[int, str, str]:
        import json

        from nippo.review.page import page

        if path == "/review/status":
            j, now = (self.job if self.busy() else {}), time.time()
            body = {"running": bool(j), "step": j.get("step", ""), "elapsed": int(now - j.get("t0", now)),
                    "idle": int(now - j.get("since", now)), "here": j.get("here", "")}
            steps = j.get("steps", [])
            body |= {"ran": [n for n, _, _ in steps], "took": [t for _, t, _ in steps], "marks": [k for _, _, k in steps]}
            return 200, json.dumps(body, ensure_ascii=False), "application/json; charset=utf-8"
        if path != "/review":
            return 404, "Not found", "text/plain; charset=utf-8"
        run = q.get("run", "")
        try:
            return 200, page(self, token, run, self.flash.pop(run or "_", "")), "text/html; charset=utf-8"
        except Exception as exc:  # e.g. SQLite busy while a run writes: say so, keep serving
            logger.exception("review page failed")
            return 500, f"Không dựng được trang ({type(exc).__name__}: {exc}). Tải lại trang sau.", "text/plain; charset=utf-8"

    def post(self, form: dict[str, list[str]]) -> str:
        """Apply one press; return where to redirect."""
        run = _one(form, "run")
        try:
            msg, run = act(self, form, run)
        except Exception as exc:  # keep the server up; the page shows the error
            logger.exception("review action failed")
            msg = Err(f"Lỗi không lường trước ({type(exc).__name__}: {exc}). Xem terminal.")
        if msg:
            self.flash[run or "_"] = msg
        return f"/review?run={run}" if run else "/review"


def _one(form: dict[str, list[str]], key: str) -> str:
    vals = [v for v in form.get(key, []) if v.strip()]
    return vals[-1].strip() if vals else ""


def new_run_id(project: str) -> str:
    return f"{project}-{datetime.now(ICT):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def _stream(rs: ReviewSite, inp: Any, run: str, say: Say, at: dict | None = None) -> str:
    """Run the graph until it pauses. `at`: a past checkpoint's config to continue from instead (time travel: a fork)."""
    deps = rs.make_deps(lambda s: say(step=s))
    for mode, chunk in rs.app.stream(inp, at or thread(run), context=deps, stream_mode=["tasks", "updates"]):
        if mode == "tasks":
            mark = "err" if chunk.get("error") else "pause" if chunk.get("interrupts") else "ok"
            say(node=chunk["name"], done="triggers" not in chunk, mark=mark)
            if "triggers" in chunk:
                say(step=STEP.get(chunk["name"], f"Đang chạy {chunk['name']}…"))
    st = rs.app.get_state(thread(run))
    if st.interrupts:
        return ""
    return "" if not st.next else Warn(f"Dừng ở {', '.join(st.next)}: bấm Chạy tiếp từ checkpoint.")


STEP = {"scope": "Đọc cấu hình dự án…", "fetch": "Đang đọc ticket qua M-HUB (chỉ tool đọc)…",
        "compare": "Đang so với lượt trước…", "scan": "Code đang tìm vấn đề…",
        "brief": "Model đang viết tóm tắt…", "understand": "Model đang hiểu lời bạn…", "answer": "Code đang trả lời…",
        "apply_change": "Áp dụng thay đổi…", "validate": "Code đang kiểm ticket vừa bấm 📤…", "record": "Ghi bản duyệt…"}


def _spawn(rs: ReviewSite, run: str, kind: str, step: str, work: Callable[[Say], str]) -> str:
    with rs.lock:
        if rs.busy():
            return Warn("Agent đang chạy một việc khác; chờ xong đã.")
        now = time.time()
        rs.job = {"run": run, "kind": kind, "step": step, "running": True, "t0": now, "since": now, "here": "",
                  "steps": [], "started": {}}

    def say(step: str = "", node: str = "", done: bool = False, mark: str = "ok") -> None:
        """Progress for /review/status. mark: ok, err (the node raised) or pause (it stopped at interrupt())."""
        j, now = rs.job, time.monotonic()
        if node and done:
            began = j.get("started", {}).pop(node, now)
            # one list swapped in whole: a poll never sees a node without its seconds
            j["steps"] = [*j.get("steps", []), (node, round(now - began, 1), mark)]
            if j.get("here") == node:
                j["here"] = ""
        elif node:
            j["here"] = node
            j.setdefault("started", {})[node] = now
        if step:
            j["step"] = step
        j["since"] = time.time()

    def go() -> None:
        msg = ""
        try:
            msg = work(say)
        except (NotSent, LimitHit) as exc:
            msg = Err(str(exc)) if getattr(exc, "failed", False) else Warn(str(exc))
        except Unknown as exc:
            msg = Err(str(exc))
        except Exception as exc:  # M-HUB / model / disk: shown on the page, details in the terminal
            logger.exception("review job failed")
            msg = Err(f"Không chạy được ({type(exc).__name__}: {str(exc)[:300]}). Sửa lỗi rồi bấm lại; chi tiết ở terminal.")
        finally:
            if msg:
                rs.flash[run or "_"] = msg
            rs.job["running"] = False
    threading.Thread(target=go, name=f"review-{kind}", daemon=True).start()
    return ""


def _decision(form: dict[str, list[str]], stage: str) -> tuple[dict | None, str]:
    action = _one(form, "action")
    if action == "daily_summary" and stage == "review":
        windows = form.get("window", [])
        if len(windows) == 1 and windows[0] in daily.WINDOWS:
            return {"type": action, "window": windows[0]}, action
        return None, ""
    if action == "say" and stage == "review":
        text = _one(form, "chip") or _one(form, "text")  # a pressed chip wins over what is typed in the box
        if not text:
            return None, ""
        if has_secret(text):  # LangGraph keeps the resume value in the checkpoint: a credential must not get that far
            return {"type": "say", "text": "", "blocked": "secret"}, "say"
        return {"type": "say", "text": text}, "say"
    if stage == "review" and action == "remind":  # the body as typed: graph.validate cleans it, the hash covers the result
        lang = _one(form, "lang") if _one(form, "lang") in config.LANGS else ""
        body = (form.get(f"body_{lang}") if lang else None) or form.get("body") or [""]  # the box of the chosen language
        return {"type": "send", "key": _one(form, "key"), "body": body[-1], "lang": lang}, action
    if stage == "confirm" and action in ("yes", "no"):
        return {"type": action}, action
    return None, ""


def act(rs: ReviewSite, form: dict[str, list[str]], run: str) -> tuple[str, str]:
    action = _one(form, "action")
    if action == "start":
        project = _one(form, "project").upper()
        if not PROJECT_KEY.fullmatch(project):
            return Warn("Mã dự án không hợp lệ (ví dụ ACME)."), ""
        run = new_run_id(project)
        return _spawn(rs, run, "start", f"Bắt đầu review {project}…",
                      lambda say: _stream(rs, {"run_id": run, "project": project}, run, say)), run
    if action == "scan_chat" and not run and config.chat_mine(rs.root).enabled:
        return _spawn(rs, run, action, "Đang quét Chat…", lambda say: _scan_chat(rs, {}, say)), run
    if action == "chat_mine_dismiss":
        from nippo.review.chat_mine_store import dismiss

        if run and (not RUN_ID.fullmatch(run) or run not in rs.runs()):
            return Warn("Không thấy lượt review này."), ""
        if dismiss(rs.root, config.chat_mine(rs.root), _one(form, "message_id")):
            return "Đã ẩn mục này trên máy.", run
        return Warn("Mục này không còn trong danh sách."), run
    if not RUN_ID.fullmatch(run) or run not in rs.runs():
        return Warn("Không thấy lượt review này."), ""
    if rs.busy(run):
        return Warn("Lượt này đang chạy; chờ xong rồi bấm lại."), run
    st = rs.app.get_state(thread(run))
    if action == "continue":
        if st.interrupts or not st.next:
            return Warn("Lượt này không dừng giữa chừng; không có gì để chạy tiếp."), run
        return _spawn(rs, run, "continue", "Chạy tiếp từ checkpoint…", lambda say: _stream(rs, None, run, say)), run
    if action in ("send", "reconcile"):
        return _send(rs, form, run, st.values, action), run
    if action == "rewind":
        return _rewind(rs, form, run, st), run
    pending = next((p for p in st.interrupts if p.id == _one(form, "interrupt_id")), None)
    if pending is None:
        return Warn("Bước này không còn chờ bạn (đã xử lý ở tab khác hoặc đã sang bước mới). Không làm gì; xem lại trang."), run
    if action == "scan_chat" and pending.value.get("stage") == "review":
        if not config.chat_mine(rs.root).enabled:
            return Warn("Quét Chat đang tắt (chat_mine.enabled trong review.json)."), run
        return _spawn(rs, run, action, "Đang quét Chat…", lambda say: _scan_chat(rs, st.values, say)), run
    decision, kind = _decision(form, pending.value.get("stage", ""))
    if decision is None:
        return Warn("Thao tác không hợp lệ ở bước này (hoặc tin nhắn trống)."), run
    cmd = Command(resume={pending.id: decision})
    if kind == "remind":
        return _remind(rs, cmd, run, st.values, decision["key"]), run
    if kind == "daily_summary":
        return _spawn(rs, run, kind, "Đang tóm tắt ngày…", lambda say: _stream(rs, cmd, run, say)), run
    if kind in ("say", "yes"):  # may call the model: keep the server answering
        step = "Model đang hiểu lời bạn…" if kind == "say" else "Áp dụng thay đổi và quét lại…"
        return _spawn(rs, run, kind, step, lambda say: _stream(rs, cmd, run, say)), run
    return _stream(rs, cmd, run, lambda *_, **__: None), run


def _scan_chat(rs: ReviewSite, state: dict, say: Say) -> str:
    import asyncio

    from nippo.review import chat_mine, chat_mine_store

    mine = config.chat_mine(rs.root)
    try:
        say(step="Đang tìm việc của bạn trong Chat…")
        chat = rs.make_deps(say).chat
        source = chat(state.get("project", "")) if chat else None
        personal = asyncio.run(chat_mine.scan(source, mine))
        visible = chat_mine_store.save(rs.root, mine, personal)
    except Exception:  # noqa: BLE001 - never log private payloads
        return Warn("Không cập nhật được việc của bạn từ Chat.")
    msg = f"Đã quét Chat · {len(visible.items)} việc của bạn"
    return Warn(msg + " · Chưa quét đủ.") if personal.coverage == "partial" else msg


def _remind(rs: ReviewSite, cmd: Command, run: str, v: dict, key: str) -> str:
    """One 📤 press: refuse early when nothing could be sent, resume `review` (validate → record, code only, inside the
    request: the approval is in the checkpoint before anything goes out), then send only the approval this press made."""
    cfg = config.project(rs.root, v["project"])  # review.json now, as at send
    if why := cfg.send_lock(key):
        return Warn(f"Không gửi {key}: {why}.")
    if rs.sender is None:
        return Warn("Gửi thật đang tắt (cần NIPPO_SEND=1 và MHUB_API_KEY trong .env); không ghi gì.")
    if rs.busy():  # the send runs as the one background job: never record an approval that could not start sending
        return Warn("Agent đang chạy một việc khác; chờ xong rồi bấm 📤 lại.")
    before = {a["approval_id"] for a in v.get("approvals") or []}
    msg = _stream(rs, cmd, run, lambda *_, **__: None)
    after = rs.app.get_state(thread(run)).values
    new = [a for a in after.get("approvals") or [] if a["approval_id"] not in before]
    if not new:
        rej = (after.get("selection") or {}).get("rejected") or []
        why = "; ".join(f'{r["key"]}: {r["reason"]}' for r in rej) or "ticket không còn nhắc được"
        return msg or Warn(f"Không gửi {why}.")
    rec = new[-1]
    return _spawn(rs, run, "send", f'Đang chuẩn bị gửi {rec["key"]}…',
                  lambda say: send(rec, cfg, rs.ledger, rs.sender, lambda s: say(step=s)))


def rewind_targets(rs: ReviewSite, run: str, st: Any) -> list[Any]:
    """Earlier `review` pauses this run may go back to, newest first. Empty unless the run waits at `review` right now.
    Only pauses with the same approvals as now: the send ledger keys on them, so a branch must never hide one."""
    from nippo.review.lgview import branch

    if not st.interrupts or st.interrupts[0].value.get("stage") != "review":
        return []
    chain = branch(list(rs.app.get_state_history(thread(run))))
    have = [a["approval_id"] for a in st.values.get("approvals") or []]

    def paused(s: Any) -> bool:
        return (bool(s.interrupts) and s.next == ("review",) and s.interrupts[0].value.get("stage") == "review"
                and [a["approval_id"] for a in s.values.get("approvals") or []] == have)
    # a pause right before another pause is the same moment (the replay a ⏪ makes): offer only the newer one
    return [s for i, s in enumerate(chain) if i and paused(s) and not paused(chain[i - 1])]


def _rewind(rs: ReviewSite, form: dict[str, list[str]], run: str, st: Any) -> str:
    """⏪ Fork from an earlier `review` pause: LangGraph re-runs `review` from that checkpoint, which pauses again with
    the State of that moment. The old branch stays in the history. Code only, no model, no M-HUB."""
    from nippo.review.lgview import short_id
    from nippo.sources import to_ict

    if not any(p.id == _one(form, "interrupt_id") for p in st.interrupts):
        return Warn("Bước này không còn chờ bạn (đã xử lý ở tab khác hoặc đã sang bước mới). Không làm gì; xem lại trang.")
    want = _one(form, "checkpoint")
    target = next((s for s in rewind_targets(rs, run, st) if s.config["configurable"]["checkpoint_id"] == want), None)
    if target is None:
        return Warn("Không quay lại được điểm này: chỉ về được một điểm dừng `review` trước đó của nhánh hiện tại, "
                    "khi lượt đang chờ ở `review`, cùng các bản duyệt như bây giờ.")
    msg = _stream(rs, None, run, lambda *_, **__: None, at=target.config)
    when = to_ict(target.created_at).strftime("%H:%M:%S") if target.created_at else ""
    return msg or (f"⏪ Đã quay lại điểm dừng lúc {when} (checkpoint {short_id(want)}): State, hội thoại và bộ lọc như lúc đó. "
                   "Nhánh cũ vẫn nằm trong lịch sử checkpoint.")


def _send(rs: ReviewSite, form: dict[str, list[str]], run: str, v: dict, action: str) -> str:
    rec = next((a for a in v.get("approvals", []) if a["approval_id"] == _one(form, "approval_id")), None)
    if rec is None:
        return Warn("Không thấy bản duyệt này trong lượt; không gửi.")
    if _one(form, "confirm") != "1":
        return Warn("Chưa làm gì: hãy đánh dấu ô xác nhận.")
    if action == "reconcile":
        try:
            return rs.ledger.reconcile(rec["approval_id"], _one(form, "verdict"))
        except LimitHit as exc:
            return Warn(str(exc))
    cfg = config.project(rs.root, v["project"])  # review.json now: a later send_only / limit / un-declare wins
    return _spawn(rs, run, "send", f'Đang chuẩn bị gửi {rec["key"]}…',
                  lambda say: send(rec, cfg, rs.ledger, rs.sender, lambda s: say(step=s)))
