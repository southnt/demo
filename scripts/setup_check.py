"""Check that Project Review is ready to run on real data. Never prints the M-HUB key or the content of .env.

    .venv/bin/python -m scripts.setup_check            # this machine + .env
    .venv/bin/python -m scripts.setup_check --online   # also try the M-HUB key (read-only calls)
    .venv/bin/python -m scripts.setup_check --set-key  # type the M-HUB key (hidden) into .env

Claude Code runs the first two and reads only these status lines; the person runs --set-key in their own terminal.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
ENV = ROOT / ".env"
EXAMPLE = ROOT / ".env.example"
KEY_SHAPE = re.compile(r"hub_[A-Za-z0-9_-]{12,}")
TRACING = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2")
MARK = {"ok": "✅", "warn": "⚠️ ", "fail": "❌"}


class Report:
    """Status lines in the order they were found; any "fail" makes the run not ready."""

    def __init__(self) -> None:
        self.fails = 0

    def add(self, level: str, label: str, detail: str) -> None:
        self.fails += level == "fail"
        print(f"{MARK[level]} {label}: {detail}", flush=True)


def _hide(text: str) -> str:
    """Error text from a library could echo a header: drop anything shaped like a key."""
    return KEY_SHAPE.sub("hub_***", text)[:300]


def _leaf(exc: BaseException) -> BaseException:
    """The first real error inside an ExceptionGroup (the MCP client wraps HTTP 401/403 in a TaskGroup)."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _setting(values: dict, name: str) -> str:
    """The value the app will use: a shell variable wins over .env (load_dotenv does not override)."""
    return (os.environ.get(name) or values.get(name) or "").strip()


def check_claude(rep: Report, values: dict) -> None:
    binary = shutil.which(_setting(values, "NIPPO_CLAUDE_BIN") or "claude")
    if not binary:
        rep.add("fail", "Claude Code", "không tìm thấy lệnh claude (cài Claude Code hoặc đặt NIPPO_CLAUDE_BIN trong .env)")
        return
    try:
        version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30, check=False).stdout.strip()
        raw = subprocess.run([binary, "auth", "status", "--json"], capture_output=True, text=True, timeout=30, check=False).stdout
        auth = json.loads(raw or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        rep.add("fail", "Claude Code", f"không đọc được trạng thái đăng nhập ({type(exc).__name__})")
        return
    if not auth.get("loggedIn"):
        rep.add("fail", "Claude Code", f"{version}, chưa đăng nhập: chạy `claude auth login` và chọn gói Claude")
        return
    method, plan = auth.get("authMethod", "?"), auth.get("subscriptionType") or "?"
    if method == "claude.ai":
        rep.add("ok", "Claude Code", f"{version}, đăng nhập bằng gói Claude ({plan}): dùng hạn mức của gói, "
                "không tính phí API (trừ khi bạn đã bật phần dùng thêm có trả phí)")
    else:
        rep.add("warn", "Claude Code", f"{version}, đăng nhập kiểu `{method}`: mỗi lượt model có thể bị tính phí API. "
                "Muốn dùng hạn mức gói: `claude auth logout` rồi `claude auth login` bằng tài khoản Claude")


def check_env(rep: Report, values: dict) -> str:
    """Return the key the app will use ("" when unusable)."""
    if not ENV.is_file():
        rep.add("fail", ".env", "chưa có: tạo bằng `[ -e .env ] || (umask 077 && cp .env.example .env)`")
        return ""
    mode = stat.S_IMODE(ENV.stat().st_mode)
    rep.add("warn" if mode & 0o077 else "ok", ".env", f"quyền {mode:o}" + (" (nên chạy `chmod 600 .env`)" if mode & 0o077 else ""))
    if os.environ.get("MHUB_API_KEY"):
        rep.add("warn", "MHUB_API_KEY", "đang có trong biến môi trường của shell: app sẽ dùng giá trị đó thay cho .env")
    key = _setting(values, "MHUB_API_KEY")
    if not key:
        rep.add("fail", "MHUB_API_KEY", "chưa điền (xem SETUP.md mục 4)")
        key = ""
    elif not KEY_SHAPE.fullmatch(key):
        rep.add("fail", "MHUB_API_KEY", "có giá trị nhưng không giống khóa M-HUB (phải bắt đầu bằng hub_, "
                "không có dấu cách hay dấu nháy). Điền lại bằng `--set-key`")
        key = ""
    else:
        rep.add("ok", "MHUB_API_KEY", f"đã điền ({len(key)} ký tự, không in ra)")
    provider = _setting(values, "NIPPO_PROVIDER") or "anthropic"
    rep.add("ok" if provider == "claude-cli" else "warn", "NIPPO_PROVIDER",
            provider + ("" if provider == "claude-cli" else ": nên đặt `claude-cli` để dùng Claude Code đã đăng nhập"))
    send = _setting(values, "NIPPO_SEND") == "1"
    rep.add("ok", "Gửi thật", "bật (chỉ gửi khi bạn bấm 📤 trên bản đã duyệt)" if send else "tắt, chỉ đọc (NIPPO_SEND=0)")
    on = [n for n in TRACING if _setting(values, n).lower() in {"1", "true", "yes"}]
    rep.add("warn" if on else "ok", "LangSmith", f"đang bật: {', '.join(on)}" if on else "tắt")
    return key


async def _online(key: str) -> tuple[int, int, list[str]]:
    from nippo.sources import call, mhub_tools

    chat, bl = await mhub_tools(key)
    await call(bl["get_myself"], {})
    projects = await call(bl["get_project_list"], {"archived": False})
    names = [f'{p.get("projectKey")} · {p.get("name", "")}' for p in projects or [] if isinstance(p, dict)]
    return len(chat), len(bl), names


def check_online(rep: Report, key: str) -> None:
    if not key:
        rep.add("fail", "M-HUB", "bỏ qua vì chưa có khóa hợp lệ")
        return
    try:
        n_chat, n_bl, projects = asyncio.run(asyncio.wait_for(_online(key), 90))
    except ImportError as exc:
        rep.add("fail", "M-HUB", f"chưa cài đủ thư viện ({exc.name}): chạy `uv sync --locked --python 3.12` tại thư mục gốc")
        return
    except Exception as exc:  # noqa: BLE001 - any failure here means "the key does not work yet"
        exc = _leaf(exc)
        rep.add("fail", "M-HUB", f"không kết nối được ({type(exc).__name__}: {_hide(str(exc))}). Kiểm tra khóa, "
                "phạm vi Google Chat + Backlog và tài khoản Backlog đã liên kết")
        return
    rep.add("ok" if n_chat else "fail", "M-HUB Google Chat", f"{n_chat} công cụ" if n_chat else "khóa không có quyền Chat")
    rep.add("ok", "M-HUB Backlog", f"{n_bl} công cụ, đăng nhập Backlog được, thấy {len(projects)} dự án")
    for line in projects[:40]:
        print(f"     {line}")


def set_key() -> None:
    """Hidden prompt → MHUB_API_KEY line of .env (created from .env.example, mode 600)."""
    key = getpass.getpass("Dán khóa M-HUB (hub_…) rồi Enter. Khóa không hiện trên màn hình: ").strip()
    if not KEY_SHAPE.fullmatch(key):
        sys.exit("Không giống khóa M-HUB (phải bắt đầu bằng hub_). Chưa ghi gì.")
    old = os.umask(0o077)
    try:
        if not ENV.exists():
            shutil.copyfile(EXAMPLE, ENV)
        lines = ENV.read_text(encoding="utf-8").splitlines()
        hit = [i for i, line in enumerate(lines) if re.match(r"\s*MHUB_API_KEY\s*=", line)]
        if hit:
            lines[hit[0]] = f"MHUB_API_KEY={key}"
            lines = [line for i, line in enumerate(lines) if i not in hit[1:]]
        else:
            lines.append(f"MHUB_API_KEY={key}")
        ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
    finally:
        os.umask(old)
    ENV.chmod(0o600)
    print("Đã ghi khóa vào .env (quyền 600). Quay lại Claude Code và gõ: xong")


def main() -> None:
    p = argparse.ArgumentParser(prog="setup_check", description=__doc__.splitlines()[0])
    p.add_argument("--online", action="store_true", help="thử khóa M-HUB bằng vài lệnh chỉ đọc")
    p.add_argument("--set-key", action="store_true", help="nhập khóa M-HUB (ẩn) vào .env")
    a = p.parse_args()
    if a.set_key:
        set_key()
        return
    values = dotenv_values(ENV) if ENV.is_file() else {}
    rep = Report()
    rep.add("ok", "Python", f"{sys.version.split()[0]} ({sys.prefix})")
    check_claude(rep, values)
    key = check_env(rep, values)
    if a.online:
        check_online(rep, key)
    print("\nKẾT QUẢ: " + ("SẴN SÀNG" if not rep.fails else f"CHƯA SẴN SÀNG ({rep.fails} lỗi)"))
    sys.exit(1 if rep.fails else 0)


if __name__ == "__main__":
    main()
