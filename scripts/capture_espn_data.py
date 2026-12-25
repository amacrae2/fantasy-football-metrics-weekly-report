"""Save the ESPN API responses the report uses for a league season, anonymized, so they can be replayed offline.

Run from the repository root (inside the Docker container this is /opt/ffmwr):

    python scripts/capture_espn_data.py [--weeks N]

It reads the league ID, season and ESPN cookies from your .env file, fetches the league and the box scores for every
scoring period of the season so far (regular season and playoffs), and writes them to
output/data/espn_capture_<season>.json.gz. The capture does not include your cookies, your league ID, or any manager or
team names: managers, teams, the league name and every ESPN member ID are replaced with placeholders such as
"Manager 1" and "Team 1". NFL player names and stats are kept.
"""

import argparse
import gzip
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse

import requests

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from ffmwr.dao.platforms.espn import LeagueWrapper  # noqa: E402
from ffmwr.utilities.settings import get_app_settings_from_env_file  # noqa: E402

GUID_PATTERN = re.compile(r"\{?[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}?")


class Recorder:
    """Wraps requests.get to keep each ESPN JSON response with the request that produced it."""

    def __init__(self, league_id: str):
        self.league_id = str(league_id)
        self.responses: Dict[str, Dict[str, Any]] = {}
        self._original_get = requests.get

    def __enter__(self):
        requests.get = self._get
        return self

    def __exit__(self, *exc):
        requests.get = self._original_get

    def _get(self, url, params=None, headers=None, **kwargs):
        response = self._original_get(url, params=params, headers=headers, **kwargs)
        try:
            body = response.json()
        except ValueError:
            return response
        if response.ok:
            key = request_key(url, params, headers, self.league_id)
            self.responses[key] = {"status_code": response.status_code, "json": body}
        return response


def request_key(url: str, params: Dict | None, headers: Dict | None, league_id: str) -> str:
    """Identifies a request by its path, query parameters and ESPN filter header, without the league ID."""
    path = urlparse(url).path.replace(f"/leagues/{league_id}", "/leagues/{league_id}")
    return json.dumps(
        {
            "path": path,
            "params": {k: (v if isinstance(v, list) else [v]) for k, v in sorted((params or {}).items())},
            "filter": (headers or {}).get("x-fantasy-filter"),
        },
        sort_keys=True,
    )


class Anonymizer:
    """Replaces manager, team and league names and ESPN member IDs with consistent placeholders.

    Only member, team and league settings objects are renamed, so NFL players who share a name with a manager keep
    their names.
    """

    def __init__(self, league_id: str):
        self.league_id = str(league_id)
        self.guids: Dict[str, str] = {}

    def _guid(self, value: str) -> str:
        normalized = value.strip("{}").upper()
        if normalized not in self.guids:
            self.guids[normalized] = f"00000000-0000-0000-0000-{len(self.guids) + 1:012d}"
        replacement = self.guids[normalized]
        return f"{{{replacement}}}" if value.startswith("{") else replacement

    def scrub(self, value: Any, key: str = None) -> Any:
        if isinstance(value, dict):
            scrubbed = {k: self.scrub(v, k) for k, v in value.items()}
            if "displayName" in scrubbed and isinstance(value.get("id"), str):
                # ESPN member (manager)
                member_number = int(scrubbed["id"].strip("{}").split("-")[-1])
                scrubbed["displayName"] = f"manager{member_number}"
                if "firstName" in scrubbed:
                    scrubbed["firstName"] = "Manager"
                if "lastName" in scrubbed:
                    scrubbed["lastName"] = str(member_number)
                scrubbed.pop("notificationSettings", None)
            elif "abbrev" in scrubbed and ("owners" in scrubbed or "primaryOwner" in scrubbed):
                # ESPN fantasy team (NFL teams also have an abbreviation, but no owners)
                team_id = value["id"]
                for field, placeholder in {
                    "name": f"Team {team_id}",
                    "location": "Team",
                    "nickname": str(team_id),
                    "abbrev": f"T{team_id}",
                    "logo": "",
                }.items():
                    if field in scrubbed:
                        scrubbed[field] = placeholder
                scrubbed.pop("logoType", None)
            elif "scheduleSettings" in scrubbed and "name" in scrubbed:
                # league settings
                scrubbed["name"] = "Test League"
                for division_number, division in enumerate(
                    scrubbed["scheduleSettings"].get("divisions") or [], start=1
                ):
                    division["name"] = f"Division {division_number}"
            return scrubbed
        if isinstance(value, list):
            return [self.scrub(v, key) for v in value]
        if isinstance(value, str):
            if value == self.league_id:
                return "{league_id}"
            return GUID_PATTERN.sub(lambda m: self._guid(m.group(0)), value)
        if key in ("id", "leagueId") and str(value) == self.league_id:
            return 0
        return value


def summarize(league_json: Dict[str, Any], box_scores_by_week: Dict[int, List[Dict[str, Any]]]) -> List[str]:
    settings = league_json.get("settings", {})
    schedule_settings = settings.get("scheduleSettings", {})
    lines = [
        f"season: {league_json.get('seasonId')}",
        f"teams: {len(league_json.get('teams', []))}",
        f"regular season weeks (matchup periods): {schedule_settings.get('matchupPeriodCount')}",
        f"playoff teams: {schedule_settings.get('playoffTeamCount')}",
        f"playoff matchup length (weeks): {schedule_settings.get('playoffMatchupPeriodLength')}",
        f"playoff seeding rule: {schedule_settings.get('playoffSeedingRule')}",
        f"latest scoring period: {league_json.get('status', {}).get('latestScoringPeriod')}",
        f"final scoring period: {league_json.get('status', {}).get('finalScoringPeriod')}",
        f"matchup periods: {json.dumps(schedule_settings.get('matchupPeriods'), sort_keys=True)}",
        "box scores by scoring period (matchup period: playoff tier home vs away):",
    ]
    for week, matchups in sorted(box_scores_by_week.items()):
        descriptions = [
            f"{m.get('matchupPeriodId')}:{m.get('playoffTierType', 'NONE')} "
            f"{m.get('home', {}).get('teamId', 'BYE')} vs {m.get('away', {}).get('teamId', 'BYE')}"
            for m in matchups
        ]
        lines.append(f"  week {week}: {len(matchups)} matchups -> {', '.join(descriptions)}")
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--weeks", type=int, help="last scoring period to capture (default: latest scored week)")
    args = parser.parse_args()

    settings = get_app_settings_from_env_file(root_dir / ".env")
    if settings.platform and settings.platform.lower() != "espn":
        sys.exit(f'Your .env platform is "{settings.platform}", but this script only captures ESPN data.')
    if not settings.league_id or not settings.season:
        sys.exit("Your .env file needs LEAGUE_ID and SEASON set.")

    league_id = str(settings.league_id)
    with Recorder(league_id) as recorder:
        league = LeagueWrapper(
            league_id=int(league_id),
            year=int(settings.season),
            espn_s2=settings.platform_settings.espn_cookie_espn_s2,
            swid=settings.platform_settings.espn_cookie_swid,
        )
        status = league.league_json["status"]
        # the latest scoring period keeps counting NFL weeks after the fantasy season ends
        last_week = args.weeks or min(
            int(status["latestScoringPeriod"]), int(status.get("finalScoringPeriod") or status["latestScoringPeriod"])
        )
        box_scores_by_week = {}
        for week in range(1, last_week + 1):
            print(f"Fetching box scores for week {week}...")
            league.box_scores(week)
            box_scores_by_week[week] = league.box_data_json

    anonymizer = Anonymizer(league_id)
    capture = anonymizer.scrub(
        {
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "season": int(settings.season),
            "weeks": last_week,
            "responses": recorder.responses,
        }
    )
    summary = summarize(anonymizer.scrub(league.league_json), anonymizer.scrub(box_scores_by_week))

    output_dir = root_dir / "output" / "data"
    output_dir.mkdir(parents=True, exist_ok=True)
    capture_path = output_dir / f"espn_capture_{settings.season}.json.gz"
    with gzip.open(capture_path, "wt", encoding="utf-8") as capture_file:
        json.dump(capture, capture_file)
    summary_path = output_dir / f"espn_capture_{settings.season}_summary.txt"
    summary_path.write_text("\n".join(summary) + "\n")

    print("\n".join(summary))
    capture_size_mb = capture_path.stat().st_size / 1e6
    print(f"\nSaved {len(recorder.responses)} ESPN responses ({capture_size_mb:.1f} MB) to {capture_path}")
    print(f"Saved the summary above to {summary_path}")


if __name__ == "__main__":
    main()
