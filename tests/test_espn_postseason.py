import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from ffmwr.calculate.metrics import CalculateMetrics  # noqa: E402
from ffmwr.dao.platforms import espn  # noqa: E402
from ffmwr.models.base.model import BaseLeague  # noqa: E402
from scripts.capture_espn_data import Anonymizer  # noqa: E402

REGULAR_SEASON_WEEKS = 1


def _side(team_id: int, points_by_week: dict, total: float = None) -> dict:
    return {
        "teamId": team_id,
        "totalPoints": sum(points_by_week.values()) if total is None else total,
        "pointsByScoringPeriod": {str(week): points for week, points in points_by_week.items()},
        "rosterForCurrentScoringPeriod": {"entries": []},
    }


def _game(home: dict, away: dict, winner: str, tier: str = "WINNERS_BRACKET") -> dict:
    return {"home": home, "away": away, "winner": winner, "playoffTierType": tier}


class FakeLeagueWrapper:
    """A two team ESPN league with a one-week regular season."""

    def __init__(self, games_by_week: dict, matchup_periods: dict, current_week: int):
        self.games_by_week = games_by_week
        self.current_week = current_week
        self.settings = SimpleNamespace(
            name="Test League",
            team_count=2,
            playoff_team_count=2,
            reg_season_count=REGULAR_SEASON_WEEKS,
            matchup_periods=matchup_periods,
        )
        self.settings_json = {
            "scheduleSettings": {"divisions": [{"id": 0, "name": "Division 1"}]},
            "acquisitionSettings": {"isUsingAcquisitionBudget": False},
            "rosterSettings": {"lineupSlotCounts": {"0": 1}},
            "scoringSettings": {},
        }
        self.league_json = {"status": {"finalScoringPeriod": 3}}
        self.managers_json = {str(n): {"id": str(n), "firstName": "Manager", "lastName": str(n)} for n in [1, 2]}
        self.teams_json = {
            str(n): {
                "transactionCounter": {},
                "primaryOwner": str(n),
                "owners": [str(n)],
                "waiverRank": n,
                "record": {"overall": {}, "division": {}},
            }
            for n in [1, 2]
        }
        self.teams = {
            n: SimpleNamespace(
                team_id=n,
                team_name=f"Team {n}",
                division_id=0,
                scores=[100.0, 100.0, 100.0],
                streak_type="WIN",
                streak_length=1,
                wins=1,
                losses=0,
                points_for=100,
                points_against=100,
                standing=n,
            )
            for n in [1, 2]
        }
        self.box_data_json = None

    def box_scores(self, week: int):
        # like ESPN, later weeks return the current week
        self.box_data_json = self.games_by_week[min(week, self.current_week)]
        box_scores = []
        for game in self.box_data_json:
            box_score = espn.BoxScore(game, {}, {}, week, 2025)
            box_score.home_team = self.teams[box_score.home_team]
            box_score.away_team = self.teams[box_score.away_team]
            box_scores.append(box_score)
        return box_scores


def _map_league(monkeypatch, games_by_week: dict, matchup_periods: dict, current_week: int, week_for_report: int):
    games_by_week = {1: [_game(_side(1, {1: 100.0}), _side(2, {1: 90.0}), "HOME", "NONE")], **games_by_week}
    fake_league = FakeLeagueWrapper(games_by_week, {"1": [1], **matchup_periods}, current_week)
    monkeypatch.setattr(espn, "LeagueWrapper", lambda **_: fake_league)

    platform = espn.ESPNPlatform.__new__(espn.ESPNPlatform)
    platform.settings = SimpleNamespace(
        platform_settings=SimpleNamespace(espn_cookie_espn_s2=None, espn_cookie_swid=None)
    )
    platform.platform = "espn"
    platform.platform_display = "ESPN"
    platform.base_url = ""
    platform.start_week = 1
    platform.current_week = current_week
    platform.position_mapping = platform._get_platform_position_mapping()
    platform.league = BaseLeague(
        None, "espn", "1", 2025, week_for_report, root_dir, Path("/nonexistent"), save_data=False, offline=True
    )
    platform.map_data_to_base()
    return platform.league


def _playoff_result(league: BaseLeague, week: int) -> tuple:
    """Points, opponent points and winning side of the week's only game."""
    row = CalculateMetrics(None, None, None).get_playoff_results_data(league, week)[0]
    return row[3], row[6], row[7]


def _two_week_final(winner: str, points_by_week_1: dict, points_by_week_2: dict) -> dict:
    game = _game(_side(1, points_by_week_1), _side(2, points_by_week_2), winner)
    return {2: [game], 3: [game]}


def test_two_week_final_in_progress_has_no_winner(monkeypatch):
    games = _two_week_final("UNDECIDED", {2: 90.0, 3: 5.0}, {2: 120.0, 3: 0.0})

    league = _map_league(monkeypatch, games, {"2": [2, 3]}, current_week=3, week_for_report=2)

    assert _playoff_result(league, 2) == ("90.00", "120.00", None)


def test_decided_two_week_final(monkeypatch):
    games = _two_week_final("HOME", {2: 90.0, 3: 140.0}, {2: 120.0, 3: 100.0})

    league = _map_league(monkeypatch, games, {"2": [2, 3]}, current_week=3, week_for_report=3)

    # the first week has its own points and no result, the last week has the totals and the winner
    assert _playoff_result(league, 2) == ("90.00", "120.00", None)
    assert _playoff_result(league, 3) == ("230.00", "220.00", "team")
    # weekly metrics use the points and result of each week
    assert league.teams_by_week["3"]["1"].points == 140.0
    results = [
        {team_id: team["result"] for team_id, team in league.get_custom_weekly_matchups(week)[0].items()}
        for week in [2, 3]
    ]
    assert results == [{"1": "L", "2": "W"}, {"1": "W", "2": "L"}]


@pytest.mark.parametrize("winner, winning_side", [("HOME", "team"), ("AWAY", "opponent"), ("TIE", None)])
def test_level_playoff_game_uses_the_espn_winner(monkeypatch, winner, winning_side):
    games = {2: [_game(_side(1, {2: 110.5}), _side(2, {2: 110.5}), winner)]}

    league = _map_league(monkeypatch, games, {"2": [2], "3": [3]}, current_week=2, week_for_report=2)

    assert _playoff_result(league, 2) == ("110.50", "110.50", winning_side)
    results = {team_id: team["result"] for team_id, team in league.get_custom_weekly_matchups(2)[0].items()}
    assert results == {"HOME": {"1": "W", "2": "L"}, "AWAY": {"1": "L", "2": "W"}, "TIE": {"1": "T", "2": "T"}}[winner]


def test_one_week_matchups_use_the_matchup_total(monkeypatch):
    # a commissioner adjustment is only in the total
    games = {1: [_game(_side(1, {1: 100.0}, total=110.0), _side(2, {1: 105.0}), "HOME", "NONE")]}

    league = _map_league(monkeypatch, games, {}, current_week=1, week_for_report=1)

    assert league.teams_by_week["1"]["1"].points == 110.0
    assert league.matchups_by_week["1"][0].winner.team_id == "1"


def test_future_playoff_week_is_rejected(monkeypatch):
    games = {2: [_game(_side(1, {2: 1.0}), _side(2, {2: 2.0}), "UNDECIDED")]}

    with pytest.raises(ValueError, match="Playoff week 3 has not started yet"):
        _map_league(monkeypatch, games, {"2": [2], "3": [3]}, current_week=2, week_for_report=3)


def test_multi_week_points_for_a_week_missing_from_the_weekly_points():
    assert espn.get_multi_week_points({"16": 90.0}, 130.5, [16, 17], 17) == (40.5, 130.5)
    assert espn.get_multi_week_points(None, 80.0, [16, 17], 16) == (80.0, 80.0)


def test_capture_replaces_division_names():
    settings = {"name": "Real", "scheduleSettings": {"divisions": [{"id": 0, "name": "Smith Family"}, {"id": 1}]}}

    scrubbed = Anonymizer("123").scrub({"settings": settings})

    assert "Smith" not in str(scrubbed)
    assert [d["name"] for d in scrubbed["settings"]["scheduleSettings"]["divisions"]] == ["Division 1", "Division 2"]
