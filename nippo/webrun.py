"""What the page's buttons do: answer a paused draft, or start a day's run in a background thread.

Anything that calls a model or M-HUB (a new run, a redo, a channel change, a draft for a picked contact, a send) runs
in one background thread, so the single-threaded HTTP server keeps answering; approve / edit / cancel / write call
neither and run in the request. One job at a time; both threads use the same SQLite checkpointer (SqliteSaver
serialises access with its own lock).

Send (delivery.py) is a separate press after approval, refused unless NIPPO_SEND enabled `sender`.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from langgraph.types import Command

from nippo import contacts, delivery
from nippo.agent import AgentStopped, ModelConfigError, provider_label
from nippo.claude_cli import ClaudeCLIError
from nippo.graph import Deps, _header_ok, awaiting_draft, awaiting_write, thread_config
from nippo.report import suggest
from nippo.sources import ICT

logger = logging.getLogger("nippo.web")


@dataclass
class Site:
    root: Path
    app: Any                # compiled graph with the SqliteSaver checkpointer
    drafter: Any            # used only by a redo; loaded lazily so approve/edit/cancel need no key
    day: date               # default when no starter is configured
    port: int = 0
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    flash: dict[str, str] = field(default_factory=dict)
    # start button: (day, say) -> Deps for a fresh run; None hides the button
    starter: Callable[[date, Callable[[str], None]], Deps] | None = None
    job: dict[str, Any] = field(default_factory=dict)   # the one background job: day, kind, step, running, t0, since,
    #                                                   here (graph node running now), ran (nodes done, in order)
    sender: delivery.OpenTools | None = None  # M-HUB tools for the Send button; None = sending off
    review: Any = None  # nippo.review.web.ReviewSite: the /review pages; None hides them
    lock: threading.Lock = field(default_factory=threading.Lock)

    def today(self) -> date:
        """Follow the date in Vietnam when runs can be started, otherwise keep the supplied day."""
        return self.day if self.starter is None else datetime.now(ICT).date()

    def busy(self, day: date | None = None) -> bool:
        return bool(self.job.get("running")) and (day is None or self.job.get("day") == day.isoformat())


class Err(str):
    """A failure: the page shows it in red, as an alert."""


MAX_PURPOSE = 300  # what the human wants said, typed in the picker


class Warn(str):
    """Nothing was done (a refusal, a stale or empty form): shown in amber."""


def has_work(st: Any) -> bool:
    """A draft waits for a decision, or an approved/failed one waits for a retry: a new run would drop it."""
    return bool(st.interrupts) or awaiting_write(st) or awaiting_draft(st)


Say = Callable[..., None]  # say(step="", node="", done=False): progress line, and which graph node runs / ran


def _run(app: Any, inp: Any, cfg: dict, deps: Deps, say: Say = lambda *_, **__: None) -> str:
    import anthropic
    from langchain.agents.structured_output import StructuredOutputValidationError

    out: list[str] = []
    calls = 0
    try:
        for ns, mode, chunk in app.stream(inp, cfg, context=deps, stream_mode=["custom", "updates", "tasks"],
                                         subgraphs=True):
            if mode == "tasks":  # a top-level node starts (has triggers) or ends: the page paints it on the graph
                if not ns:
                    say(node=chunk["name"], done="triggers" not in chunk)
                continue
            if mode == "custom":  # one event per tool call of the report agent
                calls += 1
                say(f"Agent đang tìm bằng chứng: {calls} tool call…")
                continue
            if ns:
                continue
            for node, u in chunk.items():
                if node == "gather":
                    say(f"Agent đã trả báo cáo (lần {u['attempts']}); Python đang kiểm chứng…")
                elif node == "finalize":
                    out.append("Đã ghi báo cáo." + ("" if u.get("target") else
                               " Không có việc bị chặn nên agent không tự soạn tin nhắc; muốn nhắn cho việc nào, "
                               "dùng mục “✉ Soạn tin cho một việc khác”."))
                    say("Đã ghi báo cáo; agent đang soạn tin nhắc…" if u.get("target") else "Đã ghi báo cáo.")
                elif node == "write":
                    out.append(u["saved"])
                elif node == "draft":
                    out.append("Agent đã soạn bản nháp mới; hãy đọc lại bên dưới.")
                elif node == "review" and u["decision"]["type"] == "cancel":
                    out.append("Đã hủy: không lưu bản nháp.")
    except StructuredOutputValidationError as exc:
        return Err(f"Model không trả về kết quả hợp lệ ({exc}). Bấm nút bên dưới để thử lại.")
    except AgentStopped as exc:
        return Err(f"{exc}. Bấm nút bên dưới để thử lại.")
    except anthropic.APIError as exc:
        return Err(f"Lỗi gọi model {provider_label()} ({type(exc).__name__}). Kiểm tra mạng và key trong .env, rồi thử lại.")
    except ClaudeCLIError as exc:
        return Err(f"{exc}. Kiểm tra lệnh claude đã đăng nhập (chạy thử: claude -p hi), rồi thử lại.")
    except ModelConfigError as exc:  # missing key or bad NIPPO_PROVIDER, raised when a redo first builds the model
        return Err(f"{exc} Sửa .env, khởi động lại nippo web rồi thử lại.")
    except OSError as exc:
        return Err(f"Lỗi ghi file ({exc}). Sửa lỗi rồi thử lại bằng nút bên dưới.")
    if app.get_state(cfg).interrupts:
        out.append("Có bản nháp đang chờ duyệt bên dưới.")
    return " ".join(out) or "Xong."


def _spawn(site: Site, day: date, kind: str, step: str, work: Callable[[Say], str]) -> str:
    """Run `work(say)` in the background; the page polls /status for `say`'s steps and shows the result when done."""
    with site.lock:
        if site.busy():
            return Warn(f"Đang chạy ngày {site.job['day']}; chờ xong đã.")
        now = time.time()
        site.job = {"day": day.isoformat(), "kind": kind, "step": step, "running": True, "t0": now, "since": now,
                    "here": "", "ran": []}
    threading.Thread(target=_job, args=(site, day, work), name=f"nippo-{kind}-{day}", daemon=True).start()
    return ""


def _job(site: Site, day: date, work: Callable[[Say], str]) -> None:
    def say(step: str = "", node: str = "", done: bool = False) -> None:
        job = site.job
        if node and done:
            job["ran"] = [*job.get("ran", []), node]
            if job.get("here") == node:
                job["here"] = ""
        elif node:
            job["here"] = node
        if step:
            job["step"] = step
        job["since"] = time.time()

    msg = ""
    try:
        msg = work(say)
    except Exception as exc:  # noqa: BLE001 - fetch (network, M-HUB), plan, model setup or a draft: show it on the page
        logger.exception("background job failed")
        msg = Err(f"Không chạy được ({type(exc).__name__}: {str(exc).rstrip('.')}). Sửa lỗi rồi bấm lại; chi tiết ở terminal.")
    finally:
        site.flash[day.isoformat()] = msg or "Xong."
        site.job["running"] = False


def start(site: Site, day: date, form: dict[str, str]) -> str:
    """Fresh run of the day: fetch → plan if missing → graph until the draft waits for a decision."""
    if site.starter is None:
        return Warn("Trang này không hỗ trợ chạy báo cáo mới.")
    cfg = thread_config(day.isoformat())
    if has_work(site.app.get_state(cfg)) and form.get("replace") != "1":  # also without JS (the dialog is JS)
        return Warn("Chưa chạy lại: ngày này còn bản nháp chờ xử lý. Đánh dấu ô “Bỏ bản nháp đang chờ” rồi bấm lại.")
    starter = site.starter

    def work(say: Say) -> str:
        deps = starter(day, say)
        site.app.checkpointer.delete_thread(cfg["configurable"]["thread_id"])  # one fresh thread per day and run
        say(f"Agent đang đối chiếu {len(deps.plan['tasks'])} việc với {len(deps.cache.chat)} tin chat "
            f"và {len(deps.cache.issues)} issue Backlog…")
        return _run(site.app, {"followup": True}, cfg, deps, say)
    return _spawn(site, day, "start", "Đang chuẩn bị…", work)


def send(site: Site, day: date, form: dict[str, str]) -> str:
    """The separate Send press: checked here again (the page may be old), then sent in the background."""
    if site.sender is None:
        return Warn("Gửi đang tắt. Cần NIPPO_SEND=1 và MHUB_API_KEY trong .env.")
    if form.get("confirm") != "1":
        return Warn("Chưa gửi: hãy đánh dấu ô xác nhận nội dung và nơi nhận.")
    opener = site.sender

    def work(say: Say) -> str:
        try:
            return delivery.send(site.root, day, form, opener, say)
        except delivery.NotSent as exc:
            return Err(str(exc)) if exc.failed else Warn(str(exc))
        except delivery.Unknown as exc:
            return Err(str(exc))
    return _spawn(site, day, "send", "Đang chuẩn bị gửi…", work)


def reconcile(site: Site, day: date, form: dict[str, str]) -> str:
    if form.get("confirm") != "1":
        return Warn("Hãy đánh dấu ô xác nhận đã kiểm tra trên Chat/Backlog.")
    try:
        return delivery.reconcile(site.root, day, form.get("task_id", ""), form.get("verdict", ""))
    except delivery.NotSent as exc:
        return Warn(str(exc))


def draft_for(site: Site, day: date, form: dict[str, str]) -> str:
    """A message for a report row once the human named its contact (and, unless the row is blocked, what to say):
    re-enter the graph right after finalize."""
    if site.busy():  # check before changing the plan or the checkpoint: _spawn would refuse after
        return Warn(f"Đang chạy ngày {site.job['day']}; chờ xong đã.")
    app, cfg = site.app, thread_config(day.isoformat())
    st = app.get_state(cfg)
    if has_work(st) or st.next:
        return Warn("Còn bản nháp hoặc lần chạy đang dở: xử lý xong rồi chọn người nhận.")
    row = next((r for r in st.values.get("rows", []) if r["task"]["id"] == form.get("task_id")), None)
    if row is None or "overdue" not in row:
        return Warn("Không thấy việc này trong báo cáo đã ghi; không làm gì.")
    purpose = " ".join(form.get("purpose", "").split())[:MAX_PURPOSE]
    if not purpose and suggest(row)["kind"] != "follow_up":
        return Warn("Việc này không bị chặn: hãy ghi muốn nói gì để agent soạn.")
    contact, why = contacts.parse(form, contacts.members(site.root, day, row["task"]["id"]))
    if why:
        return Warn(why)
    old = row["task"].get("contact") or {}
    if "backlog_id" not in form and isinstance(old.get("backlog_id"), int):  # no member list shown: keep it
        contact["backlog_id"] = old["backlog_id"]
    task = {**row["task"], "contact": contact}
    channel = form.get("channel") if form.get("channel") in delivery.CHANNELS else delivery.default_channel(task)
    if not _header_ok(task):
        return Warn("Mã việc hoặc người nhận có ký tự không hợp lệ.")
    saved = form.get("save") == "1" and contacts.save(site.root, day, task["id"], contact, channel)
    values = {"target": {**row, "task": task, "purpose": purpose}, "channel": channel, "followup": True, "skipped": "", "feedback": "",
              "redrafts": 0, "decision": {}, "saved": ""}
    app.update_state(cfg, values, as_node="finalize")  # finalize's edge then goes to draft → review
    deps = Deps(day, site.root, site.drafter)
    step = "Agent đang soạn tin nhắc" + (" (đã lưu người nhận vào kế hoạch)…" if saved else "…")
    return _spawn(site, day, "draft", step, lambda say: _run(app, None, cfg, deps, say))


def act(site: Site, day: date, form: dict[str, str]) -> str:
    """Apply one button press. The decision goes to the interrupt the page showed, never to a newer one."""
    if site.busy(day):
        return Warn("Đang chạy ngày này; chờ xong rồi bấm lại.")
    handler = {"start": start, "send": send, "reconcile": reconcile, "contact": draft_for}.get(form.get("action", ""))
    if handler:
        return handler(site, day, form)
    app, cfg = site.app, thread_config(day.isoformat())
    st = app.get_state(cfg)
    if form.get("action") == "write":
        if not awaiting_write(st):
            return Warn("Không có bản nháp nào chờ ghi file.")
        return _run(app, None, cfg, Deps(day, site.root))
    if form.get("action") == "draft":
        if not awaiting_draft(st):
            return Warn("Không có bản nháp nào cần soạn lại.")
        deps = Deps(day, site.root, site.drafter)
        return _spawn(site, day, "draft", "Agent đang soạn lại bản nháp…", lambda say: _run(app, None, cfg, deps, say))
    pending = next((p for p in st.interrupts if p.id == form.get("interrupt_id")), None)
    if pending is None:
        return Warn("Bản nháp này không còn chờ duyệt (đã xử lý ở nơi khác hoặc đã có bản mới). Không làm gì; hãy xem lại.")
    text = form.get("body" if form.get("action") == "edit" else "message", "").strip()
    if form.get("action") in ("edit", "redo") and not text:  # an empty edit would become a cancel
        return Warn("Nội dung đang trống: chưa làm gì.")
    decision = {"approve": {"type": "approve"}, "cancel": {"type": "cancel"}, "edit": {"type": "edit", "body": text},
                "redo": {"type": "redo", "message": text},
                "channel": {"type": "channel", "channel": form.get("channel", "")}}.get(form.get("action", ""))
    if decision is None:
        return Warn("Thao tác không hợp lệ.")
    if decision["type"] == "channel" and form.get("channel") in (None, "", pending.value.get("channel")):
        return Warn("Chưa đổi: hãy chọn một kênh khác kênh hiện tại.")
    cmd, deps = Command(resume={pending.id: decision}), Deps(day, site.root, site.drafter)
    if decision["type"] in ("redo", "channel"):  # calls the model: keep the server answering meanwhile
        step = "Agent đang soạn lại cho kênh mới…" if decision["type"] == "channel" else "Agent đang soạn lại bản nháp theo góp ý…"
        return _spawn(site, day, "draft", step, lambda say: _run(app, cmd, cfg, deps, say))
    return _run(app, cmd, cfg, deps)
