import sys
from pathlib import Path

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from ffmwr.calculate.season_player_contributions import SeasonPlayerContributions  # noqa: E402
from ffmwr.models.base.model import BaseLeague, BasePlayer, BaseTeam  # noqa: E402


def _player(player_id: str, name: str, position: str, selected_position: str, points: float) -> BasePlayer:
    player = BasePlayer()
    player.player_id = player_id
    player.full_name = name
    player.primary_position = position
    player.selected_position = selected_position
    player.points = points
    return player


def _team(team_id: str, roster) -> BaseTeam:
    team = BaseTeam()
    team.team_id = team_id
    team.roster = roster
    return team


def _league() -> BaseLeague:
    league = BaseLeague(
        settings=None,
        platform="test",
        league_id="test",
        season=2025,
        week_for_report=3,
        root_dir=root_dir,
        data_dir=Path("/nonexistent"),
        save_data=False,
        offline=True,
    )
    league.roster_positions = ["QB", "RB", "RB", "WR", "WR", "FLEX", "BN", "BN", "IR"]
    league.bench_positions = ["BN", "IR"]
    league.flex_positions_rb_te_wr = ["RB", "TE", "WR"]

    league.teams_by_week = {
        "1": {
            "1": _team(
                "1",
                [
                    _player("qb1", "QB One", "QB", "QB", 20.0),
                    _player("rb1", "RB One", "RB", "RB", 10.0),
                    _player("rb2", "RB Two", "RB", "BN", 30.0),  # benched: should not count
                    _player("wr1", "WR One", "WR", "FLEX", 12.5),  # flex start counts at primary position
                ],
            ),
            "2": _team("2", [_player("qb2", "QB Two", "QB", "QB", 15.0)]),
        },
        "2": {
            "1": _team(
                "1",
                [
                    _player("qb1", "QB One", "QB", "QB", 18.0),
                    _player("rb1", "RB One", "RB", "BN", 25.0),  # benched: should not count
                    _player("rb2", "RB Two", "RB", "RB", 22.0),
                    _player("wr1", "WR One", "WR", "WR", 7.5),
                ],
            ),
            # qb1 traded to team 2 for week 3, but team 1 keeps its weeks 1-2 contributions
            "2": _team("2", [_player("qb2", "QB Two", "QB", "QB", 9.0)]),
        },
        "3": {
            "1": _team("1", [_player("qb3", "QB Three", "QB", "QB", 5.0)]),
            "2": _team("2", [_player("qb1", "QB One", "QB", "QB", 40.0)]),
        },
    }
    return league


def test_season_player_contributions():
    contributions = SeasonPlayerContributions(_league(), start_week=1, week_for_report=3).calculate()

    team_1 = {pos.position: pos for pos in contributions["1"]}
    # positions follow league roster order with flex/bench slots excluded
    assert [pos.position for pos in contributions["1"]] == ["QB", "RB", "WR"]

    assert [(p.player_id, p.weeks_started, p.points) for p in team_1["QB"].players] == [
        ("qb1", 2, 38.0),
        ("qb3", 1, 5.0),
    ]
    assert team_1["QB"].total_points == 43.0

    # rb2 outscored rb1 only counting starts (22 vs 10), even though rb1 scored more in total
    assert [(p.player_id, p.weeks_started, p.points) for p in team_1["RB"].players] == [
        ("rb2", 1, 22.0),
        ("rb1", 1, 10.0),
    ]
    assert [(p.player_id, p.weeks_started, p.points) for p in team_1["WR"].players] == [("wr1", 2, 20.0)]

    team_2_qbs = [(p.player_id, p.weeks_started, p.points) for p in contributions["2"][0].players]
    assert team_2_qbs == [("qb1", 1, 40.0), ("qb2", 2, 24.0)]


def test_season_player_contributions_respects_week_range():
    contributions = SeasonPlayerContributions(_league(), start_week=1, week_for_report=2).calculate()
    team_1_qbs = [(p.player_id, p.points) for p in contributions["1"][0].players]
    assert team_1_qbs == [("qb1", 38.0)]
