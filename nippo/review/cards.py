"""What the /review page shows to act on one ticket: the pre-filled comment + 📤 under its row, and the send cards."""

from __future__ import annotations

import html
import json
from collections.abc import Callable
from typing import Any

from nippo.links import anchor, issue_url
from nippo.review import config
from nippo.review.compose import compose
from nippo.review.ledger import COUNTED
from nippo.review.send import check

esc = html.escape

__all__ = ["flags", "remind_row", "sends"]


def _hidden(**kv: Any) -> str:
    return "".join(f'<input type="hidden" name="{k}" value="{esc(str(v))}">' for k, v in kv.items())


def key_link(key: str, base: str | None) -> str:
    """Same as page._key: a ticket key that opens the ticket on Backlog in a new tab, when a space is configured."""
    url = issue_url(key, base)
    if not url:
        return f'<code class="tk">{esc(key)}</code>'
    return (f'<a class="tk" href="{esc(url)}" target="_blank" rel="noopener noreferrer" title="Mở {esc(key)} trên Backlog '
            f'(tab mới)"><code>{esc(key)}</code><span class="ext" aria-hidden="true">↗</span></a>')


def sent_url(led: dict, key: str, base: str | None) -> str:
    """Link to the sent comment: the receipt's URL, else built from its comment id and the space (receipts saved while
    no space was known have only the id)."""
    rec = json.loads(led.get("receipt") or "{}")
    if str(rec.get("url", "")).startswith("https://"):
        return rec["url"]
    cid = rec.get("id")
    return (issue_url(f"{key}#c{cid}", base) or "") if isinstance(cid, int) else ""


def flags(r: dict) -> str:
    """A ticket's problems as small badges (table cell and the reminder dialog)."""
    from nippo.review import rules

    out = []
    for c in r["flags"]:
        text = f'Trễ {r["detail"]["days_late"]} ngày' if c == "overdue" else rules.RULES[c][0]
        out.append(f'<span class="flag{" overdue" if c == "overdue" else ""}">{esc(text)}</span>')
    return "".join(out)


LANG_LABEL = {"vi": "Tiếng Việt", "ja": "日本語"}


def remind_row(rs: Any, v: dict, scope: config.ProjectCfg, live: config.ProjectCfg, token: str, run: str, pid: str,
               base: str | None, label: Callable[[Any], str]) -> Callable[[dict], tuple[str, str]]:
    """For each finding row: (what the Nhắc cell shows, a <dialog> for it or ""). A ticket that may be reminded gets a
    "✉ Nhắc" button; it opens one dialog with the comment pre-filled from the template in Vietnamese and in Japanese
    (one switch, each language keeps its own edits), and one 📤. A comment this run already sent shows as ✅ instead.
    The browser asks once before sending an irreversible comment."""
    workshop = getattr(rs, "workshop", False)
    state: dict[str, dict] = {}
    for a in v.get("approvals") or []:
        led = rs.ledger.get(a["approval_id"])
        if led.get("state") in COUNTED:
            state[a["key"]] = led
    can = "" if rs.sender is not None else "gửi thật đang tắt (NIPPO_SEND=1 và MHUB_API_KEY trong .env)"

    def one(r: dict) -> tuple[str, str]:
        key = r["key"]
        if led := state.get(key):
            if led["state"] == "sent":
                url = sent_url(led, key, base)
                sent = "Đã mô phỏng" if workshop else "Đã gửi"
                return (f'<span class="nudge ok sent" data-key="{esc(run)}|{esc(key)}">✅ {sent}</span>'
                        + (f' {anchor("mở", url)}' if url else "")), ""
            return '<span class="nudge lock" title="Xem thẻ Cần đối soát phía trên">⚠ Cần đối soát</span>', ""
        if not r["nudge"]["ok"] or not isinstance(r.get("assignee_id"), int):
            return "", ""
        why = can or live.send_lock(key)
        name, dlg, sk = label(r["assignee_id"]), f"rm-{key}", f"{run}|{key}"
        btn = f"📤 Gửi vào {key}"
        ask = f' data-confirm="{esc(f"Gửi comment vào {key} và báo cho {name}? Comment đã gửi không thu hồi được.")}"'
        if workshop:
            btn = f"Mô phỏng gửi vào {key}"
            ask = f' data-confirm="Mô phỏng gửi vào {key}? Chỉ ghi vào sổ workshop trên máy này."'
        first = "vi"  # the reminder opens in Vietnamese; 日本語 is one click away
        radios = "".join(f'<label><input type="radio" name="lang" value="{lg}"{" checked" if lg == first else ""}>'
                         f"{txt}</label>" for lg, txt in LANG_LABEL.items())
        boxes = "".join(
            f'<textarea name="body_{lg}" data-lang="{lg}" data-key="{esc(sk)}" rows="8" maxlength="4000" '
            f'aria-label="Comment vào {esc(key)} ({txt})">{esc(compose(r, "standard", lg))}</textarea>'
            for lg, txt in LANG_LABEL.items())
        title = "Chỉ soạn, chưa thể gửi cho" if why else "Soạn comment nhắc"
        cell = (f'<button type="button" class="rm-open" data-dlg="{esc(dlg)}" aria-haspopup="dialog" '
                f'aria-label="{title} {esc(name)} · {esc(key)}" title="{title} {esc(name)}">{"Soạn thử" if why else "✉ Nhắc"}</button>')
        recipient = "Người nhận mô phỏng" if workshop else "Backlog báo cho"
        form = (f'<form method="post" action="/review/act" class="rm">{_hidden(token=token, run=run, interrupt_id=pid)}'
                f'{_hidden(action="remind", key=key)}'
                f'<header><div><h3 id="{esc(dlg)}-h">Nhắc <b>{esc(name)}</b> · {key_link(key, base)}</h3>'
                f'<p class="t">{esc(r.get("title") or "")}</p><p class="fl">{flags(r)}</p></div>'
                '<button type="button" class="x" data-close aria-label="Đóng (Esc)">×</button></header>'
                f'<div class="lang" role="radiogroup" aria-label="Ngôn ngữ comment">{radios}</div>{boxes}'
                f'<footer><span class="sub"><output class="count"></output>{recipient} <b>{esc(name)}</b></span>'
                + (f'<span class="warn-inline">{esc(why)}</span>' if why else "")
                + f'<button class="send go"{ask}{f" disabled title={chr(34)}{esc(why)}{chr(34)}" if why else ""}>{esc(btn)}</button>'
                '</footer></form>')
        return cell, f'<dialog class="rm-dlg" id="{esc(dlg)}" aria-labelledby="{esc(dlg)}-h">{form}</dialog>'
    return one


CHIP = {"wait": ("Chờ gửi", "wait"), "sent": ("Đã gửi", "done"),
        "unknown": ("Cần đối soát", "stop"), "blocked": ("Không gửi được", "stop")}


def sends(rs: Any, v: dict, cfg: config.ProjectCfg, token: str, run: str, base: str | None = None,
          only_unsure: bool = False) -> str:
    """One card per approval. only_unsure: just those whose send outcome is unknown (the run is still open and shows
    the rest in the ticket rows; an approval that never went out stays in the audit, the ticket can be sent again)."""
    cards = []
    for a in v.get("approvals") or []:
        led = rs.ledger.get(a["approval_id"])
        state = led.get("state", "")
        if only_unsure and state not in ("sending", "unknown"):
            continue
        form = _hidden(token=token, run=run, approval_id=a["approval_id"])
        if state == "sent":
            chip = "sent"
            url = sent_url(led, a["key"], base)
            status = f'<p class="flash">✅ Đã gửi{" · " + anchor("mở comment", url) if url else ""}</p>'
        elif state in ("sending", "unknown"):
            chip = "unknown"
            box = '<label><input type="checkbox" name="confirm" value="1" required> Tôi đã mở Backlog kiểm tra</label>'
            status = (f'<p class="flash err" role="alert">⚠ Không rõ đã gửi chưa ({esc(led.get("error") or "đang gửi")}).</p>'
                      f'<form method="post" action="/review/act">{form}{_hidden(action="reconcile", verdict="sent")}{box}'
                      '<button>Đã thấy comment: đánh dấu đã gửi</button></form>'
                      f'<form method="post" action="/review/act">{form}{_hidden(action="reconcile", verdict="retry")}{box}'
                      "<button>Không thấy: cho phép gửi lại</button></form>")
        elif why := check(a, cfg, rs.ledger, rs.sender is not None):
            chip, status = "blocked", f'<p class="warn">Không gửi được: {esc(why)}.</p>'
        else:
            chip = "wait"
            label = f'Comment vào {a["key"]}'
            ask = "Gửi comment này lên Backlog? Comment đã gửi không thu hồi được."
            who = "gửi bằng tài khoản M-HUB của tôi"
            status = (f'<form method="post" action="/review/act">{form}{_hidden(action="send")}'
                      f'<label><input type="checkbox" name="confirm" value="1" required> Tôi đã đọc nội dung và người nhận; {who}'
                      "</label><br>"
                      f'<button class="send" data-confirm="{esc(ask)}">'
                      f"📤 {esc(label)}</button></form>")
        text, cls = CHIP[chip]
        cards.append(f'<section class="ask send {cls}"><h2>📤 Bản đã duyệt: {key_link(a["key"], base)}'
                     f'<span class="pill {cls}">{text}</span></h2>'
                     f'<dl><dt>Nơi nhận</dt><dd>Comment vào {esc(a["key"])}, báo cho <span title="Backlog id '
                     f'{esc(str(a["assignee_id"]))}">{esc(a["assignee"])}</span></dd>'
                     f'<dt>Duyệt lúc</dt><dd title="{esc(a["approved_at"])}">{esc(_when(a["approved_at"]))}</dd></dl><pre class="body">{esc(a["body"])}</pre>{status}</section>')
    return "".join(cards)


def _when(iso: str) -> str:
    """'2026-12-15T10:06:50+07:00' → '10:06 · 15/12/2026'; anything else as it is."""
    if len(iso) >= 16 and iso[10] == "T":
        return f"{iso[11:16]} · {iso[8:10]}/{iso[5:7]}/{iso[:4]}"
    return iso


def delta(text: str) -> str:
    return f'<p class="delta">{esc(text)}</p>'


IMPACT = {"in_scope": "Trong phạm vi", "tickets": "Ticket có vấn đề", "findings": "Tổng vấn đề"}


def impact(p: dict, base: str | None) -> str:
    """The scope change in numbers before → after, and which tickets leave or join the list."""
    counts = [(k, a, b) for k, a, b in p.get("counts") or [] if isinstance(a, int) and isinstance(b, int)]
    if not counts:
        return ""
    def row(k: str, a: int, b: int) -> str:
        d = b - a
        cls = "same" if not d or k == "in_scope" else "down" if d < 0 else "up"  # fewer problems is good; scope is neutral
        return (f'<tr><th>{esc(IMPACT.get(k, k))}</th><td>{a}</td><td aria-hidden="true">→</td><td><b>{b}</b></td>'
                f'<td class="{cls}">{"±0" if not d else f"{d:+d}".replace("-", "−")}</td></tr>')
    keys = "".join(f'<p class="keys"><span class="sub">{label}</span> {" ".join(key_link(k, base) for k in p[name][:12])}'
                   f'{" …" if len(p[name]) > 12 else ""}</p>' for name, label in (("removed", "Rời danh sách:"), ("added", "Thêm vào:"))
                   if p.get(name))
    return f'<table class="impact">{"".join(row(*c) for c in counts)}</table>{keys}'
