import sys
from pathlib import Path

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from ffmwr.report.pdf.generator import format_pct_vs_avg  # noqa: E402


def test_above_average_is_positive():
    assert format_pct_vs_avg(15.0, 10.0) == "+50.00%"


def test_below_average_is_negative():
    # previously displayed as "+-7.12%" for a boom player and "--x%" for a bust player above average
    assert format_pct_vs_avg(10.04, 10.81) == "-7.12%"
    assert format_pct_vs_avg(12.0, 10.0) == "+20.00%"


def test_negative_average_keeps_sign():
    assert format_pct_vs_avg(4.0, -2.0) == "+300.00%"
    assert format_pct_vs_avg(-4.0, -2.0) == "-100.00%"


def test_zero_average():
    assert format_pct_vs_avg(5.0, 0) == "+∞%"
    assert format_pct_vs_avg(-1.0, 0) == "-∞%"
    assert format_pct_vs_avg(0, 0) == "+0.00%"
