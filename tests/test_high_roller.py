import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from ffmwr.features import high_roller  # noqa: E402
from ffmwr.features.high_roller import HighRollerFeature  # noqa: E402


def _fine_row(name: str, position: str, team: str, violation: str, amount: str, week: str) -> str:
    # mirrors the markup of a row of the Spotrac NFL fines table (https://www.spotrac.com/nfl/fines)
    return f"""
    <tr class="">
      <td class="fines-player sticky left-0 lg-col-player">
        <div class="lg-player">
          <span class="lg-name">
            <a class="link" href="https://www.spotrac.com/nfl/player/_/id/1/test">{name}</a>
            <span class="lg-meta">{week} · {position} · {team}
              <span class="fs-meta-infraction">Fine / {violation}</span>
            </span>
          </span>
        </div>
      </td>
      <td class="fines-position">{position}</td>
      <td class="fines-team"><span class="fines-team-label"><img alt="" src="x.png"/>{team}</span></td>
      <td class="fines-infraction">Fine <span class="text-muted">/ <span class="fs-cat">{violation}</span></span></td>
      <td class="fines-amount highlight lg-col-metric">{amount}</td>
      <td class="fines-week is-sorted">{week}</td>
    </tr>"""


FINES_PAGE = f"""
<html><body><table><thead><tr><th>Player</th></tr></thead><tbody>
{_fine_row("Test Linebacker", "ILB", "BAL", "Unnecessary Roughness", "$25,000", "Week 3")}
{_fine_row("Test Linebacker", "ILB", "BAL", "Impermissible Use of the Helmet", "$50,000", "Week 9")}
{_fine_row("Test Receiver", "WR", "KC", "Celebration", "$14,000", "Preseason")}
</tbody></table></body></html>
"""

BLOCKED_PAGE = "<html><body><h1>Access denied</h1></body></html>"


def _response(text: str, status_code: int = 200) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        content=text.encode(),
        status_code=status_code,
        ok=status_code < 400,
        url="https://www.spotrac.com/nfl/fines/_/year/2026",
    )


def _high_roller(tmp_path: Path) -> HighRollerFeature:
    return HighRollerFeature(2026, 15, tmp_path, refresh=True, save_data=True, offline=False)


def _saved_data_path(tmp_path: Path) -> Path:
    return tmp_path / "week_15" / "feature_data" / "high_roller.json"


def test_parses_fines_table(tmp_path, monkeypatch):
    monkeypatch.setattr(high_roller.requests, "get", lambda *args, **kwargs: _response(FINES_PAGE))

    feature = _high_roller(tmp_path)

    assert not feature.fines_retrieval_failed
    assert feature.get_player_fines_total("Test", "Linebacker", "BAL", "LB") == 75000
    assert feature.get_player_worst_violation("Test", "Linebacker", "BAL", "LB") == "Impermissible Use of the Helmet"
    assert feature.get_player_worst_violation_fine("Test", "Linebacker", "BAL", "LB") == 50000
    assert feature.get_player_fines_total("Test", "Receiver", "KC", "WR") == 14000
    # team D/ST roll-up
    assert feature.feature_data["BAL"]["fines_total"] == 75000
    assert _saved_data_path(tmp_path).is_file()


@pytest.mark.parametrize("status_code", [200, 403, 429])
def test_page_without_fines_table_does_not_fail(tmp_path, monkeypatch, status_code):
    monkeypatch.setattr(high_roller.requests, "get", lambda *args, **kwargs: _response(BLOCKED_PAGE, status_code))

    feature = _high_roller(tmp_path)

    assert feature.fines_retrieval_failed
    assert feature.get_player_fines_total("Test", "Linebacker", "BAL", "LB") == 0
    assert all(team_data["fines_total"] == 0 for team_data in feature.feature_data.values())
    # the empty result is not saved, so the next run tries Spotrac again
    assert not _saved_data_path(tmp_path).exists()


def test_failed_request_does_not_fail(tmp_path, monkeypatch):
    def _raise(*args, **kwargs):
        raise requests.ConnectionError("connection reset")

    monkeypatch.setattr(high_roller.requests, "get", _raise)

    feature = _high_roller(tmp_path)

    assert feature.fines_retrieval_failed
    assert not _saved_data_path(tmp_path).exists()
