from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ffmwr.models.base.model import BaseLeague, BasePlayer, BaseTeam
from ffmwr.utilities.logger import get_logger

logger = get_logger(__name__, propagate=False)


@dataclass
class PlayerSeasonContribution:
    player_id: str
    full_name: str
    nfl_team_abbr: Optional[str]
    position: str
    weeks_started: int = 0
    points: float = 0.0
    headshot_url: Optional[str] = None


@dataclass
class PositionSeasonContribution:
    position: str
    players: List[PlayerSeasonContribution] = field(default_factory=list)

    @property
    def total_points(self) -> float:
        return sum(player.points for player in self.players)


class SeasonPlayerContributions(object):
    """Season-to-date points contributed by each player to each team.

    A player's points for a given week are only counted toward a team if that player was in that team's starting
    lineup (i.e. not in a bench/IR slot) for that week. Players who were traded or dropped still keep the points they
    contributed to the team while they were on it.
    """

    def __init__(self, league: BaseLeague, start_week: int, week_for_report: int):
        logger.debug("Initializing season player contributions.")

        self.league: BaseLeague = league
        self.start_week: int = int(start_week)
        self.week_for_report: int = int(week_for_report)
        self.bench_positions: List[str] = league.bench_positions
        self.flex_positions: List[str] = list(league.get_flex_positions_dict().keys())

    def _get_position_order(self) -> List[str]:
        position_order = []
        for position in self.league.roster_positions:
            if (
                position not in self.bench_positions
                and position not in self.flex_positions
                and position not in position_order
            ):
                position_order.append(position)
        return position_order

    def calculate(self) -> Dict[str, List[PositionSeasonContribution]]:
        """Returns a dict keyed by team id (as str) of position contributions, each with its players ranked from most
        to least points contributed."""
        logger.debug("Calculating season player contributions.")

        # team_id -> player_id -> contribution
        contributions_by_team: Dict[str, Dict[str, PlayerSeasonContribution]] = {}

        for week in range(self.start_week, self.week_for_report + 1):
            teams_for_week: Dict[str, BaseTeam] = self.league.teams_by_week.get(str(week)) or {}
            for team_id, team in teams_for_week.items():
                team_contributions = contributions_by_team.setdefault(str(team_id), {})

                player: BasePlayer
                for player in team.roster:
                    if player.selected_position in self.bench_positions:
                        continue

                    player_key = str(player.player_id) if player.player_id is not None else player.full_name
                    contribution = team_contributions.get(player_key)
                    if contribution is None:
                        contribution = PlayerSeasonContribution(
                            player_id=player_key,
                            full_name=player.full_name,
                            nfl_team_abbr=player.nfl_team_abbr,
                            position=player.primary_position or player.display_position or "N/A",
                            headshot_url=player.headshot_url,
                        )
                        team_contributions[player_key] = contribution
                    else:
                        # keep the most recent player info (e.g. if the player changed NFL teams mid-season)
                        contribution.full_name = player.full_name or contribution.full_name
                        contribution.nfl_team_abbr = player.nfl_team_abbr or contribution.nfl_team_abbr
                        contribution.position = player.primary_position or contribution.position
                        contribution.headshot_url = player.headshot_url or contribution.headshot_url

                    contribution.weeks_started += 1
                    contribution.points += float(player.points or 0)

        position_order = self._get_position_order()

        season_contributions: Dict[str, List[PositionSeasonContribution]] = {}
        for team_id, team_contributions in contributions_by_team.items():
            players_by_position: Dict[str, List[PlayerSeasonContribution]] = {}
            for contribution in team_contributions.values():
                contribution.points = round(contribution.points, 2)
                players_by_position.setdefault(contribution.position, []).append(contribution)

            positions = [pos for pos in position_order if pos in players_by_position] + sorted(
                pos for pos in players_by_position if pos not in position_order
            )

            season_contributions[team_id] = [
                PositionSeasonContribution(
                    position=position,
                    players=sorted(
                        players_by_position[position], key=lambda x: (-x.points, -x.weeks_started, x.full_name or "")
                    ),
                )
                for position in positions
            ]

        return season_contributions
