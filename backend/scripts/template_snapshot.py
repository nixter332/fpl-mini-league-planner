"""Save what the top managers own, start and captain for the latest started gameweek.

Run by a scheduled GitHub Action (.github/workflows/template.yml) every few hours; it does
nothing until a new deadline has passed, then reads the top TOP_N managers' picks at one request
a second (about 17 minutes for 1,000) and writes backend/data/template/gw{N}.json.

Usage (from backend/):  python -m scripts.template_snapshot            # top 1,000
                        python -m scripts.template_snapshot --top 200  # a quick test
"""

import argparse
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.fpl.cache import DiskCache
from app.fpl.client import FPLClient
from app.fpl.gameweeks import latest_started_gameweek
from app.fpl.models import Bootstrap, EntryPicks, LeagueStandings
from app.fpl.template import TEMPLATE_DIR, TOP_N, summarise

OVERALL = 314  # the overall league
PER_PAGE = 50


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top", type=int, default=TOP_N)
    parser.add_argument("--force", action="store_true", help="rebuild even if this GW's file exists")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    with tempfile.TemporaryDirectory() as tmp, FPLClient(DiskCache(Path(tmp))) as client:  # always fresh
        bootstrap = Bootstrap.model_validate(client.bootstrap())
        started = latest_started_gameweek(bootstrap.events, now)
        if started is None:
            print("The season hasn't started.")
            return 0
        path = TEMPLATE_DIR / f"gw{started.id}.json"
        if path.exists() and not args.force:
            print(f"GW{started.id}: already saved")
            return 0
        entries: list[int] = []
        for page in range(1, -(-args.top // PER_PAGE) + 1):
            rows = LeagueStandings.model_validate(client.league_standings(OVERALL, page)).standings.results
            entries += [r.entry for r in rows]
            if not rows:
                break
        entries = entries[: args.top]
        raw = client.many_entry_picks(entries, started.id)  # one request a second
        picks = [EntryPicks.model_validate(v) for v in raw.values() if v is not None]
    summary = summarise(picks, started.id, now.isoformat())
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(summary, sort_keys=True) + "\n", encoding="utf-8")
    print(f"GW{started.id}: {summary['n']} managers, {len(summary['players'])} players saved to {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
