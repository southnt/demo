"""Japanese answers in the chat: a question asked in Japanese gets its answer in Japanese.

Same facts as rules.answer (code computes them from the snapshot, never the model); only the sentences differ. The
language is read by code from the message itself (kana), not chosen by the model.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date

from nippo.review.rules import (
    Masker,
    _people_rows,
    flags,
    in_scope,
    open_rows,
    search_hits,
    title_hit,
)

__all__ = ["JA_FALLBACK", "JA_NOOP", "JA_RULES", "JA_UNSUPPORTED", "answer_ja", "is_japanese"]

_KANA = re.compile(r"[぀-ヿｦ-ﾟ]")
JA_RULES = {"overdue": "期限超過", "no_start": "開始日未入力", "no_due": "期限日未入力", "no_estimate": "予定時間未入力"}
JA_FALLBACK = "すみません、もう少し具体的に教えてください（担当者・チケット・ステータス名など）。"
JA_UNSUPPORTED = ("エージェントができるのは、結果への質問への回答とレビュー範囲の変更です。コメントはエージェントが書き直さないので、"
                  "チケットのコメント欄を直接編集して 📤 を押してください（エージェントは自分では送信しません）。")
JA_NOOP = "レビュー範囲はすでにその設定です。変更はありません。"


def is_japanese(text: str) -> bool:
    """Hiragana or katakana in the message. Kanji alone is not enough: Vietnamese users paste 期限超過 as a term."""
    return bool(_KANA.search(text or ""))


def _flags_ja(r: dict) -> str:
    return "、".join(f'{r["detail"]["days_late"]}日超過' if c == "overdue" else JA_RULES[c] for c in r["flags"])


def _keys(rows: list[dict]) -> str:
    return "、".join(r["key"] for r in rows[:20])


def _explain(q: dict, snapshot: dict, f: dict, today: date, m: Masker) -> str:
    it = next((i for i in snapshot["issues"] if i["key"] == q.get("key")), None)
    if it is None:
        return f'{q.get("key")} は読み込んだ未完了チケットにありません。'
    est = "—" if it["estimate"] is None else f'{it["estimate"]:g}h'
    vals = (f'ステータス {it["status"]}・担当 {m.label(it["assignee_id"])}・開始日 {it["start"] or "—"}・'
            f'期限日 {it["due"] or "—"}・予定時間 {est}')
    if not in_scope(it, f):
        return f'{it["key"]}：{vals}。現在の絞り込みではレビュー範囲外です。'
    hit, detail = flags(it, today, f["enabled_rules"])
    if not hit:
        return f'{it["key"]}：{vals}。ルール違反はありません。'
    why = {"overdue": f'期限日 {it["due"]} から {detail.get("days_late")} 日過ぎていますが、ステータスが {it["status"]} のままです',
           "no_start": "開始日が未入力です", "no_due": "期限日が未入力です", "no_estimate": "予定時間が未入力です（0時間は入力済み扱い）"}
    return f'{it["key"]}：{vals}。指摘の理由：' + "。".join(why[c] for c in hit) + "。（ルールはモデルではなくコードが判定）"


def _search(q: dict, rows: list[dict], snapshot: dict, f: dict, m: Masker) -> str:
    words = q.get("title_words") or []
    said = "、".join(f"「{w}」" for w in words)
    found = {r["key"]: r for r in rows}
    hits = search_hits(q, rows, snapshot)
    rule = JA_RULES[q["rule"]] + "の" if q.get("rule") else ""
    if not hits:
        return f"件名に{said}を含む{rule}未完了チケットはありません。"
    def one(i: dict) -> str:
        note = _flags_ja(found[i["key"]]) if i["key"] in found else "問題なし" if in_scope(i, f) else "レビュー範囲外"
        return f'{i["key"]} {i["title"][:69]}（{i["status"]}、{m.label(i["assignee_id"])}；{note}）'
    bad = sum(1 for i in hits if i["key"] in found)
    if rule:
        return (f"件名に{said}を含む{rule}チケットは {len(hits)} 件：" + "".join("\n• " + one(i) for i in hits[:20])
                + ("\n…" if len(hits) > 20 else ""))
    return (f"件名に{said}を含む未完了チケットは {len(hits)} 件、うち問題ありは {bad} 件："
            + "".join("\n• " + one(i) for i in hits[:20]) + ("\n…" if len(hits) > 20 else ""))


def answer_ja(q: dict, rows: list[dict], snapshot: dict, f: dict, today: date, m: Masker) -> str:
    """rules.answer, in Japanese."""
    kind, rule, pid = q.get("type"), q.get("rule"), q.get("person_id")
    what = JA_RULES[rule] if rule else "問題あり"
    if kind == "explain_ticket":
        return _explain(q, snapshot, f, today, m)
    if kind == "search":
        return _search(q, rows, snapshot, f, m)
    if q.get("scope") == "open" and not rule and kind in ("count", "list"):
        hits, found = open_rows(q, snapshot), {r["key"] for r in rows}
        who = f"（{m.label(pid)}）" if pid is not None else ""
        head = (f"未完了チケット{who}：{len(hits)} 件（読み込み {len(snapshot['issues'])} 件）、"
                f"レビュー範囲内 {sum(in_scope(i, f) for i in hits)} 件、問題あり {sum(i['key'] in found for i in hits)} 件")
        return head + ("。" if kind == "count" else "：" + "".join(
            f'\n• {i["key"]} {i["title"][:60]}（{i["status"]}、{m.label(i["assignee_id"])}）' for i in hits[:20]))
    hits = _people_rows(rows, rule, pid)
    if q.get("title_words"):
        hits = [r for r in hits if title_hit(r.get("title"), q["title_words"])]
        what += "・件名に" + "、".join(f"「{w}」" for w in q["title_words"])
    if kind == "count":
        who = f"（{m.label(pid)}）" if pid is not None else ""
        return f"{what}のチケット{who}：{len(hits)} 件" + (f"（{_keys(hits)}）" if hits else "") + "。"
    if kind == "rank_people":
        cnt = Counter(r["assignee_id"] for r in hits if r["assignee_id"] is not None)
        if not cnt:
            return f"{what}のチケットを持つ人はいません。"
        lines = [f'{m.label(p)}：{n} 件（{_keys([r for r in hits if r["assignee_id"] == p])}）' for p, n in cnt.most_common(5)]
        return f"{what}のチケット数（多い順）：" + "".join("\n• " + ln for ln in lines)
    if kind == "list":
        if not hits:
            return f"{what}のチケットはありません。"
        return (f"{what}のチケット {len(hits)} 件：" + "".join(
            f'\n• {r["key"]} {r["title"][:60]}（{m.label(r["assignee_id"])}、{_flags_ja(r)}）' for r in hits[:20])
            + ("\n…" if len(hits) > 20 else ""))
    return "この質問にはまだ答えられません。"
