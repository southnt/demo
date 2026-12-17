"""Project review (v3): read a whole Backlog project, find overdue / missing fields, talk with the human, draft reminders.

See debate/v3/result.md for the design and nippo/review/graph.py for the graph.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nippo.review.chat import ChatSource
    from nippo.review.send import OpenTools
    from nippo.review.source import OpenReader
    from nippo.review.web import ReviewSite

__all__ = ["make_site"]


def make_site(root: Path, sender: OpenTools | None = None, *, reader: OpenReader | None = None,
              brain: Any = None, chat: Callable[[str], ChatSource] | None = None) -> ReviewSite:
    """Build /review with M-HUB and the configured model. Tests may inject offline dependencies."""
    from nippo import agent
    from nippo.review.brain import ModelBrain
    from nippo.review.chat import chat_for
    from nippo.review.graph import RDeps, build_graph, open_checkpointer
    from nippo.review.ledger import Ledger
    from nippo.review.source import mhub_reader
    from nippo.review.web import ReviewSite

    ledger = Ledger(root / ".checkpoints" / "review_sends.sqlite")
    # Remove synthetic rows left by earlier versions before checking quotas.
    ledger.conn.execute("DELETE FROM sends WHERE run_id='seed'")

    key = os.getenv("MHUB_API_KEY")
    real = reader is None  # tests inject a reader and must not reach M-HUB
    if reader is None:
        reader = mhub_reader(key)
    if brain is None:
        brain = ModelBrain(agent.make_model)
    if chat is None:
        chat = chat_for(key)
    app = build_graph(open_checkpointer(root))

    def make_deps(say: Callable[[str], None]) -> RDeps:
        return RDeps(root, reader, brain, ledger, say=say, chat=chat)

    site = ReviewSite(root, app, make_deps, ledger, sender=sender)
    if key and real:
        threading.Thread(target=_directory, args=(site, key), daemon=True, name="review-dir").start()
    return site


def _directory(site: ReviewSite, key: str) -> None:
    """Fill the project picker and the Backlog link base from M-HUB; on failure the page keeps the typed field."""
    import asyncio
    import logging

    from nippo.links import remember_base
    from nippo.review.source import space_dir

    try:
        projects, base = asyncio.run(space_dir(key))
    except Exception as exc:  # noqa: BLE001  (optional: the review still works by typing the key)
        logging.getLogger("nippo.review").warning("Không lấy được danh sách dự án từ M-HUB: %s", exc)
        return
    site.projects = projects
    remember_base(base)
