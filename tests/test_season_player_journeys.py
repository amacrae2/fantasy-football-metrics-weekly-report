import sys
from pathlib import Path

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from ffmwr.calculate.season_player_journeys import SeasonPlayerJourneys  # noqa: E402
from ffmwr.models.base.model import BaseLeague, BasePlayer, BaseTeam  # noqa: E402


def _player(player_id: str, position: str, selected_position: str, points: float) -> BasePlayer:
    player = BasePlayer()
    player.player_id = player_id
    player.full_name = player_id.title()
    player.primary_position = position
    player.selected_position = selected_position
    player.points = points
    return player


def _team(team_id: str, manager: str, roster) -> BaseTeam:
    team = BaseTeam()
    team.team_id = team_id
    team.name = f"{manager}'s Team"
    team.manager_str = manager
    team.roster = roster
    return team


def _league() -> BaseLeague:
    league = BaseLeague(
        settings=None,
        platform="test",
        league_id="test",
        season=2026,
        week_for_report=3,
        root_dir=root_dir,
        data_dir=Path("/nonexistent"),
        save_data=False,
        offline=True,
    )
    league.bench_positions = ["BN", "IR"]

    # "journeyman" is started by Alice, then Bob, then Cara; "nomad" is started by Bob then Alice, and is benched by
    # Cara in week 3; "stud" is only ever started by Alice; "sleeper" sits on benches and scores a lot
    league.teams_by_week = {
        "1": {
            "1": _team(
                "1",
                "Alice",
                [
                    _player("journeyman", "WR", "WR", 10.0),
                    _player("stud", "RB", "RB", 30.0),
                    _player("sleeper", "TE", "BN", 20.0),
                ],
            ),
            "2": _team("2", "Bob", [_player("nomad", "QB", "QB", 15.0)]),
            "3": _team("3", "Cara", []),
        },
        "2": {
            "1": _team(
                "1",
                "Alice",
                [
                    _player("stud", "RB", "RB", 25.0),
                    _player("nomad", "QB", "QB", 12.0),
                    _player("sleeper", "TE", "IR", 5.0),
                ],
            ),
            "2": _team("2", "Bob", [_player("journeyman", "WR", "FLEX", 8.0)]),
            "3": _team("3", "Cara", []),
        },
        "3": {
            "1": _team("1", "Alice", [_player("stud", "RB", "RB", 20.0)]),
            "2": _team("2", "Bob", [_player("sleeper", "TE", "BN", 9.0)]),
            "3": _team(
                "3",
                "Cara",
                [_player("journeyman", "WR", "WR", 6.0), _player("nomad", "QB", "BN", 30.0)],
            ),
        },
    }
    return league


def test_most_traveled_players():
    journeys = SeasonPlayerJourneys(_league(), start_week=1, week_for_report=3)
    traveled = journeys.get_most_traveled_players()

    # "stud" (one manager) and "sleeper" (never started) are excluded
    assert [(p.full_name, p.num_managers, p.starts, p.starter_points, p.managers) for p in traveled] == [
        ("Journeyman", 3, 3, 24.0, ["Alice", "Bob", "Cara"]),
        # benched week 3 by Cara does not count as a start
        ("Nomad", 2, 2, 27.0, ["Bob", "Alice"]),
    ]


def test_left_on_the_bench():
    journeys = SeasonPlayerJourneys(_league(), start_week=1, week_for_report=3)
    benched = journeys.get_left_on_bench_players()

    assert [
        (p.full_name, p.bench_points, p.times_benched, p.top_bencher_manager, p.top_bencher_points) for p in benched
    ] == [
        # 20 (Alice BN) + 5 (Alice IR) + 9 (Bob BN)
        ("Sleeper", 34.0, 3, "Alice", 25.0),
        ("Nomad", 30.0, 1, "Cara", 30.0),
    ]


def test_week_range_and_limit():
    journeys = SeasonPlayerJourneys(_league(), start_week=1, week_for_report=1)
    assert journeys.get_most_traveled_players() == []
    assert [p.full_name for p in journeys.get_left_on_bench_players(limit=1)] == ["Sleeper"]


def test_position_filters():
    journeys = SeasonPlayerJourneys(_league(), start_week=1, week_for_report=3)

    assert [p.full_name for p in journeys.get_most_traveled_players(exclude_positions=["QB"])] == ["Journeyman"]
    assert [p.full_name for p in journeys.get_most_traveled_players(include_positions=["QB"])] == ["Nomad"]
    assert journeys.get_most_traveled_players(include_positions=["K", "D/ST"]) == []

    assert [p.full_name for p in journeys.get_left_on_bench_players(exclude_positions=["QB"])] == ["Sleeper"]
    assert [p.full_name for p in journeys.get_left_on_bench_players(include_positions=["QB"])] == ["Nomad"]
