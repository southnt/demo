"""What LangGraph did, shown on the /review page: the current branch of the checkpoint history, the path the last
press took (resume → nodes → next pause), and the run header that says where the run waits and that it survives a restart.

Everything here reads `get_state_history`; nothing writes. Time travel (a fork from a past pause) lives in web.py.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from collections.abc import Callable
from typing import Any

from nippo.sources import to_ict

esc = html.escape
PAUSES = {"review": "xem kết quả, hỏi, đổi phạm vi hoặc 📤 nhắc một ticket", "confirm": "xác nhận thay đổi",
          "drafts": "duyệt bản nháp (lượt cũ)"}


def _cid(snap: Any) -> str:
    return snap.config["configurable"]["checkpoint_id"]


def branch(hist: list[Any]) -> list[Any]:
    """The current branch, newest first. After a time-travel fork get_state_history also lists the abandoned branch;
    only the parent chain of the newest checkpoint is this run's story."""
    if not hist:
        return []
    by_id = {_cid(s): s for s in hist}
    out, cur = [], hist[0]
    while cur is not None:
        out.append(cur)
        parent = cur.parent_config
        cur = by_id.get(parent["configurable"]["checkpoint_id"]) if parent else None
    return out


def _parent(snap: Any) -> str:
    return snap.parent_config["configurable"]["checkpoint_id"] if snap.parent_config else ""


def fork_point(chain: list[Any], hist: list[Any]) -> tuple[Any, Any]:
    """(the checkpoint a ⏪ replay started from, the head of the branch it left) when the newest checkpoint is that
    replay; (None, None) otherwise. A replay is the newest checkpoint's parent having another child that is not on the
    current branch: a "Lưu sửa" also pauses twice at the same node, but its parent has only the one child."""
    if len(chain) < 2:
        return None, None
    ids, start = {_cid(s) for s in chain}, _cid(chain[1])
    by_id = {_cid(s): s for s in hist}
    for s in hist:  # newest first: the first one off the branch that descends from `start` is the old head
        if _cid(s) in ids:
            continue
        cur = s
        while cur is not None and _cid(cur) not in ids:
            cur = by_id.get(_parent(cur))
        if cur is not None and _cid(cur) == start:
            return chain[1], s
    return None, None


def progress(chain: list[Any]) -> tuple[Counter, tuple[str, ...]]:
    """How often each node ran on this branch, and what runs next (same rule as nippo.web.progress)."""
    if not chain:
        return Counter(), ()
    return Counter(n for child, s in zip(chain, chain[1:], strict=False)
                   if not restored(child, s) for n in s.next), chain[0].next


def restored(child: Any, parent: Any) -> bool:
    """A replay writes another pause with no transition. There are no self-loops in this graph."""
    return bool(child.interrupts and parent.interrupts and child.next == parent.next)


def last_path(chain: list[Any]) -> list[tuple[str, str]]:
    """Nodes the last press ran, oldest first: [(node, "resumed" | "ran" | "here")]. Stops at the previous pause."""
    if not chain:
        return []
    path: list[tuple[str, str]] = [(n, "here") for n in chain[0].next]
    if len(chain) > 1 and restored(chain[0], chain[1]):
        return path
    for s in chain[1:]:
        if s.metadata.get("source") == "input":
            break
        nodes = [n for n in s.next if not n.startswith("__")]
        if s.interrupts:
            path[:0] = [(n, "resumed") for n in nodes]
            break
        path[:0] = [(n, "ran") for n in nodes]
    return path


def skipped(path: list[tuple[str, str]]) -> list[str]:
    """What the conditional edges let this press skip: the point of re-running only the affected part."""
    nodes = {n for n, _ in path}
    if "scan" not in nodes:
        return []
    out = [] if "fetch" in nodes else ["không đọc lại Backlog (dùng snapshot)"]
    if "brief" not in nodes:
        out.append("bỏ qua brief: dữ kiện không đổi, không gọi model")
    return out


def rewind_form(targets: list[Any], chain: list[Any], hidden: str) -> str:
    """⏪ One button per earlier `review` pause. Each says when it was and what the human did right after it."""
    if not targets:
        return ""
    conv_now = chain[0].values.get("conversation") or []
    items = []
    for t in targets:
        when = to_ict(t.created_at).strftime("%H:%M:%S") if t.created_at else ""
        n = len(t.values.get("conversation") or [])
        after = next((c["text"] for c in conv_now[n:] if c.get("who") == "human"), "")
        stats = t.values.get("stats") or {}
        what = f'{stats.get("tickets", "?")} ticket có vấn đề' + (f" · trước khi bạn nói “{after[:60]}”" if after else "")
        items.append(f'<li><button name="checkpoint" value="{esc(t.config["configurable"]["checkpoint_id"])}">⏪ {esc(when)}</button>'
                     f'<span>{esc(what)}</span> <code>{esc(short_id(t.config["configurable"]["checkpoint_id"]))}</code></li>')
    return (f'<details class="tt"><summary>⏪ Quay lại điểm dừng trước ({len(targets)})</summary>'
            f'<form method="post" action="/review/act">{hidden}<ol>{"".join(items)}</ol></form>'
            '<p class="sub">Time travel: LangGraph chạy tiếp từ checkpoint cũ thành một nhánh mới (fork). State, hội thoại, '
            'bộ lọc trở về như lúc đó; không gọi model, không đọc lại Backlog; nhánh cũ vẫn trong lịch sử.</p></details>')


def run_header(chain: list[Any], stage: str, busy: bool, thread_id: str, hist: list[Any] | None = None, pending: int = 0,
               rewind: str = "") -> str:
    """One line above the columns: the pill (where the run waits) and the last path. Empty before the first checkpoint.
    The checkpoint identity and the State diff live in the graph row (run_identity)."""
    if not chain:
        return ""
    cur = chain[0]
    if busy:
        pill = '<span class="pill run" id="pill">⏳ Đang chạy</span>'
    elif stage:
        pill = f'<span class="pill wait" id="pill" data-stage="{esc(stage)}">⏸ Chờ bạn {esc(PAUSES.get(stage, stage))}</span>'
    elif cur.next:
        pill = f'<span class="pill stop" id="pill">⚠ Dừng giữa chừng ở {esc(", ".join(cur.next))}</span>'
    elif pending:
        pill = (f'<span class="pill wait" id="pill" title="Lượt đã ghi bản duyệt; gửi là nút 📤 trên từng bản.">✓ Duyệt xong · '
                f'{pending} bản chờ gửi</span>')
    else:
        pill = '<span class="pill done" id="pill">✓ Đã kết thúc</span>'
    path = last_path(chain) if not busy else []
    steps = []
    for n, kind in path:
        mark = {"resumed": "▶", "ran": "✓", "here": "⏸"}[kind]
        tip = {"resumed": "tiếp tục sau interrupt() bằng Command(resume=…)", "ran": "đã chạy",
               "here": "interrupt(): đang chờ người"}[kind]
        steps.append(f'<li class="{kind}" title="{tip}"><span>{mark}</span> <code>{esc("end" if n == "__end__" else n)}</code></li>')
    route = f'<ol class="path" aria-label="Lần bấm vừa rồi chạy qua">{"".join(steps)}</ol>' if steps else ""
    skip = skipped(path)
    if stage and fork_point(chain, hist or chain)[0] is not None:  # the replay a ⏪ makes
        skip = [f"⏪ nhánh mới từ checkpoint {short_id(chain[1].config['configurable']['checkpoint_id'])}: State như lúc đó"]
    skip_html = f'<p class="skip">{esc(" · ".join(skip))}</p>' if skip else ""
    return f'<section class="runbar">{pill}{route}{skip_html}{rewind}</section>'


def run_identity(chain: list[Any], thread_id: str, forked: int = 0, diff: str = "") -> str:
    """Where the run is saved (checkpoint, thread, fork) and what the last press changed in State: for the graph row."""
    if not chain:
        return ""
    cur = chain[0]
    when = to_ict(cur.created_at).strftime("%H:%M:%S") if cur.created_at else ""
    fork = (f' · <span class="fork" title="Các checkpoint của nhánh cũ vẫn còn trong SQLite">đã rẽ nhánh ({forked} checkpoint '
            'nhánh cũ giữ lại)</span>' if forked else "")
    saved = (f'<p class="cp" title="SqliteSaver lưu một checkpoint sau mỗi node. Tắt server rồi mở lại: lượt này vẫn ở đúng chỗ này.">'
             f'Đã lưu {esc(when)} · checkpoint <code>{esc(short_id(cur.config["configurable"]["checkpoint_id"]))}</code> · '
             f'thread <code>{esc(thread_id)}</code>{fork}</p>')
    return f'<section class="runid">{saved}{diff}</section>'


def short_id(checkpoint_id: str) -> str:
    """The tail of a checkpoint id: the head of LangGraph's ids is a timestamp and repeats between neighbours."""
    return "…" + checkpoint_id.replace("-", "")[-6:]


EDGE = re.compile(r"^\t(\w+) (?:-->|-\.->|-\. .*? \.->) (\w+);$", re.M)


def highlight(text: str, path: list[tuple[str, str]]) -> str:
    """Keep every edge in a loop, but never paint over the paused node supplied by graph_text."""
    nodes = [n for n, _ in path]
    if len(nodes) < 2:
        return text
    pairs = set(zip(nodes, nodes[1:], strict=False))
    idx = [str(i) for i, m in enumerate(EDGE.finditer(text)) if (m[1], m[2]) in pairs]
    here = {n for n, kind in path if kind == "here"}
    on = sorted({n for n in nodes if n not in here and not n.startswith("__")})
    extra = ["classDef path fill:#dbe7ff,stroke:#2456c4,stroke-width:2px,color:#123173"]
    if on:
        extra.append(f"class {','.join(on)} path")
    if idx:
        extra.append(f"linkStyle {','.join(idx)} stroke:#2456c4,stroke-width:3px")
    return text + "\t" + "\n\t".join(extra) + "\n"


# ---------- State diff: what the last press (or a ⏪ fork) changed in the checkpointed State ----------

_HEX = re.compile(r"^[0-9a-f]{16,}$")
_PEOPLE = {"exclude_people", "include_people"}


def _fmt(key: str, val: Any, label: Callable[[int], str]) -> str:
    """A short, readable value: lists and dicts by size, long hashes by their tail, people ids by name."""
    if key in _PEOPLE and isinstance(val, list):
        return "[" + ", ".join(label(p) if isinstance(p, int) else str(p) for p in val) + "]"
    if isinstance(val, list):
        if val and all(isinstance(x, str) for x in val) and len(val) <= 6:
            return "[" + ", ".join(val) + "]"
        return f"{len(val)} mục"
    if isinstance(val, dict):
        return f"{len(val)} trường"
    if isinstance(val, str):
        return "…" + val[-6:] if _HEX.match(val) else (val if len(val) <= 40 else val[:39] + "…")
    return "—" if val is None else str(val)


_GONE = object()  # a key one side does not have (a value of None is still a value)


def _changed(before: dict, after: dict) -> list[str]:
    return [k for k in sorted(set(before) | set(after)) if before.get(k, _GONE) != after.get(k, _GONE)]


def state_diff(before: dict, after: dict, label: Callable[[int], str] = str) -> list[tuple[str, str, str]]:
    """[(field, before, after)] for every State key whose value changed, added or removed. A dict field is opened one
    level (filters.exclude_people, stats.tickets …) so the row says what changed inside it, not only that it changed."""
    def fmt(k: str, val: Any) -> str:
        return "(không có)" if val is _GONE else _fmt(k, val, label)
    out: list[tuple[str, str, str]] = []
    for k in _changed(before, after):
        a, b = before.get(k, _GONE), after.get(k, _GONE)
        if isinstance(a, dict) and isinstance(b, dict):
            subs = _changed(a, b)
            out += [_row(f"{k}.{s}", fmt(s, a.get(s, _GONE)), fmt(s, b.get(s, _GONE))) for s in subs[:8]]
            if len(subs) > 8:
                out.append((k, f"… {len(subs) - 8} trường nữa", ""))
            continue
        out.append(_row(k, fmt(k, a), fmt(k, b)))
    return out


def changed_count(before: dict, after: dict) -> int:
    """How many fields changed, counting each changed sub-field of a dict field (what the diff title says)."""
    n = 0
    for k in _changed(before, after):
        a, b = before.get(k), after.get(k)
        n += len(_changed(a, b)) if isinstance(a, dict) and isinstance(b, dict) else 1
    return n


def _row(key: str, before: str, after: str) -> tuple[str, str, str]:
    """'5 mục → 5 mục' reads as "nothing changed": say that the content changed."""
    return (key, before, after + " (đổi nội dung)") if before == after else (key, before, after)


def press_start(chain: list[Any], hist: list[Any]) -> tuple[Any, str]:
    """The checkpoint to compare the current one with, and what it is. After a ⏪ fork: the head of the old branch.
    Otherwise: the pause (or the input) the last press started from."""
    if len(chain) < 2:
        return None, ""
    _start, old = fork_point(chain, hist)
    if old is not None:
        return old, "nhánh cũ (trước khi ⏪)"
    for s in chain[1:]:
        if s.interrupts or s.metadata.get("source") == "input":
            return s, "trước lần bấm vừa rồi"
    return chain[-1], "đầu lượt"


def diff_panel(chain: list[Any], hist: list[Any], label: Callable[[int], str] = str) -> str:
    """<details> table of the State fields that changed between press_start() and the current checkpoint."""
    base, what = press_start(chain, hist)
    if base is None:
        return ""
    rows = state_diff(base.values, chain[0].values, label)
    if not rows:
        return ""
    # Scope and its impact belong above the bookkeeping fields on a projector.
    priority = {"filters": 0, "stats": 1, "analysis_revision": 2, "execution": 4}
    rows.sort(key=lambda row: priority.get(row[0].split(".")[0], 3))
    body = "".join(f"<tr><td><code>{esc(k)}</code></td><td>{esc(a)}</td><td>{esc(b)}</td></tr>" for k, a, b in rows)
    old, new = base.values.get("stats") or {}, chain[0].values.get("stats") or {}
    changes = "".join(f'<span>{text} <b>{old[k]} → {new[k]}</b></span>'
                      for k, text in (("in_scope", "Trong phạm vi"), ("tickets", "Có vấn đề"), ("findings", "Vi phạm"))
                      if k in old and k in new and old[k] != new[k])
    impact = f'<div class="diff-kpi">{changes}</div>' if changes else ""
    return (f'<details class="sdiff"><summary>🔍 State đổi gì so với {esc(what)} '
            f'({changed_count(base.values, chain[0].values)} trường)</summary>{impact}'
            f'<div class="scroll"><table><tr><th>Trường State</th><th>Trước <code>{esc(short_id(_cid(base)))}</code></th>'
            f'<th>Sau <code>{esc(short_id(_cid(chain[0])))}</code></th></tr>{body}</table></div>'
            '<p class="sub">Đọc từ hai checkpoint trong SqliteSaver (get_state_history), không chạy lại gì. '
            'Node chỉ trả phần State nó đổi; LangGraph gộp vào và lưu sau mỗi node.</p></details>')


def node_help(ran: Counter, nxt: tuple[str, ...]) -> str:
    """What each node does, with how often it ran on this branch (the same text as the graph's hover tooltips)."""
    from nippo.review.graph import NODE_HELP

    def st(n: str) -> str:
        if n.startswith("__"):
            return ""
        if n in nxt:
            return '<span class="st here">đang dừng / chạy tiếp ở đây</span>'
        k = ran[n]
        return f'<span class="st ran">đã chạy{f" ×{k}" if k > 1 else ""}</span>' if k else '<span class="st">chưa chạy</span>'
    items = "".join(f'<dt data-node="{esc(n)}"><code>{esc(n)}</code>{st(n)}</dt><dd>{esc(t)}</dd>' for n, t in NODE_HELP.items())
    return f'<details class="help"><summary>Mỗi node làm gì</summary><p>Màu thể hiện vai trò. Với brief, understand và answer, màu dựa trên lần xử lý gần nhất của nhánh này. Màu xám nghĩa là chưa có dữ liệu để xác định vai trò.</p><dl id="node-help">{items}</dl></details>'


def graph_card(graph: str, ran: Counter, nxt: tuple[str, ...], cps: str, keep: bool = False, panels: str = "", compact: str = "") -> str:
    """The compiled graph (mermaid text from graph_text + highlight), its legend, node help and checkpoints.
    keep: stays open even if the human folded it last time (app.js), e.g. while a job runs."""
    drawing = compact or f'<pre class="mermaid">{esc(graph)}</pre>'
    legend = ('<p class="actors"><span data-actor="agent">LangChain</span><span data-actor="code">Python</span>'
              '<span data-actor="human">Con người</span><span data-actor="write">Ghi state</span>'
              '<span data-actor="unknown">Chưa rõ</span></p>'
              '<p class="keyline">Chọn node để xem chi tiết · Viền đậm là đường đi vừa rồi · Nét đứt là node chưa chạy</p>'
              if compact else '<p class="legend"><span class="k path"></span> lần bấm vừa rồi '
              '<span class="k here"></span> đang dừng ở đây <span class="k ran"></span> đã chạy trước đó '
              '<span class="k todo"></span> chưa chạy · ×N: số lần chạy</p>')
    return f"""<section class="graph" id="graph"><details open id="graph-box"{' data-keep="1"' if keep else ""}><summary><h2>Đồ thị LangGraph</h2><span class="sub">11 node · 2 điểm dừng interrupt() ·
cạnh nét đứt = conditional edge</span></summary>{panels}{drawing}
<div class="meta">{legend}
<button type="button" id="graph-fit" hidden>Thu vừa khung</button>
{node_help(ran, nxt)}{cps}</div></details></section>"""
