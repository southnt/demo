"""`nippo web`: a local page per day: the graph, what the checkpoint holds, and the approval buttons.

Privacy: the server binds 127.0.0.1 only and the page loads nothing from outside (CSP default-src 'none';
mermaid.js is vendored in nippo/static). The random token in the printed URL becomes a SameSite=Strict
cookie, so other local users and other websites open in the same browser can neither read the page nor
press its buttons; the Host check stops DNS-rebinding pages. All chat, Backlog and model text is escaped.
Buttons send the same Command(resume=...) as the CLI, bound to the interrupt id the page showed.
The start button runs fetch → plan → graph in one background thread; the page reloads itself until it pauses.

Limit: browsers do not separate cookies by port, so the cookie also goes to any other server on 127.0.0.1
that this browser opens. On a machine shared with other users, open only your own local servers in it.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import re
import time
from collections import Counter
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from nippo.agent import provider_label
from nippo.graph import (
    EDGE_LABELS,
    NODE_HELP,
    awaiting_draft,
    awaiting_write,
    thread_config,
)
from nippo.links import link_map
from nippo.mdview import inline, render
from nippo.report import ACTIONS, NEXT_HEADING, suggest
from nippo.trace import LEGEND, agent_trace, checkpoints
from nippo.webrun import Err, Site, Warn, act, has_work
from nippo.websend import pickers, review_parts, send_cards

__all__ = ["Site", "make_server", "page", "serve"]

logger = logging.getLogger("nippo.web")
HOST = "127.0.0.1"
STATIC = Path(__file__).resolve().parent / "static"
FILES = {"app.js": "text/javascript", "theme.js": "text/javascript", "mermaid.min.js": "text/javascript", "app.css": "text/css",
         "review.css": "text/css", "review-sketch.css": "text/css",
         "cols.css": "text/css", "cols.js": "text/javascript",
         **{f"jbmono-{s}.woff2": "font/woff2" for s in ("latin", "latin-ext", "vi")},  # vendored fonts, see VENDOR.md
         **{f"bvp-{s}-{w}.woff2": "font/woff2" for s in ("latin", "latin-ext", "vi") for w in (400, 500, 600, 700)}}
MAX_FORM = 200_000
STALE = '<p class="sub">Báo cáo, bảng kiểm chứng và trace của lần chạy trước được ẩn trong lúc chạy lại.</p>'
SLOW = 120  # seconds without a new step before the page says the run may be stuck
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self' data:; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
esc = html.escape
LANGS = {"vi": "Tiếng Việt", "ja": "日本語"}


# ---------- reading the checkpoint ----------

def days(app: Any) -> list[str]:
    with app.checkpointer.lock:  # a start-button run may be writing on the same connection
        rows = app.checkpointer.conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
    return sorted((t.removeprefix("nippo-") for (t,) in rows if t.startswith("nippo-")), reverse=True)


def progress(hist: list[Any]) -> tuple[Counter, tuple[str, ...]]:
    """How often each node ran, and what runs next. A node in an older checkpoint's `next` has run."""
    if not hist:
        return Counter(), ()
    return Counter(n for s in hist[1:] for n in s.next), hist[0].next


def graph_text(app: Any, ran: Counter, nxt: tuple[str, ...], labels: dict | None = None) -> str:
    """The compiled graph's own mermaid, with run counts and the nodes that ran / run next highlighted."""
    # a strip across the top of the page; app.js turns it back to TD on narrow screens
    text = app.get_graph().draw_mermaid().replace("graph TD;", "graph LR;", 1)
    # start / end: small circles with a short label (node ids stay __start__ / __end__ for the tooltips)
    text = re.sub(r"^\t__(start|end)__\(\[<p>__\1__</p>\]\)", r"\t__\1__((\1))", text, flags=re.M)
    text = re.sub(r"^\t(\w+)\(\1\)$", lambda m: f'\t{m[1]}("{m[1]} ×{ran[m[1]]}")' if ran[m[1]] > 1 else m[0],
                  text, flags=re.M)
    for (a, b), label in (EDGE_LABELS if labels is None else labels).items():  # dotted conditional edge, labelled
        text = text.replace(f"\t{a} -.-> {b};", f"\t{a} -. {label} .-> {b};")
    extra = ["classDef ran fill:#dcfce7,stroke:#15803d", "classDef here fill:#fde68a,stroke:#b45309,stroke-width:3px"]
    if done := [n for n in ran if n not in nxt]:
        extra.append(f"class {','.join(done)} ran")
    if nxt:
        extra.append(f"class {','.join(nxt)} here")
    return text + "\n\t" + "\n\t".join(extra) + "\n"


# ---------- page ----------

def _list(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{esc(i)}</li>" for i in items) + "</ul>" if items else ""


def _hidden(**kv: str) -> str:
    return "".join(f'<input type="hidden" name="{k}" value="{esc(v)}">' for k, v in kv.items())


def _pending(site: Site, day: date, st: Any, links: dict[str, str]) -> str:
    form = _hidden(token=site.token, date=day.isoformat())
    if awaiting_write(st):
        return (f'<section class="ask"><h2>Đã duyệt nhưng chưa ghi được file</h2><form method="post" action="/decide">'
                f'{form}{_hidden(action="write")}<button>Ghi lại file (không gọi model)</button></form></section>')
    if awaiting_draft(st):
        return (f'<section class="ask"><h2>Soạn bản nháp bị lỗi</h2><form method="post" action="/decide">'
                f'{form}{_hidden(action="draft")}<button>Soạn lại bản nháp (gọi model)</button></form></section>')
    if not st.interrupts:
        return ""
    p = st.interrupts[0]
    a, form = {k: "" for k in ("task_id", "to", "subject", "body")} | p.value, form + _hidden(interrupt_id=p.id)
    redo = ("" if not a.get("can_redo") else
            f'<details><summary>Yêu cầu agent soạn lại (gọi model)</summary><form method="post" action="/decide">'
            f'{form}{_hidden(action="redo")}<input name="message" placeholder="Cần sửa gì" required>'
            f"<button>Soạn lại</button></form></details>")
    chan, change = review_parts(a, form)
    return f"""<section class="ask"><h2>⏸ Agent xin duyệt bản nháp</h2>
<p class="sub">Duyệt chỉ lưu file vào outbox/. Gửi là một nút riêng hiện ra sau khi duyệt.</p>
<dl><dt>Việc</dt><dd>{inline(a["task_id"], links)}</dd><dt>Người nhận</dt><dd>{esc(a["to"])}</dd>{chan}
{f'<dt>Muốn nói (bạn viết)</dt><dd>{esc(a["purpose"])}</dd>' if a.get("purpose") else f'<dt>Lý do nhắc (model viết)</dt><dd>{esc(a.get("blocker", ""))}</dd>'}
<dt>Căn cứ đã kiểm chứng</dt><dd>{_basis(a.get("basis", []), links)}<small>Hãy đọc xem có đúng là đang chờ không.</small></dd>
<dt>Tiêu đề</dt><dd>{esc(a["subject"])}</dd></dl>
<pre class="body">{esc(a["body"])}</pre>
<form method="post" action="/decide" class="row">{form}
<button name="action" value="approve" class="go">Duyệt và lưu vào outbox</button>
<button name="action" value="cancel" class="danger" data-confirm="Hủy bản nháp và kết thúc lượt chạy này? Muốn có bản nháp mới phải chạy lại (gọi model).">Hủy bản nháp</button></form>
<p class="route">Sau khi bấm: Duyệt / Sửa → <code>write</code> · Soạn lại / Đổi kênh → <code>draft</code> · Hủy → kết thúc</p>
<details><summary>Sửa nội dung rồi lưu</summary><form method="post" action="/decide">{form}{_hidden(action="edit")}
<textarea name="body" rows="8" required>{esc(a["body"])}</textarea><button>Lưu bản đã sửa</button></form></details>
{redo}{change}</section>"""


def _start(site: Site, day: date, st: Any, ran: bool) -> str:
    """The start button: fetch → plan if missing → report → draft, then the page shows the draft to approve.

    First run: the primary (green) button. Rerun: a plain one, below the draft card; while a draft waits it hides in a
    closed <details> and needs a ticked box, checked again by the server (the JS dialog alone can be skipped)."""
    if site.starter is None or site.busy():
        return ""
    form = _hidden(token=site.token, date=day.isoformat(), action="start")
    what = ("Lấy chat/Backlog mới từ M-HUB (nếu có MHUB_API_KEY), tạo kế hoạch nếu chưa có, rồi chạy agent tới bước duyệt. "
            f"Dữ liệu cần thiết được gửi tới API {esc(provider_label())}.")
    if not ran:
        return (f'<form method="post" action="/decide" class="start">{form}'
                f'<button class="go">▶ Chạy báo cáo ngày {day}</button><small>{what}</small></form>')
    if not has_work(st):
        return (f'<form method="post" action="/decide" class="start">{form}'
                f'<button>↻ Chạy lại ngày {day}</button><small>{what} Báo cáo hiện tại sẽ được ghi lại.</small></form>')
    return (f'<details class="start"><summary>↻ Chạy lại ngày {day} (bỏ bản nháp đang chờ)</summary>'
            f'<form method="post" action="/decide">{form}<label><input type="checkbox" name="replace" value="1" required> '
            f"Bỏ bản nháp đang chờ và chạy lại từ đầu</label><br><button>↻ Chạy lại</button><small>{what}</small></form></details>")


def _ago(sec: float) -> str:
    """42 giây / 3 phút 05 giây: the same text app.js writes while it polls."""
    m, s = divmod(max(0, int(sec)), 60)
    return f"{m} phút {s:02d} giây" if m else f"{s} giây"


def _job(site: Site, day: date) -> str:
    """Progress of the background job: app.js polls /status, updates this line only, reloads once at the end."""
    if not site.busy():
        return ""
    job, now = site.job, time.time()
    el = (f'<span class="el">đã chạy {_ago(now - job.get("t0", now))}</span>'
          f'<small class="slow"{"" if now - job.get("since", now) > SLOW else " hidden"}>Bước này chưa đổi sau {SLOW // 60} phút: '
          "mạng, M-HUB hoặc model có thể đang chậm. Xem terminal; muốn dừng hẳn thì Ctrl+C rồi chạy lại server.</small>")
    attrs = f'id="job" data-day="{esc(job["day"])}"'  # live region on the step only: the clock ticks silently
    if site.busy(day):
        return f'<p class="flash" {attrs}>⏳ <span class="step" role="status">{esc(job["step"])}</span> · {el}</p>'
    other = job["day"]
    return (f'<p class="flash warn" {attrs}>⏳ Đang chạy ngày <a href="/?date={esc(other)}">{esc(other)}</a>: '
            f'<span class="step" role="status">{esc(job["step"])}</span> · {el}<br>Chạy xong thì nút ở ngày này mới bấm được.</p>')


def _flash(msg: str) -> str:
    """Result of the last press: red alert for a failure, amber for a refusal, green otherwise."""
    if isinstance(msg, Err):
        return f'<p class="flash err" role="alert">⚠ {esc(msg)}</p>'
    kind = " warn" if isinstance(msg, Warn) else ""
    return f'<p class="flash{kind}" role="status">{esc(msg)}</p>'


def _basis(items: list[str], links: dict[str, str]) -> str:
    """`chat:ID "quote"` lines from the interrupt; the id links to its message when it is a verified one."""
    def one(item: str) -> str:
        src, _, quote_ = item.partition(" ")
        return inline(f"[{src}] {quote_}".rstrip(), links)
    return "<ul>" + "".join(f"<li>{one(i)}</li>" for i in items) + "</ul>" if items else ""


def _action(r: dict) -> str:
    if "overdue" not in r:  # rows saved before finalize
        return ""
    a = suggest(r)
    return "" if a["kind"] == "close" else f'{ACTIONS[a["kind"]][0]}{": " + a["who"] if a["who"] else ""}'


def _rows(rows: list[dict], links: dict[str, str]) -> str:
    if not rows:
        return ""
    body = "".join(
        f'<tr><td>{inline(r["task"]["id"], links)}</td><td>{esc(r["task"].get("title", ""))}</td><td>{esc(r["status"])}</td>'
        f'<td>{len(r.get("evidence", []))}</td><td>{esc(r.get("blocker", ""))}</td><td>{esc(_action(r))}</td></tr>'
        for r in rows)
    return ('<h2>Kết quả đã kiểm chứng (Python verify)</h2><div class="scroll"><table><tr><th>Việc</th><th>Tiêu đề</th><th>Trạng thái</th>'
            f"<th>Căn cứ</th><th>Đang chờ</th><th>Ngày mai</th></tr>{body}</table></div>")


def _help(ran: Counter, nxt: tuple[str, ...]) -> str:
    """What each node does; app.js shows the same text as a tooltip when the mouse is on a node."""
    def status(n: str) -> str:
        if n.startswith("__"):
            return ""
        if n in nxt:
            return '<span class="st here">đang dừng / chạy tiếp ở đây</span>'
        k = ran[n]
        return f'<span class="st ran">đã chạy{f" ×{k}" if k > 1 else ""}</span>' if k else '<span class="st">chưa chạy</span>'
    items = "".join(f'<dt data-node="{esc(n)}"><code>{esc(n)}</code>{status(n)}</dt><dd>{esc(t)}</dd>'
                    for n, t in NODE_HELP.items())
    return f'<details class="help"><summary>Mỗi node làm gì</summary><p class="sub">Rê chuột (hoặc Tab) lên một node để xem ngay trên đồ thị.</p><dl id="node-help">{items}</dl></details>'


def report_files(root: Path, paths: dict[str, str]) -> dict[str, Path]:
    """The day's report files named in the checkpoint, only if they are inside root/reports."""
    base, out = (root / "reports").resolve(), {}
    for lang in LANGS:
        p = Path(paths.get(lang, "")).resolve()
        if paths.get(lang) and p.is_relative_to(base) and p.is_file():
            out[lang] = p
    return out


def _section(heading: str) -> str:
    """Frame for a report section: what to do next, or one task's work today."""
    return "next" if heading in NEXT_HEADING.values() else "done"


def _reports(root: Path, day: date, paths: dict[str, str], links: dict[str, str]) -> str:
    files = report_files(root, paths)
    if not files:
        return ""
    tabs = "".join(f'<button type="button" role="tab" id="tab-{k}" aria-controls="pane-{k}" data-tab="{k}" '
                   f'aria-selected="false">{LANGS[k]}</button>' for k in files)
    panes = "".join(
        f'<div class="pane" id="pane-{k}" role="tabpanel" aria-labelledby="tab-{k}" data-lang="{k}"><p class="lang">{LANGS[k]} · reports/{esc(p.name)} · '
        f'<a href="/report.md?date={day}&amp;lang={k}" download>Tải .md</a></p>'
        f'<div class="md">{render(md, _section, links)}</div><pre class="raw" hidden>{esc(md)}</pre></div>'
        for k, p in files.items() for md in [p.read_text(encoding="utf-8")])
    return (f'<section class="report" id="report"><div class="bar"><h2>Báo cáo ngày</h2>'
            f'<div class="tabs" role="tablist" aria-label="Ngôn ngữ báo cáo" data-js hidden>{tabs}</div><div class="tools" data-js hidden>'
            '<button type="button" data-act="copy-md">Copy markdown</button>'
            '<button type="button" data-act="copy-text">Copy văn bản</button>'
            '<button type="button" data-act="raw">Xem markdown gốc</button></div></div>'
            f"{panes}</section>")


def _local(site: Site) -> str:
    send = ("Gửi lên Backlog/Google Chat đang bật: chỉ gửi khi bạn bấm 📤 trên bản đã duyệt." if site.sender
            else "Gửi tin đang tắt (NIPPO_SEND).")
    return (f"Giao diện chạy tại {HOST}. Khi gọi model, ứng dụng gửi dữ liệu cần thiết đến {provider_label()}. "
            f"Duyệt chỉ ghi bản nháp vào outbox/. {send}")


def page(site: Site, day: date, flash: str = "") -> str:
    app, cfg = site.app, thread_config(day.isoformat())
    st = app.get_state(cfg)
    hist = list(app.get_state_history(cfg))
    busy = site.busy(day)
    # rerunning: the previous report, rows and trace would be mistaken for today's (and copied): hide them meanwhile
    stale = busy and site.job.get("kind") == "start"
    ran, nxt = (Counter(), ()) if stale else progress(hist)  # a new run: app.js paints its nodes as they run
    v = st.values
    links = link_map(v.get("rows", []))  # verified ids → Google Chat / Backlog
    today = site.today().isoformat()
    shown = sorted({*days(app), day.isoformat(), today}, reverse=True)  # today is there before its first run
    others = "".join(f'<a href="/?date={esc(d)}"{" class=on aria-current=page" if d == day.isoformat() else ""}>'
                     f'{esc(d)}{" · hôm nay" if d == today else ""}</a>' for d in shown)
    cmd = f"uv run python -m nippo run --followup --date {day}"
    job = _job(site, day)  # app.js swaps only this line; a full-page refresh redrew the graph (the page flickered)
    if busy:
        status = job
    elif not hist:
        how = ("Chạy <code>" + esc(cmd) + "</code>, chọn <b>[l] để sau</b>, rồi tải lại trang." if not site.starter
               else "" if site.busy() else "Bấm nút bên dưới.")
        status = f"{job}<p>Chưa có lần chạy nào cho ngày {day}. {how}</p>"
    else:
        state = "đang chờ duyệt" if st.interrupts else ("đang dở ở " + ", ".join(nxt) if nxt else "đã xong")
        status = (job + f'<p>Trạng thái: <b>{esc(state)}</b> · agent báo cáo chạy {v.get("attempts", 0)} lần</p>'
                  + (f'<p class="flash">{esc(v["saved"])}</p>' if v.get("saved") and not nxt and not flash else "")
                  + (f'<p class="warn">⚠ {esc(v["skipped"])}</p>' if v.get("skipped") else ""))
    notes = "" if stale else f'<h2>Ghi chú của Python verify</h2>{_list(v.get("notes", []))}' if v.get("notes") else ""
    changes = "" if stale else f'<h2>Thay đổi so với lần chạy trước</h2>{_list(v["changes"])}' if v.get("changes") else ""
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><title>日報 Agent · {day}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">{'<noscript><meta http-equiv="refresh" content="5"></noscript>' if busy else ""}<link rel="icon" href="data:,"><link rel="stylesheet" href="/static/app.css"></head><body>
<header><h1>日報 Agent</h1><nav>{others}</nav>{'<nav><a href="/review" class="go">💬 Project review · nói với agent →</a></nav>' if site.review else ""}</header>
<p class="local">{esc(_local(site))}</p>
{_flash(flash) if flash else ""}
<main><section class="graph"><h2>Đồ thị LangGraph ({esc(str(day))})</h2><pre class="mermaid">{esc(graph_text(app, ran, nxt))}</pre>
<div class="meta"><p class="legend"><span class="k ran"></span> đã chạy <span class="k here"></span> đang dừng / chạy tiếp <span class="k todo"></span> chưa chạy · nét đứt: có điều kiện</p>
{_help(ran, nxt)}{checkpoints(hist, cfg["configurable"]["thread_id"]) if hist else ""}{LEGEND}</div></section>
<div class="left">{status}{"" if busy else _pending(site, day, st, links) + send_cards(site, day) + pickers(site, day, st, site.busy())}{"" if busy else _start(site, day, st, bool(hist))}{"" if stale else agent_trace(hist)}{notes}{changes}</div>
<div class="right">{STALE if stale else _reports(site.root, day, v.get("paths", {}), links)}</div>
<section class="full">{"" if stale else _rows(v.get("rows", []), links)}</section>
</main><script src="/static/mermaid.min.js"></script><script src="/static/app.js"></script></body></html>"""


# ---------- HTTP ----------

def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def _cookie(header: str, name: str) -> str:
    """Read one cookie by hand: SimpleCookie stops at the first cookie it cannot parse (Jupyter, other dev servers)."""
    for part in header.split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return ""


def _day(value: str | None, default: date) -> date:
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


def make_server(site: Site, port: int = 8765) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "nippo", ""
        timeout = 10  # one server thread (decisions run one at a time): an idle socket must not block it

        def log_message(self, fmt: str, *args: Any) -> None:  # request lines carry the token
            logger.debug(fmt, *args)

        def _send(self, code: int, body: bytes | str = b"", ctype: str = "text/plain; charset=utf-8",
                  headers: dict[str, str] | None = None) -> None:
            data = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            for k, v in {"Content-Type": ctype, "Content-Length": str(len(data)), "Content-Security-Policy": CSP,
                         "X-Content-Type-Options": "nosniff",
                         "Referrer-Policy": "same-origin",  # no-referrer makes Chrome send Origin: null on POST
                         "Cache-Control": "no-store", **(headers or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _origin_ok(self) -> bool:
            hosts = {f"{HOST}:{site.port}", f"localhost:{site.port}"}
            origin = self.headers.get("Origin")
            return self.headers.get("Host") in hosts and (origin is None or origin.removeprefix("http://") in hosts)

        def _authed(self) -> bool:
            v = _cookie(self.headers.get("Cookie", ""), f"nippo_{site.port}")
            return bool(v) and _same(v, site.token)

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if not self._origin_ok():
                return self._send(403, "Forbidden")
            if url.path in ("/", "/review") and "token" in q:
                if not _same(q["token"], site.token):
                    return self._send(403, "Sai token.")
                cookie = f"nippo_{site.port}={site.token}; HttpOnly; SameSite=Strict; Path=/"
                return self._send(303, headers={"Location": url.path, "Set-Cookie": cookie})
            if not self._authed():
                return self._send(403, "Mở đúng URL có token mà lệnh `nippo web` đã in ra.")
            if url.path == "/" and site.review and site.review.workshop:
                return self._send(303, headers={"Location": "/review"})
            name = url.path.removeprefix("/static/")
            if url.path.startswith("/static/") and name in FILES and (STATIC / name).is_file():
                ctype = FILES[name] if FILES[name].startswith("font/") else f"{FILES[name]}; charset=utf-8"
                return self._send(200, (STATIC / name).read_bytes(), ctype,
                                  {"Cache-Control": "private, max-age=3600"})
            if url.path == "/report.md":
                return self._report(q)
            if url.path == "/status":  # polled by app.js while a run is going
                job, now = (site.job if site.busy(_day(q.get("date"), site.today())) else {}), time.time()
                body = json.dumps({"running": bool(job), "step": job.get("step", ""),
                                   "elapsed": int(now - job.get("t0", now)), "idle": int(now - job.get("since", now)),
                                   **({"here": job.get("here", ""), "ran": list(dict.fromkeys(job.get("ran", [])))} if job else {})},
                                  ensure_ascii=False)
                return self._send(200, body, "application/json; charset=utf-8")
            if url.path.startswith("/review") and site.review is not None:
                code, body, ctype = site.review.get(url.path, q, site.token)
                return self._send(code, body, ctype)
            if url.path != "/":
                return self._send(404, "Not found")
            day = _day(q.get("date"), site.today())
            try:
                body = page(site, day, site.flash.pop(day.isoformat(), ""))
            except Exception as exc:  # noqa: BLE001 - e.g. SQLite locked while a CLI run writes
                logger.exception("page failed")
                return self._send(500, f"Không đọc được checkpoint ({type(exc).__name__}: {exc}). Tải lại trang sau.")
            self._send(200, body, "text/html; charset=utf-8")

        def _report(self, q: dict[str, str]) -> None:
            day, lang = _day(q.get("date"), site.today()), q.get("lang", "")
            paths = site.app.get_state(thread_config(day.isoformat())).values.get("paths", {})
            p = report_files(site.root, paths).get(lang)
            if p is None:
                return self._send(404, "Không có báo cáo này.")
            self._send(200, p.read_bytes(), "text/markdown; charset=utf-8",
                       {"Content-Disposition": f'attachment; filename="{day}.{lang}.md"'})

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            if path not in ("/decide", "/review/act") or not (self._origin_ok() and self._authed()):
                return self._send(403, "Forbidden")
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._send(400, "Bad request")
            if not 0 <= n <= MAX_FORM:
                return self._send(413, "Too large")
            try:
                raw = self.rfile.read(n).decode("utf-8", errors="replace")
            except TimeoutError:  # body shorter than Content-Length
                return self._send(408, "Request timeout")
            lists = parse_qs(raw, keep_blank_values=True)
            form = {k: v[0] for k, v in lists.items()}
            if not _same(form.get("token", ""), site.token):
                return self._send(403, "Forbidden")
            if path == "/review/act":
                if site.review is None:
                    return self._send(404, "Not found")
                return self._send(303, headers={"Location": site.review.post(lists)})
            day = _day(form.get("date"), site.today())
            try:
                if msg := act(site, day, form):
                    site.flash[day.isoformat()] = msg
            except Exception as exc:  # noqa: BLE001 - keep the server up; the page shows how to retry
                logger.exception("decide failed")
                site.flash[day.isoformat()] = Err(f"Lỗi không lường trước ({type(exc).__name__}: {exc}). Xem terminal.")
            self._send(303, headers={"Location": f"/?date={quote(day.isoformat())}"})

    server = HTTPServer((HOST, port), Handler)
    site.port = server.server_address[1]
    return server


def serve(site: Site, port: int) -> None:
    try:
        server = make_server(site, port)
    except OSError as exc:
        raise SystemExit(f"Không mở được cổng {port} ({exc}). Thử --port khác.") from exc
    print(f"▶ Mở trình duyệt: http://{HOST}:{site.port}/?token={site.token}", flush=True)
    if site.review:
        print(f"  Project review (nói với agent): http://{HOST}:{site.port}/review?token={site.token}", flush=True)
    print("  Chỉ máy này truy cập được; trang không tải gì từ Internet. Ctrl+C để dừng.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐã dừng.")
    finally:
        server.server_close()
