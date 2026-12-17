"""`investigate`: answer "why does X not work / what happened with X" from the related tickets and Google Chat.

A fixed pipeline, not a free agent: code picks the search words, spends at most a few Chat calls, ranks threads, and
gives the model ONE structured request over the messages it read (no tools). Code then drops every claim unless ALL
its citations are messages it gave the model, and writes the links itself. Nothing here can send anything.

Four outcomes are kept apart: no matching message; matching messages but no supported answer; retrieval not finished
(never said as "not found"); a supported answer.
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from nippo.review.chat import PAGE, ChatLimit, ChatSource, Msg, Spend, names_of, to_msgs
from nippo.review.rules import fold
from nippo.sources import ICT, ISSUE_KEY

MAX_SEARCHES, MAX_THREADS = 3, 2
STOPPED = {"budget": "hết lượt gọi chat của câu hỏi này", "rate": "chạm giới hạn lượt gọi chat mỗi phút",
           "down": "không đọc được Google Chat"}
_LINKY = re.compile(r"https?://|www\.|chat\.google|\]\(", re.IGNORECASE)  # links are written by code only


@dataclass
class Thread:
    id: str
    space_name: str
    msgs: list[Msg] = field(default_factory=list)
    read: bool = False   # the thread itself was listed (not only the search hits)
    more: bool = False   # it is longer than one page: only its newest messages were read

    @property
    def root(self) -> Msg | None:
        return next((m for m in self.msgs if m.root), None)

    def link(self) -> str:
        space, _, thread = self.id.partition("/threads/")
        return f"https://chat.google.com/room/{space.removeprefix('spaces/')}/{thread}"


@dataclass
class Gathered:
    terms: list[str]
    tickets: list[dict]
    threads: list[Thread]
    spend: Spend
    short: list[str] = field(default_factory=list)  # search words with more matches than one page


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def about(title: str, words: list[str]) -> bool:
    """A Latin word matches whole words only ("VAT" is not in "Avatar"); other scripts by substring. Marks ignored."""
    t = fold(nfc(title))
    for w in (fold(nfc(x)) for x in words):
        if (re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", t) if w.isascii() else w in t):
            return True
    return False


def plan(q: dict, snap: dict) -> tuple[list[str], list[dict]]:
    """Search words: the ticket key first (thread roots carry it), then the human's words as typed (Chat search does
    not fold Vietnamese marks, so 'chính tả' must stay 'chính tả'). Also the open tickets whose title matches."""
    seen: dict[str, str] = {}
    for w in (nfc(x).strip() for x in q.get("title_words") or []):
        if w:
            seen.setdefault(w.casefold(), w)  # exact duplicates only: "AI" must not swallow "AI Avatar"
    words = list(seen.values())
    by_key = {i["key"]: i for i in snap["issues"]}
    tickets = [by_key[q["key"]]] if q.get("key") in by_key else []
    tickets += [i for i in snap["issues"] if words and about(i["title"], words) and i not in tickets]
    keys = [q["key"]] if q.get("key") else [t["key"] for t in tickets] if len(tickets) == 1 else []  # several: words only
    return list(dict.fromkeys([*keys, *words]))[:MAX_SEARCHES], tickets[:5]


def _keys(text: str) -> set[str]:
    return set(ISSUE_KEY.findall(text.upper()))


async def gather(chat: ChatSource, terms: list[str], keys: set[str], spend: Spend) -> tuple[list[Thread], list[str]]:
    raw: list[dict] = []
    spaces: dict[str, str] = {}
    short: list[str] = []
    try:
        spaces = await chat.spaces(spend)
        for term in terms:
            page = await chat.search(term, spend)
            raw += page.msgs
            short += [term] if page.more else []
    except ChatLimit as exc:
        spend.stopped = exc.why
    hits: dict[str, list[dict]] = {}
    for m in raw:
        hits.setdefault(m["threadId"], []).append(m)

    def score(item: tuple[str, list[dict]]) -> tuple[int, str]:
        ms = item[1]  # a thread that starts with the ticket key is THE thread of that ticket (exact keys: PRJ-2 ≠ PRJ-27)
        has = [m for m in ms if _keys(m["plaintextBody"]) & keys]
        rooted = any(not m["threadedReply"] for m in has)
        return len({m["messageId"] for m in ms}) + (6 if rooted else 3 if has else 0), max(m["createTime"] for m in ms)

    cutoff, threads = chat.cutoff(), []
    for tid, ms in sorted(hits.items(), key=score, reverse=True)[:MAX_THREADS]:
        name = spaces.get(tid.split("/threads/")[0], "space không rõ tên")
        th = Thread(id=tid, space_name=ISSUE_KEY.sub(lambda k: k.group().replace("-", "‑"), name))
        whole: list[dict] = []
        if not spend.stopped:
            try:
                page = await chat.thread(tid, spend)
                whole, th.read, th.more = page.msgs, True, page.more
            except ChatLimit as exc:
                spend.stopped = exc.why
        # a complete reread is the truth (a deleted message is gone); otherwise the hits plus what was read
        base = whole if th.read and not th.more else ms + whole
        got = {m.id: m for m in to_msgs(base, names_of(raw + whole))}
        msgs = sorted((m for m in got.values() if m.root or datetime.fromisoformat(m.time) >= cutoff), key=lambda m: m.time)
        root = next((m for m in msgs if m.root), None)
        tail = [m for m in msgs if m is not root][-(PAGE - 1):]
        th.msgs = sorted([root, *tail] if root else tail, key=lambda m: m.time)
        if th.msgs:
            threads.append(th)
    return threads, short


def evidence(threads: list[Thread]) -> tuple[str, dict[str, Msg], list[dict]]:
    """What the model reads: one JSON record per message (so a message cannot fake another record), short ids it
    must cite (T1#3), and which thread and space each message is in."""
    lines, ids, items = [], {}, []
    for ti, th in enumerate(threads, 1):
        lines.append(f"Thread T{ti} · space {json.dumps(th.space_name, ensure_ascii=False)} · {len(th.msgs)} messages"
                     + (" (older messages were not read)" if th.more else ""))
        for mi, m in enumerate(th.msgs, 1):
            sid = f"T{ti}#{mi}"
            ids[sid] = m
            items.append({"id": sid, "thread": f"T{ti}", "sender": m.sender, "time": m.time, "text": m.text, "root": m.root})
            lines.append(json.dumps({"id": sid, "time": m.time[:16].replace("T", " "), "sender": m.sender,
                                     "starts_thread": m.root, "text": m.text or "(tệp đính kèm, không có chữ)"},
                                    ensure_ascii=False))
    return "\n".join(lines), ids, items


def _dm(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}" + ("" if iso[:4] == str(datetime.now(ICT).year) else f"/{iso[:4]}")


def _cite(ids: dict[str, Msg], cites: list[str]) -> str:
    ms = sorted((ids[c] for c in cites), key=lambda m: m.time)
    who = list(dict.fromkeys(m.sender for m in ms))[:2]
    first, last = _dm(ms[0].time), _dm(ms[-1].time)
    return f" ({', '.join(who)} · {first if first == last else first + '–' + last})"


def _ok(text: str, cites: list[str], ids: dict[str, Msg]) -> bool:
    """A claim stands only if it has text, no link of its own, and EVERY citation is a message the model was given."""
    return bool(text.strip() and cites and all(c in ids for c in cites) and not _LINKY.search(text))


KINDS = {"fact": "", "hypothesis": "[nghi vấn] ", "status": "[tình trạng] "}


def render(g: Gathered, digest: Any, ids: dict[str, Msg], via: str = "model") -> tuple[str, int]:
    """The answer text, and how many model claims were dropped for unsupported citations."""
    said = "“" + "”, “".join(g.terms) + "”"
    stopped = STOPPED.get(g.spend.stopped, "")
    tickets = ["Ticket chưa đóng liên quan: " + "; ".join(f'{t["key"]} {t["title"]} ({t["status"]})' for t in g.tickets[:3])
               ] if g.tickets else []
    short = (f"“{'”, “'.join(g.short)}” có hơn {PAGE} tin khớp: mới xét {PAGE} tin mới nhất mỗi từ.") if g.short else ""
    out: list[str]
    dropped = 0
    if not g.threads:
        out = ([(f"Chưa tìm xong trong Google Chat ({stopped}): chưa kết luận gì, không có nghĩa là không có tin nào. "
                "Thử lại sau khoảng 1 phút.")] if stopped else
               [(f"Không thấy tin nào trong Google Chat chứa {said} (mọi space bạn tham gia, 90 ngày gần nhất). "
                "Thử từ khác ngắn hơn, có dấu, hoặc tên tiếng Nhật của chức năng.")]) + tickets
    else:
        lines, cited = [], set()
        for c in digest.claims[:4]:
            if not _ok(c.text_vi, c.cites, ids):
                dropped += 1
                continue
            cited.update(c.cites)
            lines.append(f"• {KINDS.get(c.kind, '')}{' '.join(c.text_vi.split())}{_cite(ids, c.cites)}")
        spaces = ", ".join(dict.fromkeys(th.space_name for th in g.threads))
        found = f"{len(g.threads)} thread chứa {said} (space {spaces})"
        if not lines and stopped:
            out = [f"Chưa tìm xong trong Google Chat ({stopped}): đã đọc {found} nhưng chưa đủ để trả lời; chưa kết luận gì."]
        elif not lines and dropped:
            out = [(f"Chưa có câu trả lời có dẫn chứng: đã đọc {found}, nhưng {dropped} ý model đưa ra không khớp tin đã đọc "
                   "nên code bỏ hết. Chưa kết luận gì; hỏi lại cụ thể hơn hoặc mở thread để đọc.")]
        elif not lines:
            out = [f"Không thấy thảo luận nào về chuyện này trong Google Chat: {found} nhưng không nói về câu hỏi."
                   + (" " + short if short else "")]
            short = ""
        else:
            code_head = via.startswith("kịch bản")
            if code_head:  # the scripted digest's sentence is written by code, not taken from chat
                head = digest.summary_vi.strip()
            elif _ok(digest.summary_vi, digest.summary_cites, ids):
                cited.update(digest.summary_cites)
                head = (KINDS.get(digest.summary_kind, "") + " ".join(digest.summary_vi.split())
                        + _cite(ids, digest.summary_cites))
            else:
                head = "các ý có dẫn chứng:"
            out = [f"🔎 Google Chat ({said}): {head}", *lines]
        out += tickets
        if lines:
            used = {x.split("#")[0] for x in cited}
            shown = [th for i, th in enumerate(g.threads, 1) if f"T{i}" in used]
            if len(shown) < len(g.threads):
                out.append(f"(+{len(g.threads) - len(shown)} thread khớp từ khóa nhưng không dùng cho câu trả lời)")
            for th in shown:
                title = " ".join(th.root.text.split())[:90] if th.root else ""
                first, last = _dm(th.msgs[0].time), _dm(th.msgs[-1].time)
                read = ("" if th.read and not th.more else f" (thread dài hơn: mới đọc {PAGE} tin mới nhất)" if th.more
                        else " (chỉ các tin khớp từ khóa)")
                out.append(f"Thread “{title or '(chưa đọc được tin mở đầu)'}” · space {th.space_name} · {len(th.msgs)} tin "
                           f"{first if first == last else first + '–' + last}{read}: {th.link()}")
            if stopped:
                out.append(f"⚠ Chưa tìm hết ({stopped}): câu trả lời có thể thiếu.")
        if short:
            out.append("⚠ " + short)
    at = datetime.fromtimestamp(g.spend.oldest, ICT) if g.spend.oldest else datetime.now(ICT)
    out.append(f"Tin chat tính đến {at:%H:%M:%S} · {g.spend.calls} lượt gọi chat"
               + (f" (+{g.spend.reused} dùng lại)" if g.spend.reused else "")
               + ((" · model tóm tắt" if via == "model" else f" · {via} tóm tắt") + ", code kiểm mọi trích dẫn"
                  if g.threads else ""))
    return "\n".join(out), dropped


def run(chat: ChatSource | None, brain: Any, fallback: Any, q: dict, snap: dict, question: str) -> tuple[str, dict]:
    """The whole `investigate` answer and an audit note (counts and ids only: no chat text goes into the audit)."""
    terms, tickets = plan(q, snap)
    spend = Spend(stopped="down" if chat is None else "")
    keys = {t["key"] for t in tickets} | _keys(" ".join(terms))
    threads, short = asyncio.run(gather(chat, terms, keys, spend)) if terms and chat is not None else ([], [])
    g = Gathered(terms, tickets, threads, spend, short)
    digest, via, ids = None, "", {}
    if threads:
        text, ids, items = evidence(threads)
        try:
            digest, via = brain.investigate(question, text, items), getattr(brain, "via", "model")
        except Exception as exc:  # noqa: BLE001 - model down / bad output: the code summary still answers
            digest, via = fallback.investigate(question, text, items), f"kịch bản (model lỗi: {type(exc).__name__})"
    answer, dropped = render(g, digest, ids, via)
    note = {"terms": terms, "calls": spend.calls, "reused": spend.reused, "stopped": spend.stopped, "via": via,
            "threads": [t.id for t in threads], "messages": len(ids), "dropped_claims": dropped, "short": short}
    return answer, note
