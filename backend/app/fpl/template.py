"""The "template": what the top managers in the overall league own, start and captain.

A scheduled GitHub Action (.github/workflows/template.yml, scripts/template_snapshot.py) reads
the top TOP_N managers' picks once per gameweek, after the deadline, and commits a small summary
to backend/data/template/gw{N}.json. The app only reads those files, so no request handler
fetches hundreds of squads (CLAUDE.md rule 4).
"""

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.fpl.models import EntryPicks

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "data" / "template"
TOP_N = 1000  # managers at the top of the overall league
MIN_SHARE = 0.005  # players fewer than this share own are left out of the file


def summarise(picks: Iterable[EntryPicks], gw: int, captured_at: str) -> dict[str, Any]:
    """Share of managers who own (have in their 15), start and captain each player."""
    own: dict[int, int] = {}
    start: dict[int, int] = {}
    cap: dict[int, int] = {}
    n = 0
    for entry in picks:
        n += 1
        for p in entry.picks:
            own[p.element] = own.get(p.element, 0) + 1
            if p.multiplier > 0:
                start[p.element] = start.get(p.element, 0) + 1
            if p.is_captain:
                cap[p.element] = cap.get(p.element, 0) + 1
    if n == 0:
        raise ValueError("No squads to summarise.")
    share = lambda d, e: round(d.get(e, 0) / n, 3)
    players = {str(e): [share(own, e), share(start, e), share(cap, e)] for e in sorted(own) if own[e] / n >= MIN_SHARE}
    return {"gw": gw, "source": f"top {n} of the overall league", "n": n, "captured_at": captured_at, "players": players}


def load_latest(max_gw: int, folder: Path = TEMPLATE_DIR) -> dict[str, Any] | None:
    """The newest summary for a gameweek up to `max_gw` (the latest started one), or None."""
    best: tuple[int, Path] | None = None
    for path in folder.glob("gw*.json"):
        m = re.fullmatch(r"gw(\d+)\.json", path.name)
        if m and int(m.group(1)) <= max_gw and (best is None or int(m.group(1)) > best[0]):
            best = (int(m.group(1)), path)
    if best is None:
        return None
    try:
        return json.loads(best[1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def owned_shares(summary: dict[str, Any] | None) -> dict[int, float]:
    """element -> share of the top managers who own him, from a summary (empty if None or {})."""
    return {int(k): v[0] for k, v in (summary or {}).get("players", {}).items()}
