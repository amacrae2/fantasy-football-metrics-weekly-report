import sys
from pathlib import Path

from PIL import Image

root_dir = Path(__file__).parent.parent
sys.path.append(str(root_dir))

from reportlab.lib.units import inch  # noqa: E402

from ffmwr.report.pdf.generator import get_player_thumbnail  # noqa: E402

url = "https://a.espncdn.com/i/headshots/nfl/players/full/12345.png"


def test_thumbnail_from_downloaded_headshot(tmp_path):
    thumbnails_dir = tmp_path / "player_headshots"
    thumbnails_dir.mkdir()
    # a previously downloaded, wide (ESPN-sized) transparent headshot
    Image.new("RGBA", (1040, 760), (255, 0, 0, 128)).save(thumbnails_dir / "12345.png")

    img = get_player_thumbnail(url, tmp_path, 75, 0.2 * inch, 0.2 * inch, "Test Player", offline=True)

    thumbnail_path = thumbnails_dir / "12345_thumb.jpg"
    assert thumbnail_path.exists()
    # cropped to a square and shrunk, and the full-size download is removed
    assert Image.open(thumbnail_path).size == (60, 60)
    assert not (thumbnails_dir / "12345.png").exists()
    assert round(img.drawWidth, 2) == round(img.drawHeight, 2) == round(0.2 * inch, 2)


def test_missing_headshot_offline_uses_placeholder(tmp_path, monkeypatch):
    monkeypatch.chdir(root_dir)  # the placeholder image path is relative to the project root

    img = get_player_thumbnail(url, tmp_path, 75, 0.2 * inch, 0.2 * inch, "Test Player", offline=True)

    assert Path(img.filename).name == "photo-not-available_thumb.jpg"
    assert not (tmp_path / "player_headshots" / "12345_thumb.jpg").exists()


def test_no_headshot_url_is_empty_cell(tmp_path):
    assert get_player_thumbnail(None, tmp_path, 75, 0.2 * inch, 0.2 * inch) == ""
