"""Compact projection of the compiled graph. Fall back to Mermaid if the topology changes."""
from collections import Counter
from html import escape
from itertools import pairwise
from typing import Any

from nippo.review.graph import EDGE_LABELS


def role(name: str, event: dict) -> str:
    if name in {"review", "confirm"}:
        return "human"
    if name in {"apply_change", "record"}:
        return "write"
    if event.get("schema"):
        return "agent"
    if name in {"brief", "understand", "answer"} and not event:
        return "unknown"
    return "code"


# Fixed routing keeps the nodes in place between HTTP requests, including after a fork.
POSITIONS = {
    "scope": (76, 58), "fetch": (193, 58), "compare": (310, 58), "scan": (428, 58), "brief": (590, 58),
    "review": (428, 174), "understand": (255, 174), "answer": (94, 174),
    "confirm": (255, 280), "apply_change": (255, 358), "validate": (590, 174), "record": (590, 280),
}
# SVG route and optional edge label position.
LINKS = {
    ("scope", "fetch"): ("M123 58H142", None),
    ("fetch", "compare"): ("M240 58H259", None),
    ("compare", "scan"): ("M357 58H367", None),
    ("scan", "brief"): ("M485 58H529", (509, 28)),
    ("scan", "review"): ("M428 78V150", (478, 94)),
    ("brief", "review"): ("M590 78V103Q590 112 581 112H474Q465 112 465 121V150", None),
    ("review", "answer"): ("M410 154V140Q410 131 401 131H124Q115 131 115 140V150", (249, 141)),
    ("review", "understand"): ("M371 174H316", (341, 161)),
    ("understand", "answer"): ("M198 174H155", (175, 161)),
    ("answer", "review"): ("M94 154V121Q94 112 103 112H382Q391 112 391 121V150", (239, 99)),
    ("understand", "confirm"): ("M255 194V256", (255, 227)),
    ("confirm", "review"): ("M312 280H382Q391 280 391 271V198", (351, 268)),
    ("confirm", "apply_change"): ("M255 300V334", (255, 318)),
    ("apply_change", "scan"): ("M191 358H24Q15 358 15 349V22Q15 13 24 13H419Q428 13 428 22V34", None),
    ("review", "validate"): ("M485 174H529", (507, 161)),
    ("validate", "record"): ("M590 194V256", (590, 227)),
    ("validate", "review"): ("M555 194V214Q555 223 546 223H475Q466 223 466 214V198", (510, 240)),
    ("record", "review"): ("M533 280H437Q428 280 428 271V198", (480, 295)),
}


def diagram(app: Any, ran: Counter, nxt: tuple, path: list[tuple[str, str]], latest: dict | None = None) -> str:
    graph = app.get_graph()
    edges = {(e.source, e.target): e for e in graph.edges
             if e.source != "__start__" and e.target != "__end__"}
    if edges.keys() != LINKS.keys() or set(graph.nodes) - {"__start__", "__end__"} != POSITIONS.keys():
        return ""
    names = [n for n, _ in path]
    selected = set(pairwise(names))
    parts = ['<pre class="diagram"><svg viewBox="0 0 672 390" role="group" aria-label="Luồng Project review">',
             '<defs><marker id="arr" markerWidth="6" markerHeight="6" refX="5" refY="3" orient="auto">'
             '<path d="M0 0L6 3L0 6Z" fill="context-stroke"/></marker></defs>']
    for pair, (route, xy) in LINKS.items():
        active = " active" if pair in selected else ""
        dashed = " conditional" if edges[pair].conditional else ""
        parts.append(f'<path class="edge{active}{dashed}" d="{route}" marker-end="url(#arr)"/>')
        if xy:
            label = EDGE_LABELS[pair]
            parts.append(f'<text class="edge-label" x="{xy[0]}" y="{xy[1] + 4}">{escape(label)}</text>')
    for name, (x, y) in POSITIONS.items():
        cls = "here" if name in nxt else "path" if name in names else "ran" if ran[name] else ""
        event = (latest or {}).get(name, {})
        actor = role(name, event)
        width = 94 if name in {"scope", "fetch", "compare"} else 128 if name == "apply_change" else 114
        parts.append(f'<g class="node {cls}" data-actor="{actor}" id="flowchart-{name}-0" transform="translate({x} {y})">'
                     f'<rect x="{-width // 2}" y="-20" width="{width}" height="40" rx="9"/>'
                     f'<text y="5">{name}</text>')
        parts.append('<text class="pause" x="-45" y="-15">⏸</text>')
        if ran[name] > 1:
            parts.append(f'<text class="repeat" x="46" y="-15">×{ran[name]}</text>')
        parts.append("</g>")
    return "".join(parts) + "</svg></pre>"
