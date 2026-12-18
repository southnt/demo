"""Transient projection of two account-wide searches, independent of Backlog."""
import asyncio
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from nippo.review.chat import ChatLimit, ChatSource, Spend, clean, label
from nippo.review.chat_read import (
    DEADLINE,
    MENTION,
    Projection,
    read,
    thread_link,
    utc,
)
from nippo.review.config import ChatMine
from nippo.sources import ICT, has_secret

VERSION = 1
_ASK = re.compile(r"\b(?:giúp|nhờ|nhé|được không|chốt|check|review|xem|test|làm|gửi|please|can you|could you)\b"
                  r"|[?？]|お願い|ください|確認")
_TIME = re.compile(r"\b(?:sáng mai|chiều mai|tối mai|ngày mai|mai|tuần sau|hôm nay|cuối ngày|nay|chiều|tối|sáng|"
                   r"tí|lát|this afternoon|today|tonight|tomorrow|later|eod)\b|後で|あとで|午後|今日中|明日")
_SELF = re.compile(r"\b(?:anh|em|mình|tôi|a|e)\b")
_ACTION = re.compile(r"\b(?:làm|gửi|xử lý|check|xem|sửa|fix|cập nhật|báo|trả lời|review|chuẩn bị|viết|dịch|"
                     r"hoàn thành|test|đẩy|push|deploy)\b")
_EN = re.compile(r"\b(?:i'll|i will|let me)\s+(?!today\b|tonight\b|tomorrow\b|later\b|eod\b)[a-z]+\b")
_JA = re.compile(r"します|やります|送ります")
_GUARD = re.compile(r"""[?？"“”「」『』`]|^\s*>|(?:^|\s)'[^\n]+'|\b(?:chưa|không|ko|đừng|đã|rồi|r|hả|à|ư|sao|"""
                    r"not|never|i did|did i|already|can you|could you|will you|được chứ|phải không)\b|n't\b|ません|ない|ますか|ですか", re.MULTILINE)
_ID = re.compile(r"users/[A-Za-z0-9_-]+")


def classify(body: str) -> tuple[str, str]:
    text = " ".join(unicodedata.normalize("NFC", MENTION.sub(" ", body)).lower().split())
    if not text and MENTION.search(body):
        return "ping", ""
    hit = _ASK.search(text)
    return ("ask", hit[0]) if hit else ("fyi", "")


def due(cue: str, at: datetime) -> datetime:
    at = at.astimezone(ICT)
    if cue in {"tí", "lát", "later", "後で", "あとで"}:
        return at + timedelta(hours=2)
    if cue == "tuần sau":
        at += timedelta(days=7 - at.weekday())
    elif cue.endswith("mai") or cue in {"tomorrow", "明日"}:
        at += timedelta(days=1)
    hour = {"sáng": 12, "chiều": 17, "this afternoon": 17, "午後": 17, "tối": 21, "tonight": 21}
    return at.replace(hour=hour.get(cue.removesuffix(" mai"), 18), minute=0, second=0, microsecond=0)


def promise(body: str, at: datetime) -> tuple[str, datetime, str] | None:
    if has_secret(body):
        return None
    plain = unicodedata.normalize("NFC", MENTION.sub(" ", body))
    text = plain.lower().replace("’", "'")
    # Embedded feasibility check in a plan, and "rồi" linking the next action.
    guarded = re.sub(r"\bxem được không rồi (?=hoàn thành\b)", "", text)
    if _GUARD.search(guarded):
        return None
    # Strip addresses before sentence splitting so even a partial email cannot be saved.
    cleaned = clean(_ID.sub("", plain), {})
    for sentence in re.split(r"[.!;。！\n]", cleaned):
        sentence = " ".join(sentence.split())
        clause = sentence.lower().replace("’", "'")
        for match in _TIME.finditer(clause):
            cue = match[0]
            near = clause[max(0, match.start() - 85):match.end() + 85]
            if cue in {"this afternoon", "today", "tonight", "tomorrow", "later", "eod"}:
                ok = _EN.search(near)
            elif cue in {"後で", "あとで", "午後", "今日中", "明日"}:
                ok = _JA.search(clause, match.end(), match.end() + 65)
            else:
                ok = any(_ACTION.search(near, pronoun.end(), pronoun.end() + 80) for pronoun in _SELF.finditer(near))
            if ok:
                start = max(0, match.end() - 80)
                excerpt = sentence[start:start + 100]
                return cue, due(cue, at), cue if has_secret(excerpt) else excerpt
    return None


@dataclass(frozen=True)
class Item:
    message_id: str
    category: str
    sender: str
    cue: str
    time: str
    link: str
    due: str = ""
    replied: bool = False


@dataclass(frozen=True)
class Result:
    scanned_at: str
    coverage: str
    reasons: tuple[str, ...]
    items: tuple[Item, ...]


def thread_id(mid: str) -> str:
    ids = re.fullmatch(r"(spaces/[\w-]+)/messages/([\w-]+)\.[\w-]+", mid, re.ASCII)
    if not ids:
        raise ValueError("Invalid Chat id")
    return f"{ids[1]}/threads/{ids[2]}"


def whoami(own_msgs, tagged: dict[str, int]) -> str | None:
    """My Chat id: the sender id that wrote most of the sender:"me" results, weighted by how often the mentions-me
    results tag it. A tie or a lone weak candidate means unknown (better to promise nothing than to misattribute)."""
    score: dict[str, int] = {}
    for uid, *_ in own_msgs:
        if uid:
            score[uid] = score.get(uid, 0) + 1
    for uid in score:
        score[uid] += 3 * tagged.get(uid, 0)
    ranked = sorted(score.items(), key=lambda kv: -kv[1])
    if not ranked or (len(ranked) > 1 and ranked[0][1] == ranked[1][1]):
        return None
    return ranked[0][0]


async def scan(source: ChatSource | None, settings: ChatMine) -> Result:
    end = datetime.fromtimestamp(source.now(), ICT) if source else datetime.now(ICT)
    if not settings.enabled:
        return Result(end.isoformat(), "disabled", (), ())
    p = Projection(end - timedelta(hours=settings.lookback_hours), end, None)
    spend = Spend()
    mentions: dict[str, tuple[str, Item]] = {}
    promises: dict[str, Item] = {}
    latest: dict[str, datetime] = {}
    own_ids: set[str] = set()
    own_msgs: list[tuple[str, str, str, datetime, str, str]] = []
    tagged: dict[str, int] = {}

    def project(m, own):
        mid = m["messageId"]
        tid = thread_id(mid)
        link = thread_link(tid, "all")
        at = datetime.fromisoformat(m["createTime"])
        if (tid != m["threadId"] or m.get("conversationType", "NAMED_SPACE") != "NAMED_SPACE"
                or not at.tzinfo):
            raise ValueError
        at = at.astimezone(ICT)
        sender = m["sender"]
        if not p.start <= at <= end or sender["userType"] != "HUMAN":
            return
        uid = sender.get("userId", "")
        if uid and re.fullmatch(r"[A-Za-z0-9_-]+", uid):
            uid = "users/" + uid
        if uid and not _ID.fullmatch(uid):
            raise ValueError
        body = m.get("plaintextBody", "")
        if not isinstance(body, str):
            raise TypeError
        if own:
            # sender:"me" also returns the other people's messages of the same threads, so "mine" is decided
            # after both searches (see whoami), never from the first message seen.
            own_msgs.append((uid, mid, tid, at, body, link))
        elif body.strip() and not has_secret(body):
            name = sender.get("displayName") or ""
            if has_secret(name):
                return
            for tag in MENTION.finditer(body):
                tagged[tag[1]] = tagged.get(tag[1], 0) + 1
            category, cue = classify(body)
            mentions[mid] = uid, Item(mid, category, label(_ID.sub("", name)), cue, at.isoformat(), link)

    async def search(own):
        params = {"conversationTypes": ["NAMED_SPACE"], "startTime": utc(p.start)}
        params.update({"sender": "me"} if own else {"mentionsMe": True})
        args = {"pageSize": 100, "searchParameters": params}
        for _ in range(3 if own else 2):
            token = await read(source, "search_messages", args, spend,
                               lambda data: p.page(data, lambda m: project(m, own)))
            if not token:
                return
            args = args | {"pageToken": token}
        p.reasons.add("more_pages")

    if source is None:
        p.reasons.add("disconnected")
    else:
        try:
            async with asyncio.timeout(DEADLINE):
                for own in (False, True):
                    try:
                        await search(own)
                    except ChatLimit as exc:
                        if exc.why in {"budget", "rate", "timeout", "disconnected"}:
                            p.reasons.add(exc.why)
                            break
                        p.reasons.add("down")
        except TimeoutError:
            p.reasons.add("timeout")
    me = source.user_id if source else None
    if source and own_msgs and not me:
        me = whoami(own_msgs, tagged)
        if me:
            source.learned_user_id = me
        else:
            p.reasons.add("malformed")  # cannot tell which messages are mine: promise nothing
    for uid, mid, tid, at, body, link in own_msgs:
        if not me or uid != me:
            continue
        own_ids.add(mid)
        latest[tid] = max(at, latest.get(tid, at))
        if hit := promise(body, at):
            cue, deadline, sentence = hit
            promises[mid] = Item(mid, "promise", "", cue if me in sentence else sentence, at.isoformat(), link,
                                 deadline.isoformat())
    items = list(promises.values())
    items.extend(item for mid, (uid, item) in mentions.items()
                 if mid not in own_ids and not (uid and uid == me))
    items.sort(key=lambda i: (i.time, i.message_id), reverse=True)
    # A later message of mine in the thread only softens a request; it never closes a promise (chat banter is not "done").
    rows = tuple(i if i.category == "promise" else
                 replace(i, replied=latest.get(thread_id(i.message_id), p.start) > datetime.fromisoformat(i.time))
                 for i in items)
    return Result(end.isoformat(), "partial" if p.reasons else "complete", tuple(sorted(p.reasons)), rows)
