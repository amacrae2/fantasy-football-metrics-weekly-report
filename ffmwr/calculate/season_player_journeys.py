from dataclasses import dataclass, field
from typing import Collection, Dict, List, Optional

from ffmwr.models.base.model import BaseLeague, BasePlayer, BaseTeam
from ffmwr.utilities.logger import get_logger

logger = get_logger(__name__, propagate=False)


@dataclass
class PlayerSeasonJourney:
    player_id: str
    full_name: str
    position: str
    headshot_url: Optional[str] = None
    # points and lineup counts while in a starting lineup
    starts: int = 0
    starter_points: float = 0.0
    # team ids in the order in which they first started the player
    started_by_team_ids: List[str] = field(default_factory=list)
    # points and lineup counts while on a bench (including IR)
    times_benched: int = 0
    bench_points: float = 0.0
    bench_points_by_team_id: Dict[str, float] = field(default_factory=dict)

    @property
    def num_managers_started_by(self) -> int:
        return len(self.started_by_team_ids)


@dataclass
class MostTraveledPlayer:
    full_name: str
    position: str
    num_managers: int
    starts: int
    starter_points: float
    managers: List[str]
    headshot_url: Optional[str] = None


@dataclass
class LeftOnBenchPlayer:
    full_name: str
    position: str
    bench_points: float
    times_benched: int
    top_bencher_manager: str
    top_bencher_points: float
    headshot_url: Optional[str] = None


class SeasonPlayerJourneys(object):
    """League-wide season-to-date stats about how players moved through the league's lineups.

    "Most traveled" players are the ones started by the most different managers this season. "Left on the bench"
    players are the ones who scored the most points while sitting on benches (bench and IR slots) across the league.
    """

    def __init__(self, league: BaseLeague, start_week: int, week_for_report: int):
        logger.debug("Initializing season player journeys.")

        self.league: BaseLeague = league
        self.start_week: int = int(start_week)
        self.week_for_report: int = int(week_for_report)
        self.bench_positions: List[str] = league.bench_positions

        self.journeys: Dict[str, PlayerSeasonJourney] = {}
        self.manager_names_by_team_id: Dict[str, str] = {}

        self._calculate()

    def _get_manager_name(self, team_id: str) -> str:
        return self.manager_names_by_team_id.get(team_id) or f"Team {team_id}"

    def _calculate(self) -> None:
        for week in range(self.start_week, self.week_for_report + 1):
            teams_for_week: Dict[str, BaseTeam] = self.league.teams_by_week.get(str(week)) or {}
            for team_id, team in teams_for_week.items():
                team_id = str(team_id)
                # keep the most recent manager name for each team
                manager_name = getattr(team, "manager_str", None) or team.name
                if manager_name:
                    self.manager_names_by_team_id[team_id] = manager_name

                player: BasePlayer
                for player in team.roster:
                    player_key = str(player.player_id) if player.player_id is not None else player.full_name
                    if not player_key:
                        continue

                    journey = self.journeys.get(player_key)
                    if journey is None:
                        journey = PlayerSeasonJourney(
                            player_id=player_key,
                            full_name=player.full_name or "N/A",
                            position=player.primary_position or player.display_position or "N/A",
                            headshot_url=player.headshot_url,
                        )
                        self.journeys[player_key] = journey
                    else:
                        journey.full_name = player.full_name or journey.full_name
                        journey.position = player.primary_position or journey.position
                        journey.headshot_url = player.headshot_url or journey.headshot_url

                    points = float(player.points or 0)
                    if player.selected_position in self.bench_positions:
                        journey.times_benched += 1
                        journey.bench_points += points
                        journey.bench_points_by_team_id[team_id] = (
                            journey.bench_points_by_team_id.get(team_id, 0.0) + points
                        )
                    else:
                        journey.starts += 1
                        journey.starter_points += points
                        if team_id not in journey.started_by_team_ids:
                            journey.started_by_team_ids.append(team_id)

    @staticmethod
    def _position_matches(
        position: str,
        include_positions: Optional[Collection[str]] = None,
        exclude_positions: Optional[Collection[str]] = None,
    ) -> bool:
        if include_positions is not None and position not in include_positions:
            return False
        if exclude_positions is not None and position in exclude_positions:
            return False
        return True

    def get_most_traveled_players(
        self,
        limit: Optional[int] = 10,
        include_positions: Optional[Collection[str]] = None,
        exclude_positions: Optional[Collection[str]] = None,
    ) -> List[MostTraveledPlayer]:
        """Players started by at least two different managers, ranked by the number of managers who started them (then
        by starts and points as a starter), optionally limited to or excluding some positions."""
        traveled = sorted(
            [
                journey
                for journey in self.journeys.values()
                if journey.num_managers_started_by > 1
                and self._position_matches(journey.position, include_positions, exclude_positions)
            ],
            key=lambda x: (-x.num_managers_started_by, -x.starts, -x.starter_points, x.full_name),
        )
        return [
            MostTraveledPlayer(
                full_name=journey.full_name,
                position=journey.position,
                num_managers=journey.num_managers_started_by,
                starts=journey.starts,
                starter_points=round(journey.starter_points, 2),
                managers=[self._get_manager_name(team_id) for team_id in journey.started_by_team_ids],
                headshot_url=journey.headshot_url,
            )
            for journey in traveled[:limit]
        ]

    def get_left_on_bench_players(
        self,
        limit: Optional[int] = 10,
        include_positions: Optional[Collection[str]] = None,
        exclude_positions: Optional[Collection[str]] = None,
    ) -> List[LeftOnBenchPlayer]:
        """Players who scored the most points while on benches across the league, with the manager who benched the
        most of those points, optionally limited to or excluding some positions."""
        benched = sorted(
            [
                journey
                for journey in self.journeys.values()
                if journey.bench_points > 0
                and self._position_matches(journey.position, include_positions, exclude_positions)
            ],
            key=lambda x: (-x.bench_points, -x.times_benched, x.full_name),
        )

        left_on_bench_players = []
        for journey in benched[:limit]:
            top_bencher_team_id, top_bencher_points = max(
                journey.bench_points_by_team_id.items(), key=lambda x: (x[1], x[0])
            )
            left_on_bench_players.append(
                LeftOnBenchPlayer(
                    full_name=journey.full_name,
                    position=journey.position,
                    bench_points=round(journey.bench_points, 2),
                    times_benched=journey.times_benched,
                    top_bencher_manager=self._get_manager_name(top_bencher_team_id),
                    top_bencher_points=round(top_bencher_points, 2),
                    headshot_url=journey.headshot_url,
                )
            )
        return left_on_bench_players
