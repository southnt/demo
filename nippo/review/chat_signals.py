"""Manual, read-only handoff observations. Raw messages live only during projection."""
from __future__ import annotations

import asyncio
import re
import unicodedata
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from nippo.links import chat_url, valid_base
from nippo.review.chat import LOOKBACK_DAYS, PAGE, ChatLimit, ChatSource, Spend, label
from nippo.review.config import ProjectCfg, named_space
from nippo.review.rules import fold
from nippo.sources import ICT, has_secret

TOOLS = frozenset({"list_messages", "search_messages"})
DEADLINE = 20      # one named-space scan: up to 6 calls of ~2 s each (measured live, 2026-12-18)
ALL_DEADLINE = 40  # all-spaces scan: up to 10 calls
VERSION = 1
ALL_BUDGET = 10
MAX_SPACES = 3
PHRASES = {
    "ready_for_test": ("test lại giúp em", "nhờ test lại", "test lại được rồi", "sẵn sàng để test",
                       "please retest", "ready for retest", "ready for testing", "ready to test",
                       "再テストお願いします", "再テストをお願いします", "テスト可能です"),
    "deploy": ("đã deploy", "deploy rồi", "deploy r", "deploy xong", "đã triển khai", "triển khai xong",
               "deploy lên stg rồi", "deploy bản mới lên stg r", "i deployed", "i've deployed", "deployed to staging",
               "デプロイしました", "デプロイ済み"),
    "push": ("đã đẩy", "đẩy rồi", "đẩy r", "đẩy xong", "đẩy code rồi", "đẩy code fix r", "đã push",
             "push rồi", "push r", "push xong", "i pushed", "i've pushed", "pushed to staging",
             "プッシュしました", "pushしました", "プッシュ済み"),
    "fix": ("đã sửa", "sửa rồi", "sửa xong", "đã fix", "fix rồi", "fix r", "fix xong",
            "i fixed", "i've fixed", "fixed it", "修正しました", "修正済み", "直しました"),
}
_GUARD = re.compile(
    r"\b(chua|khong|ko|chuan\s+bi|sap|se|mai|tuong|neu|nhung|bi loi|that bai|dung chua|ha|a khong|"
    r"not|no|never|yet|will|won't|would|if|maybe|but|failed|revert(?:ed)?|roll(?:ed)? back|rollback|"
    r"have you|did you|can you|is it|are you|is this|has it|have i|did i|when|whether)\b|n't\b|未|まだ|これから|予定|ません|ない|失敗|ですが|ましたか|ですか|でしょうか|ますか|"
    r'[?？"“”「」『』`]|^\s*>|(?:^|\s)\x27[^\n]+\x27', re.MULTILINE)
_MENTION = re.compile(r'<chat-user\b[^>]*?\sdata-user="(users/[A-Za-z0-9_-]+)"[^>]*>.*?</chat-user>', re.DOTALL)
_KEY = re.compile(r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9_]*-[0-9]+(?![A-Za-z0-9_])")
_URL = re.compile(r"(?:https?://|www\.)[^\s<>)\]]+", re.IGNORECASE)


def _fold_latin(text: str) -> str:
    # Vietnamese folding would also strip dakuten from Japanese (まだ → また).
    return re.sub(r"[A-Za-zÀ-ɏḀ-ỿ]+", lambda m: fold(m[0]), text)


def match_phrase(body: str) -> tuple[str, str] | None:
    """Return only dictionary phrases. Reject ambiguous messages before looking for a positive."""
    if has_secret(body):
        return None
    text = unicodedata.normalize("NFC", body).lower().replace("’", "'")
    plain = _fold_latin(text)
    if _GUARD.search(plain) or re.search(r"\b(à|ư|hả|sao)\b", text):
        return None
    text = " ".join(text.split())
    plain = " ".join(plain.split())
    for category, phrases in PHRASES.items():
        for phrase in phrases:
            if re.search(r"[ぁ-ヿ一-鿿]", phrase):
                if phrase in text:
                    return category, phrase
            elif re.search(r"(?<!\w)" + re.escape(fold(phrase)) + r"(?!\w)", plain):
                if phrase.startswith("đẩy") and "đẩy" not in text and not re.search(r"\b(?:em|e|da) day\b", plain):
                    continue
                return category, phrase
    return None


def root_key(body: str, base: str | None = None) -> str:
    keys = set(_KEY.findall(body))
    if len(keys) != 1:
        return ""
    key = keys.pop()
    for url in _URL.findall(body):
        if key in url:
            host, _, path = url.partition("/view/")
            if valid_base(host) != host or (base and host != base) or path.split("#")[0].split("?")[0] != key:
                return ""
    return key


def thread_link(thread_id: str, spaces: tuple[str, ...] | str) -> str:
    space, _, suffix = thread_id.partition("/threads/")
    url = chat_url(f"{space}/messages/{suffix}.{suffix}")
    if not named_space(space) or (spaces != "all" and space not in spaces) or not url:
        raise ValueError("Invalid Chat thread")
    return url + "?cls=10"


def tickets(cfg: ProjectCfg, snap: dict) -> dict[str, dict]:
    """Use the project's active statuses and the same default handoff queue as planning_view."""
    return {i["key"]: i for i in snap["issues"]
            if i["key"].startswith(cfg.key + "-") and i.get("status_id") != 4 and i["status"] != "Closed"
            and (i["status"] in cfg.active_statuses or cfg.handoff_statuses is None
                 or i["status"] in cfg.handoff_statuses)}


def relationship(sender: str, owner: str) -> str:
    def norm(s):
        return " ".join(unicodedata.normalize("NFC", s).casefold().split())

    if not owner or sender in {"", "?"} or owner == "?" or not norm(owner):
        return "unknown"
    return "assignee_verified" if norm(sender) == norm(owner) else "other"


@dataclass(frozen=True)
class ChatSignal:
    project: str
    key: str
    category: str
    phrase: str
    space_id: str
    message_id: str
    thread_id: str
    time: str
    sender: str
    sender_rel: str
    mentions_me: bool
    backlog_status: str
    backlog_updated: str
    link: str
    matcher_version: int
    coverage: str


@dataclass(frozen=True)
class Result:
    scanned_at: str
    coverage: str
    reasons: tuple[str, ...]
    signals: tuple[ChatSignal, ...]
    discovered_spaces: tuple[str, ...] = ()
    scanned_count: int = 0


@dataclass(frozen=True)
class Hit:
    mid: str
    tid: str
    at: datetime
    sender: str
    comparable: bool
    category: str
    phrase: str
    mentions_me: bool
    reply_key: str


@dataclass
class Projection:
    start: datetime
    end: datetime
    base: str | None
    hits: dict[str, Hit] = field(default_factory=dict)
    roots: dict[str, str] = field(default_factory=dict)
    reasons: set[str] = field(default_factory=set)
    discovered_spaces: tuple[str, ...] = ()
    scanned: set[str] = field(default_factory=set)

    def message(self, m: dict, space: str, me: str | None, discover: bool, thread: str) -> None:
        mid, tid = m["messageId"], m["threadId"]
        if not named_space(space) or (thread and tid != thread):
            raise ValueError
        ids = re.fullmatch(re.escape(space) + r"/messages/([\w-]+)\.([\w-]+)", mid, re.ASCII)
        if (not ids or tid != space + "/threads/" + ids[1]
                or m.get("conversationType", "NAMED_SPACE") != "NAMED_SPACE"):
            raise ValueError
        body = m.get("plaintextBody") or ""
        if not isinstance(body, str):
            raise TypeError
        # A quote-reply keeps the quoted text in quotedMessageMetadata, never in plaintextBody (checked live,
        # 2026-12-18): only the writer's own words are matched.
        safe = not has_secret(body)
        if ids[1] == ids[2] and not m.get("threadedReply"):
            self.roots[tid] = root_key(body, self.base) if safe else ""
            return
        if ids[1] == ids[2] or (discover and m.get("threadedReply") is not True):
            raise ValueError
        if not discover:
            return
        at = datetime.fromisoformat(m["createTime"])
        if not at.tzinfo:
            raise ValueError
        at = at.astimezone(ICT)
        if not self.start <= at <= self.end:
            return
        sender = m.get("sender") or {}
        if not safe or sender.get("userType") != "HUMAN":
            return
        name = sender.get("displayName") or ""
        if has_secret(name):
            return
        text = _MENTION.sub(" ", body)
        matched = match_phrase(text)
        keys = set(_KEY.findall(text))
        if matched and len(keys) <= 1:
            mentioned = bool(me and any(x[1] == me for x in _MENTION.finditer(body)))
            display = label(name)
            # Sanitization/truncation must never manufacture an exact name match.
            comparable = display == " ".join(name.split())
            self.hits[mid] = Hit(mid, tid, at, display, comparable, *matched, mentioned, next(iter(keys), ""))

    def page(self, data, project):
        if isinstance(data, dict) and (data.get("code") == 429 or data.get("status") == "RESOURCE_EXHAUSTED"):
            raise ChatLimit("rate")
        if isinstance(data, dict) and not data.keys() & {"messages", "error", "code", "status"}:
            data = {**data, "messages": []}  # an empty last page comes back as {} (checked live, 2026-12-18)
        if (not isinstance(data, dict) or "error" in data or not isinstance(data.get("messages"), list)
                or data.get("conversationType", "NAMED_SPACE") != "NAMED_SPACE"):
            raise ChatLimit("down")
        token = data.get("nextPageToken") or ""
        if not isinstance(token, str):
            raise ChatLimit("down")
        for m in data["messages"]:
            try:
                project(m)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                self.reasons.add("malformed")
        return token


async def read(source, name, args, spend, shape):
    if name not in TOOLS:
        raise PermissionError(name)
    return await source.uncached(name, args, spend, shape)


def utc(at):
    return at.astimezone(UTC).isoformat().replace("+00:00", "Z")


async def discover_spaces(source: ChatSource, key: str, p: Projection, spend: Spend) -> tuple[str, ...]:
    # Only project-key search metadata participates in ranking. Never seed hits or roots here.
    matches: dict[str, dict[str, datetime]] = {}

    def record(m):
        mid = m["messageId"]
        space, _, suffix = mid.partition("/messages/")
        if not re.fullmatch(r"spaces/[A-Za-z0-9_-]+", space):
            raise ValueError
        if not named_space(space) or m.get("conversationType", "NAMED_SPACE") != "NAMED_SPACE":
            return
        at = datetime.fromisoformat(m["createTime"])
        if not at.tzinfo or not re.fullmatch(r"[\w-]+(?:\.[\w-]+)?", suffix, re.ASCII):
            raise ValueError
        matches.setdefault(space, {})[mid] = at

    params = {"conversationTypes": ["NAMED_SPACE"], "keywords": [key],
              "startTime": utc(p.end - timedelta(days=30))}
    args = {"searchParameters": params, "pageSize": 100}
    for _ in range(2):
        token = await read(source, "search_messages", args, spend, lambda data: p.page(data, record))
        if not token:
            break
        args = args | {"pageToken": token}
    else:
        p.reasons.add("more_pages")

    ranked = sorted(matches, key=lambda s: (len(matches[s]), max(matches[s].values())), reverse=True)
    if len(ranked) > MAX_SPACES:
        p.reasons.add("more_spaces")
    return tuple(ranked[:MAX_SPACES])


async def retrieve(source: ChatSource, cfg: ProjectCfg, p: Projection) -> None:
    spaces = cfg.chat_signals.spaces
    if spaces == "all":
        spend = Spend(budget=ALL_BUDGET)
        spaces = p.discovered_spaces = await discover_spaces(source, cfg.key, p, spend)
    else:
        spend = Spend()

    async def page(space, token="", *, search=False, thread=""):
        params = {"conversationId": space}  # list_messages rejects conversationTypes (HTTP 400, checked live)
        if search:
            params.update(keywords=[cfg.key], conversationTypes=["NAMED_SPACE"],
                          startTime=utc(p.end - timedelta(days=LOOKBACK_DAYS)))
        elif thread:
            params["threadId"] = thread
        else:
            params["startTime"] = utc(p.start)
        args = {"searchParameters": params} if search else params
        args["pageSize"] = PAGE
        if token:
            args["pageToken"] = token

        def project(m):
            p.message(m, space, source.user_id, not (search or thread), thread)

        nxt = await read(source, "search_messages" if search else "list_messages", args, spend,
                         lambda data: p.page(data, project))
        if not search and not thread:
            p.scanned.add(space)
        return nxt

    # Reserve three recent-message pages independently of the discovery cost.
    pages = deque((s, "") for s in spaces)
    list_start = spend.calls
    while pages and spend.calls - list_start < 3:
        space, token = pages.popleft()
        if nxt := await page(space, token):
            pages.append((space, nxt))
    if pages:
        p.reasons.add("more_pages")

    threads = list(dict.fromkeys(h.tid for h in ordered(p)))
    searches = deque((s, "") for s in spaces
                     if any(t.startswith(s + "/") and t not in p.roots for t in threads))
    for _ in range(max(2, len(searches))):
        if not searches:
            break
        space, token = searches.popleft()
        nxt = await page(space, token, search=True)
        if nxt and any(t.startswith(space + "/") and t not in p.roots for t in threads):
            searches.append((space, nxt))
    for tid in threads:
        token = ""
        while tid not in p.roots:
            token = await page(tid.split("/threads/")[0], token, thread=tid)
            if not token:
                if tid not in p.roots:
                    p.reasons.add("root_missing")
                break


def ordered(p):
    return sorted(p.hits.values(), key=lambda h: (-h.at.timestamp(), h.mid))


async def scan(source: ChatSource | None, cfg: ProjectCfg, snap: dict, base: str | None = None) -> Result:
    end = datetime.fromtimestamp(source.now(), ICT) if source else datetime.now(ICT)
    settings = cfg.chat_signals
    if not settings.enabled or not settings.spaces:
        return Result(end.isoformat(), "disabled", (), ())
    issues = tickets(cfg, snap)
    p = Projection(end - timedelta(hours=settings.lookback_hours), end, base)
    try:
        if source is None:
            raise ChatLimit("disconnected")
        async with asyncio.timeout(ALL_DEADLINE if settings.spaces == "all" else DEADLINE):
            await retrieve(source, cfg, p)
    except TimeoutError:
        p.reasons.add("timeout")
    except ChatLimit as exc:
        p.reasons.add(exc.why if exc.why in {"rate", "budget", "timeout", "disconnected"} else "down")

    coverage = "partial" if p.reasons else "complete"
    signals = []
    for h in ordered(p):
        key = p.roots.get(h.tid)
        if key not in issues or (h.reply_key and h.reply_key != key):
            continue
        i = issues[key]
        link = thread_link(h.tid, p.discovered_spaces if settings.spaces == "all" else settings.spaces)
        signals.append(ChatSignal(cfg.key, key, h.category, h.phrase, h.tid.partition("/threads/")[0],
                                  h.mid, h.tid, h.at.isoformat(), h.sender,
                                  relationship(h.sender, i.get("assignee")), h.mentions_me, i["status"],
                                  i.get("updated", ""), link, VERSION, coverage))
    return Result(end.isoformat(), coverage, tuple(sorted(p.reasons)), tuple(signals),
                  p.discovered_spaces, len(p.scanned) if settings.spaces == "all" else 0)
