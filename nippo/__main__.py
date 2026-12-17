"""CLI: python -m nippo {fetch,init-plan,run,resume,graph,web} [--date YYYY-MM-DD] [--followup]."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from nippo.graph import awaiting_draft, awaiting_write
from nippo.sources import ICT, DayCache

PROJECT = Path(__file__).resolve().parent.parent
ROOT = Path(os.getenv("NIPPO_HOME", PROJECT))  # data/plans/reports/outbox live here
logger = logging.getLogger("nippo")


def cmd_fetch(day: date) -> None:
    from nippo.daily import fetch

    key = os.getenv("MHUB_API_KEY")
    if not key:
        sys.exit("Thiếu MHUB_API_KEY trong .env (xem README, mục 1).")
    print(f"Đã lưu dữ liệu vào {fetch(ROOT, day, key)}")


def _load_cache(day: date) -> DayCache:
    """Load data/<day>/, or exit with the command that creates it (instead of a traceback)."""
    from nippo.daily import data_ready

    if not data_ready(ROOT, day):
        sys.exit(f"Chưa có dữ liệu {ROOT / 'data' / day.isoformat()}. Chạy trước: uv run python -m nippo fetch --date {day}")
    return DayCache.load(ROOT, day)


def cmd_init_plan(day: date, force: bool) -> None:
    """Bootstrap a plan from open Backlog issues; add manual tasks / contacts by editing the JSON."""
    from nippo.daily import init_plan, plan_path

    if plan_path(ROOT, day).exists() and not force:
        sys.exit(f"{plan_path(ROOT, day)} đã có. Dùng --force để ghi đè.")
    _load_cache(day)
    path, n = init_plan(ROOT, day)
    print(f"Đã tạo {path} với {n} việc. Sửa file để thêm hints / contact / việc ngoài Backlog.")


def _print_event(ev: dict) -> None:
    detail = f'query="{ev["query"]}" → {ev["hits"]} tin' if ev["tool"] == "search_chat" else \
        ("có dữ liệu" if ev["found"] else "không có")
    print(f'  🔎 [{ev["task"]}] {ev["tool"]}: {detail}', flush=True)


def _decide(ask: dict) -> dict | None:
    """Show the paused draft; return the human decision, or None to decide later."""
    from nippo.delivery import CHANNELS

    print("\n──── Agent xin duyệt bản nháp (duyệt chỉ lưu file; gửi là nút riêng trên nippo web) ────")
    print(f'Việc: {ask["task_id"]}\nNgười nhận (từ kế hoạch): {ask["to"]}')
    channel = ask.get("channel", "")
    if channel in CHANNELS:
        why = (ask.get("channels") or {}).get(channel)
        print(f"Kênh (soạn cho): {CHANNELS[channel][0]} — {CHANNELS[channel][1]}" + (f" (chưa gửi được: {why})" if why else ""))
    if ask.get("send_problem"):
        print(f'⚠ Nội dung này sẽ không gửi được: {ask["send_problem"]}')
    print(f'Muốn nói (bạn viết): {ask["purpose"]}' if ask.get("purpose") else
          f'Lý do nhắc (model viết): {ask.get("blocker", "")}')
    print("Căn cứ đã kiểm chứng (hãy đọc xem có đúng là đang chờ không):")
    print("\n".join(f"  - {b}" for b in ask.get("basis", [])))
    print(f'Tiêu đề: {ask["subject"]}\n\n{ask["body"]}\n')
    redo = "  [r] yêu cầu soạn lại" if ask["can_redo"] else ""
    other = [k for k in CHANNELS if k != channel] if channel in CHANNELS else []
    swap = "  [c] đổi kênh" if other else ""
    choice = input(f"[a] duyệt  [e] sửa nội dung{redo}{swap}  [x] hủy  [l] để sau: ").strip().lower()
    if choice == "c" and other:
        for i, k in enumerate(other, 1):
            print(f"  {i}. {CHANNELS[k][0]}")
        pick = input("Chọn kênh (số), Enter để thôi: ").strip()
        if not (pick.isdigit() and 1 <= int(pick) <= len(other)):
            return None
        return {"type": "channel", "channel": other[int(pick) - 1]}
    if choice == "a":
        return {"type": "approve"}
    if choice == "e":
        body = input("Nội dung mới (một dòng): ").strip()
        if not body:  # an empty edit would become a cancel and drop the draft
            print("Nội dung trống: chưa làm gì.")
            return None
        return {"type": "edit", "body": body}
    if choice == "r" and ask["can_redo"]:
        return {"type": "redo", "message": input("Cần sửa gì: ").strip()}
    if choice == "l":
        return None
    return {"type": "cancel"}


def _print_step(update: dict) -> None:
    """One line per finished node of the graph (stream_mode="updates")."""
    for node, u in update.items():
        if node == "gather":
            print(f'  ✔ gather: agent trả báo cáo (lần {u["attempts"]})', flush=True)
        elif node == "check":
            for n in u["notes"]:
                print(f"  ⚠ kiểm tra: {n}")
            if u["retry"]:
                print("  ↩ check → gather: trả các trích dẫn bị loại về cho agent sửa", flush=True)
        elif node == "finalize":
            print("\n" + Path(u["paths"]["vi"]).read_text(encoding="utf-8"))
            if u["changes"]:
                print("🔁 Thay đổi so với lần chạy trước:\n" + "\n".join(f"  • {c}" for c in u["changes"]))
            print(f'Đã ghi: {", ".join(str(Path(p).relative_to(ROOT)) for p in u["paths"].values())}')
            if u.get("skipped"):
                print(f'⚠ {u["skipped"]}')
        elif node == "draft":
            print("  ✍ draft: agent soạn bản nháp", flush=True)
        elif node == "write":
            print(u["saved"])
        elif node == "review" and u["decision"]["type"] == "cancel":
            print("Không lưu bản nháp.")


def _answer(pending: Any, decision: dict) -> Any:
    """Bind the decision to the draft the human saw: if another run replaced it, LangGraph ignores this answer."""
    from langgraph.types import Command

    return Command(resume={pending.id: decision})


def _drive(app: Any, inp: Any, cfg: dict, deps: Any, day: date) -> None:
    """Stream the graph; at each pause ask the human, then resume with Command(resume=...)."""
    import anthropic
    from langchain.agents.structured_output import StructuredOutputValidationError

    from nippo.agent import AgentStopped
    from nippo.claude_cli import ClaudeCLIError

    try:
        while True:
            for ns, mode, chunk in app.stream(inp, cfg, context=deps, stream_mode=["custom", "updates"],
                                              subgraphs=True):
                if mode == "custom":
                    _print_event(chunk)
                elif not ns and "__interrupt__" not in chunk:
                    _print_step(chunk)
            pending = app.get_state(cfg).interrupts
            if not pending:
                return
            decision = _decide(pending[0].value)
            if decision is None:
                print(f"⏸ Đã lưu trạng thái. Duyệt sau bằng: uv run python -m nippo resume --date {day}")
                return
            inp = _answer(pending[0], decision)
    except (StructuredOutputValidationError, AgentStopped, ClaudeCLIError, anthropic.APIError) as exc:
        why = (f"Model không trả về kết quả hợp lệ (có thể bị cắt hoặc từ chối): {exc}"
               if isinstance(exc, StructuredOutputValidationError) else
               str(exc) if isinstance(exc, (AgentStopped, ClaudeCLIError)) else
               f"Lỗi gọi model {_label()} ({type(exc).__name__}: {exc}). Kiểm tra mạng và key trong .env")
        again = "resume" if awaiting_draft(app.get_state(cfg)) else "run"  # a failed draft keeps the report
        sys.exit(f"{why}. Chạy lại: uv run python -m nippo {again} --date {day}")
    except OSError as exc:
        again = "resume" if awaiting_write(app.get_state(cfg)) else "run"  # only an approved draft can resume
        sys.exit(f"Lỗi ghi file ({exc}). Sửa lỗi rồi chạy: uv run python -m nippo {again} --date {day}")


def _label() -> str:
    from nippo.agent import provider_label

    return provider_label()


def _setup(day: date) -> tuple[Any, dict, Any]:
    from nippo.agent import ModelConfigError, make_model
    from nippo.graph import build_graph, make_deps, open_checkpointer, thread_config

    plan_path = ROOT / "plans" / f"{day.isoformat()}.json"
    if not plan_path.exists():
        _load_cache(day)  # no data yet: say "fetch" first, not "init-plan" (which would fail too)
        sys.exit(f"Chưa có {plan_path}. Chạy: uv run python -m nippo init-plan --date {day}")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    cache = _load_cache(day)
    try:
        model = make_model()
    except ModelConfigError as exc:
        sys.exit(str(exc))
    print(f'🤖 Model {getattr(model, "model", "") or "mặc định"} qua API {_label()}: dữ liệu chat/Backlog cần cho báo cáo được gửi tới đó.')
    deps = make_deps(model, cache, plan, ROOT)
    return build_graph(open_checkpointer(ROOT)), thread_config(day.isoformat()), deps


def cmd_run(day: date, followup: bool) -> None:
    from langsmith.utils import get_env_var, tracing_is_enabled

    app, cfg, deps = _setup(day)
    st = app.get_state(cfg)
    if st.interrupts or awaiting_write(st) or awaiting_draft(st):
        print("⚠ Lần chạy trước còn bản nháp chưa lưu; chạy mới sẽ bỏ nó (dùng `resume` để xử lý).")
    app.checkpointer.delete_thread(cfg["configurable"]["thread_id"])  # one fresh thread per day and run
    if tracing_is_enabled():
        print(f'📊 LangSmith đang bật: trace (có nội dung chat/Backlog) gửi lên project "{get_env_var("PROJECT", default="default")}"')
    print(f"▶ Agent đang đối chiếu {len(deps.plan['tasks'])} việc với {len(deps.cache.chat)} tin chat "
          f"và {len(deps.cache.issues)} issue Backlog…")
    _drive(app, {"followup": followup}, cfg, deps, day)


def cmd_resume(day: date) -> None:
    """Needs only the checkpoint: the day's chat/plan files may have moved since the pause."""
    from nippo import agent
    from nippo.graph import (
        Deps,
        build_graph,
        lazy_drafter,
        open_checkpointer,
        thread_config,
    )

    app, cfg = build_graph(open_checkpointer(ROOT)), thread_config(day.isoformat())
    st = app.get_state(cfg)
    if awaiting_write(st):
        print(f"▶ Bản nháp ngày {day} đã được duyệt nhưng chưa ghi được file; ghi lại (không gọi model).")
        _drive(app, None, cfg, Deps(day, ROOT), day)
        return
    if awaiting_draft(st):
        print(f"▶ Lần soạn nháp ngày {day} bị lỗi; soạn lại từ checkpoint (gọi model, không chạy lại báo cáo).")
        _drive(app, None, cfg, Deps(day, ROOT, lazy_drafter(lambda: agent.make_model())), day)
        return
    if not st.interrupts:
        sys.exit(f"Không có bản nháp nào đang chờ duyệt cho ngày {day}.")
    print(f"▶ Tiếp tục lần chạy ngày {day} từ checkpoint (không gọi lại agent báo cáo).")
    pending = st.interrupts[0]
    decision = _decide(pending.value)
    if decision is None:
        print("⏸ Vẫn để sau.")
        return
    # Only a redo calls a model; build it then, even if the redo comes on a later draft in this session.
    _drive(app, _answer(pending, decision), cfg, Deps(day, ROOT, lazy_drafter(lambda: agent.make_model())), day)


def cmd_graph() -> None:
    from nippo.graph import build_graph

    print(build_graph().get_graph().draw_mermaid())


def _sender() -> Any:
    """M-HUB tools for the web Send button, only when NIPPO_SEND=1 and a key is set; otherwise sending stays off."""
    key = os.getenv("MHUB_API_KEY")
    if os.getenv("NIPPO_SEND", "").strip() != "1":
        return None
    if not key:
        print("⚠ NIPPO_SEND=1 nhưng thiếu MHUB_API_KEY: nút gửi vẫn tắt.")
        return None
    from nippo.sources import mhub_tools

    print("📤 Gửi đang bật (NIPPO_SEND=1): chỉ gửi khi bạn bấm 📤 trên một bản đã duyệt, bằng tài khoản M-HUB của bạn.")
    return lambda: mhub_tools(key)


def cmd_web(day: date, port: int) -> None:
    """Serve the daily report and project review on localhost."""
    from nippo import agent
    from nippo.daily import prepare
    from nippo.graph import build_graph, lazy_drafter, open_checkpointer
    from nippo.review import make_site
    from nippo.web import Site, serve

    site = Site(ROOT, build_graph(open_checkpointer(ROOT)), lazy_drafter(agent.make_model), day,
                starter=lambda d, say: prepare(ROOT, d, say), sender=_sender())
    site.review = make_site(ROOT, sender=site.sender)
    print("📋 Project review: /review trên cùng trang (đọc Backlog bằng tool đọc; gửi chỉ khi bạn bấm 📤).")
    serve(site, port)


def main() -> None:
    load_dotenv(PROJECT / ".env")
    logging.basicConfig(level=os.getenv("NIPPO_LOG", "WARNING"))
    p = argparse.ArgumentParser(prog="nippo", description="日報 Agent v2")
    p.add_argument("command", choices=["fetch", "init-plan", "run", "resume", "graph", "web"])
    p.add_argument("--date", default=datetime.now(ICT).date().isoformat(), help="YYYY-MM-DD (giờ VN)")
    p.add_argument("--followup", action="store_true", help="Sau báo cáo, soạn tin nhắc cho việc bị chặn")
    p.add_argument("--force", action="store_true", help="init-plan: ghi đè kế hoạch đã có")
    p.add_argument("--port", type=int, default=8765, help="web: cổng trên 127.0.0.1")
    a = p.parse_args()
    day = date.fromisoformat(a.date)
    if a.command == "fetch":
        cmd_fetch(day)
    elif a.command == "init-plan":
        cmd_init_plan(day, a.force)
    elif a.command == "run":
        cmd_run(day, a.followup)
    elif a.command == "resume":
        cmd_resume(day)
    elif a.command == "web":
        cmd_web(day, a.port)
    else:
        cmd_graph()


if __name__ == "__main__":
    main()
