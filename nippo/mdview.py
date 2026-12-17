"""Markdown → HTML for the reports `report.py` writes: headings, (nested) lists, paragraphs, **bold**, `code`.

Every text run is HTML-escaped before any markup is added, so model or chat text can never become HTML.
Anything outside this subset is shown as plain text.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable

from nippo.links import anchor

_ITEM = re.compile(r"^( *)(\d+\.|[-*]) (.*)$")
_TAG = re.compile(r"\*\*\[([^\]\n]+)\]\*\*")                    # **[Nhắc: Khoa LV]** → action badge
_SRC = re.compile(r"\[((?:chat|backlog):[^\]\s]+)\]")            # [chat:abc] → source id
_REF = re.compile(_SRC.pattern + r"|\b([A-Z][A-Z0-9_]+-\d+)\b")  # a source id, or an issue key (PRJ-12)
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CODE = re.compile(r"`([^`\n]+)`")


def inline(text: str, links: dict[str, str] | None = None) -> str:
    """`links` maps a shown id to its URL (nippo.links.link_map); ids not in it stay plain text."""
    links = links or {}

    def ref(m: re.Match) -> str:
        if m[1]:
            code = f'<code class="src">{m[1]}</code>'
            return anchor(code, links[m[1]]) if m[1] in links else code
        return anchor(m[2], links[m[2]]) if m[2] in links else m[2]

    s = html.escape(text, quote=False)
    s = _TAG.sub(r'<span class="tag">\1</span>', s)
    s = _REF.sub(ref, s)  # one pass, so a URL just inserted is never scanned again
    s = _BOLD.sub(r"<strong>\1</strong>", s)
    return _CODE.sub(r"<code>\1</code>", s)


def render(md: str, section: Callable[[str], str] | None = None, links: dict[str, str] | None = None) -> str:
    """With `section`, each "## heading" and the lists under it go in <section class="sec {section(heading)}">;
    a plain paragraph after them (the closing line of the ja report) ends the section."""
    out: list[str] = []
    open_sec = False
    stack: list[tuple[int, str]] = []  # open lists: (indent, "ol" | "ul")
    para: list[str] = []

    def close_lists(indent: int = -1) -> None:
        while stack and stack[-1][0] > indent:
            out.append(f"</li></{stack.pop()[1]}>")

    def end_sec() -> None:
        nonlocal open_sec
        if open_sec:
            out.append("</section>")
            open_sec = False

    def flush_para() -> None:
        if para:
            end_sec()
            out.append(f"<p>{'<br>'.join(inline(t, links) for t in para)}</p>")
            para.clear()

    for line in md.splitlines():
        if m := _ITEM.match(line):
            flush_para()
            indent, kind, text = len(m[1]), "ol" if m[2][0].isdigit() else "ul", m[3]
            close_lists(indent)
            if stack and stack[-1][0] == indent and stack[-1][1] == kind:
                out.append(f"</li><li>{inline(text, links)}")
            else:
                if stack and stack[-1][0] == indent:  # same depth, other list type
                    out.append(f"</li></{stack.pop()[1]}>")
                stack.append((indent, kind))
                out.append(f"<{kind}><li>{inline(text, links)}")
            continue
        if line.startswith("  ") and stack and line.strip():  # continuation of a list item
            out.append(f"<br>{inline(line.strip(), links)}")
            continue
        close_lists()
        if h := re.match(r"^(#{1,4}) (.*)$", line):
            flush_para()
            n = len(h[1])
            if section and n <= 2:
                end_sec()
            if section and n == 2:
                out.append(f'<section class="sec {html.escape(section(h[2]))}">')
                open_sec = True
            out.append(f"<h{n}>{inline(h[2], links)}</h{n}>")
        elif line.strip():
            para.append(line.strip())
        else:
            flush_para()
    close_lists()
    flush_para()
    end_sec()
    return "\n".join(out)
