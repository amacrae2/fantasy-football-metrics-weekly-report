import sys
from pathlib import Path

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from ffmwr.calculate.metrics import CalculateMetrics  # noqa: E402
from ffmwr.models.base.model import BaseLeague, BaseMatchup, BaseTeam  # noqa: E402

REGULAR_SEASON_WEEKS = 2


def _team(team_id: str, points: float) -> BaseTeam:
    team = BaseTeam()
    team.team_id = team_id
    team.name = f"Team {team_id}"
    team.manager_str = f"Manager {team_id}"
    team.points = points
    return team


def _matchup(week: int, teams, playoff_tier: str = None, complete: bool = True) -> BaseMatchup:
    matchup = BaseMatchup()
    matchup.week = week
    matchup.complete = complete
    matchup.playoff_tier = playoff_tier
    matchup.teams = teams
    if len(teams) == 2:
        matchup.winner, matchup.loser = sorted(teams, key=lambda team: team.points, reverse=True)
    else:
        # bye
        matchup.winner = None
        matchup.loser = None
    return matchup


def _league(week_for_report: int) -> BaseLeague:
    """Four teams, a two-week regular season, then a playoff week with a two team bracket and a consolation game, and
    a championship week in which teams 3 and 4 have no game."""
    league = BaseLeague(
        settings=None,
        platform="test",
        league_id="test",
        season=2025,
        week_for_report=week_for_report,
        root_dir=root_dir,
        data_dir=Path("/nonexistent"),
        save_data=False,
        offline=True,
    )
    league.num_regular_season_weeks = REGULAR_SEASON_WEEKS
    league.start_week = 1

    points_by_week = {
        1: {"1": 100.0, "2": 90.0, "3": 80.0, "4": 70.0},
        2: {"1": 110.0, "2": 60.0, "3": 95.0, "4": 85.0},
        3: {"1": 120.0, "2": 100.0, "3": 70.0, "4": 90.0},
        4: {"1": 105.0, "2": 115.0},
    }
    for week, points_by_team in points_by_week.items():
        league.teams_by_week[str(week)] = {
            team_id: _team(team_id, points) for team_id, points in points_by_team.items()
        }

    teams = league.teams_by_week
    league.matchups_by_week = {
        "1": [_matchup(1, [teams["1"]["1"], teams["1"]["2"]]), _matchup(1, [teams["1"]["3"], teams["1"]["4"]])],
        "2": [_matchup(2, [teams["2"]["1"], teams["2"]["3"]]), _matchup(2, [teams["2"]["2"], teams["2"]["4"]])],
        "3": [
            _matchup(3, [teams["3"]["1"], teams["3"]["2"]], "WINNERS_BRACKET"),
            _matchup(3, [teams["3"]["3"], teams["3"]["4"]], "LOSERS_CONSOLATION_LADDER"),
        ],
        "4": [_matchup(4, [teams["4"]["2"], teams["4"]["1"]], "WINNERS_BRACKET")],
    }
    return league


def _calculate_records_through(league: BaseLeague, last_week: int) -> None:
    # the platform standings seed the first week, as they do in the report
    league.current_standings = list(league.teams_by_week[str(league.start_week)].values())
    for week in range(league.start_week, last_week + 1):
        CalculateMetrics.calculate_records(week, league, league.get_custom_weekly_matchups(week))
        standings_week = REGULAR_SEASON_WEEKS if league.is_postseason_week(week) else week
        league.standings = sorted(
            league.teams_by_week[str(standings_week)].values(),
            key=lambda team: league.records_by_week[str(week)][team.team_id].rank,
        )


def test_is_postseason_week():
    league = _league(week_for_report=3)

    assert not league.is_postseason_week(1)
    assert not league.is_postseason_week(REGULAR_SEASON_WEEKS)
    assert league.is_postseason_week(REGULAR_SEASON_WEEKS + 1)
    assert league.is_postseason_report

    # a league without a known regular season length has no postseason
    league.num_regular_season_weeks = 0
    assert not league.is_postseason_week(17)


def test_postseason_games_do_not_count_toward_records():
    league = _league(week_for_report=4)

    _calculate_records_through(league, 4)

    regular_season_records = league.records_by_week[str(REGULAR_SEASON_WEEKS)]
    for week in [3, 4]:
        postseason_records = league.records_by_week[str(week)]
        # every team keeps a record, including the teams without a game in week 4
        assert set(postseason_records) == {"1", "2", "3", "4"}
        for team_id, record in postseason_records.items():
            assert record.get_record_str() == regular_season_records[team_id].get_record_str()
            assert record.get_points_for() == regular_season_records[team_id].get_points_for()

    assert regular_season_records["1"].get_record_str() == "2-0"
    assert regular_season_records["2"].get_record_str() == "0-2"


def test_custom_weekly_matchups_mark_byes_in_unfinished_weeks():
    league = _league(week_for_report=3)
    bye_team = _team("5", 88.0)
    league.matchups_by_week["3"].append(_matchup(3, [bye_team], "WINNERS_BRACKET", complete=False))

    weekly_matchups = league.get_custom_weekly_matchups(3)

    assert weekly_matchups[-1] == {"5": {"result": "B", "points_for": 88.0, "points_against": 0, "division": False}}


def test_playoff_results_data():
    league = _league(week_for_report=3)
    league.matchups_by_week["3"].insert(0, _matchup(3, [_team("5", 88.0)], "WINNERS_BRACKET"))

    playoff_results = CalculateMetrics(None, None, None).get_playoff_results_data(league, 3)

    assert playoff_results == [
        ["Semifinals", "Team 5", "Manager 5", "88.00", "BYE", "", "", None],
        ["Semifinals", "Team 1", "Manager 1", "120.00", "Team 2", "Manager 2", "100.00", "team"],
        ["Consolation Ladder", "Team 3", "Manager 3", "70.00", "Team 4", "Manager 4", "90.00", "opponent"],
    ]


def test_playoff_results_data_championship_and_undecided_games():
    league = _league(week_for_report=4)
    league.matchups_by_week["4"][0].complete = False

    playoff_results = CalculateMetrics(None, None, None).get_playoff_results_data(league, 4)

    assert playoff_results == [["Championship", "Team 2", "Manager 2", "115.00", "Team 1", "Manager 1", "105.00", None]]


def test_playoff_round_names():
    get_round_name = CalculateMetrics.get_playoff_round_name

    assert get_round_name("WINNERS_BRACKET", 2) == "Championship"
    assert get_round_name("WINNERS_BRACKET", 4) == "Semifinals"
    assert get_round_name("WINNERS_BRACKET", 7) == "Quarterfinals"
    assert get_round_name("WINNERS_BRACKET", 12) == "Round of 12"
    assert get_round_name("WINNERS_CONSOLATION_LADDER", 4) == "Playoff Consolation"
    assert get_round_name("LOSERS_CONSOLATION_LADDER", 6) == "Consolation Ladder"
    assert get_round_name("TOILET_BOWL", 2) == "Toilet Bowl"
    assert get_round_name(None, 2) == "Postseason"


def test_z_scores_skip_teams_without_a_game():
    league = _league(week_for_report=4)
    weekly_teams_results = [league.teams_by_week[str(week)] for week in range(1, 5)]

    z_scores = CalculateMetrics.calculate_z_scores(weekly_teams_results)

    # only the teams with a game in the current week get a z-score
    assert set(z_scores) == {"1", "2"}
    assert all(z_score is not None for z_score in z_scores.values())


def test_luck_is_zero_for_a_team_with_a_bye():
    league = _league(week_for_report=3)
    bye_team = _team("5", 130.0)
    league.teams_by_week["3"]["5"] = bye_team
    league.matchups_by_week["3"].append(_matchup(3, [bye_team], "WINNERS_BRACKET"))

    luck = CalculateMetrics.calculate_luck(3, league, league.get_custom_weekly_matchups(3))

    # the highest score of the week, but a bye is neither a lucky nor an unlucky result
    assert luck["5"]["luck"] == 0
    assert luck["5"]["luck_record"].get_record_str() == "4-0"
    # team 4 beat team 3 with the second lowest score of the week, so it was lucky
    assert luck["4"]["luck"] == 75.0
