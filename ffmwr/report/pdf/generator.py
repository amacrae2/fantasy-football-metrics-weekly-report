__author__ = "Wren J. R. (uberfastman)"
__email__ = "uberfastman@uberfastman.dev"

import json
import logging
import os
import sys
import urllib.request
from copy import deepcopy
from pathlib import Path
from random import choice
from typing import Any, Dict, List, Literal, Optional, Set, Tuple, Union
from urllib.error import URLError

from PIL import Image, ImageFile
from reportlab.graphics.shapes import Drawing, Line
from reportlab.lib import colors, styles
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import LETTER, portrait
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from reportlab.platypus.flowables import Image as ReportLabImage, KeepTogether

from ffmwr.calculate.season_player_contributions import PositionSeasonContribution
from ffmwr.models.base.model import BaseLeague, BasePlayer, BaseTeam
from ffmwr.report.data import ReportData
from ffmwr.report.pdf.charts.bar import HorizontalBarChart3DGenerator
from ffmwr.report.pdf.charts.line import LineChartGenerator
from ffmwr.report.pdf.charts.pie import BreakdownPieDrawing
from ffmwr.utilities.logger import get_logger
from ffmwr.utilities.settings import AppSettings
from ffmwr.utilities.utils import truncate_cell_for_display
from resources.documentation import descriptions

logger = get_logger(__name__, propagate=False)

# suppress verbose PIL debug logging
logging.getLogger("PIL.PngImagePlugin").setLevel(level=logging.INFO)


def get_player_image(
    url: str,
    data_dir: Path,
    week: int,
    image_quality: int,
    width: float = 1.0 * inch,
    player_name: str = None,
    offline: bool = False,
):
    headshots_dir = Path(data_dir) / f"week_{week}" / "player_headshots"

    if not Path(headshots_dir).exists():
        os.makedirs(headshots_dir)

    if url:
        img_name = url.split("/")[-1]
        local_img_path = Path(headshots_dir) / img_name
        local_img_jpg_path = Path(headshots_dir) / f"{img_name.split('.')[0]}.jpg"

        if not Path(local_img_jpg_path).exists():
            if not Path(local_img_path).exists():
                if not offline:
                    logger.debug(f'Retrieving player headshot for "{player_name}"')
                    try:
                        urllib.request.urlretrieve(url, local_img_path)
                    except URLError:
                        logger.error(
                            f"Unable to retrieve player "
                            f"headshot{f' for player {player_name}' if player_name else ''} at url {url}"
                        )
                        local_img_path = Path("resources") / "images" / "photo-not-available.png"
                else:
                    logger.error(
                        f"FILE {local_img_jpg_path} DOES NOT EXIST. CANNOT LOAD DATA LOCALLY WITHOUT HAVING PREVIOUSLY "
                        f"SAVED DATA!"
                    )
                    sys.exit(1)

            img = Image.open(local_img_path)
            if img.mode != "RGBA":
                img = img.convert("RGBA")

            # Create a white rgba background
            background = Image.new("RGB", img.size, "WHITE")
            background.paste(img, (0, 0), img)
            img = background
            img = img.convert("RGB")
            local_img_path = local_img_jpg_path
            img.save(local_img_path, quality=image_quality, optimize=True)
        else:
            local_img_path = local_img_jpg_path

    else:
        logger.error(f"No available URL for player{f' {player_name}' if player_name else ''}.")
        img_name = "photo-not-available.png"
        local_img_path = Path("resources") / "images" / img_name

    img_reader = ImageReader(local_img_path)
    iw, ih = img_reader.getSize()
    aspect = ih / float(iw)

    ImageFile.LOAD_TRUNCATED_IMAGES = True

    scaled_img = ReportLabImage(local_img_path, width=width, height=(width * aspect))

    return scaled_img


# headshot urls that could not be retrieved during this run, so each one is only tried once
_failed_player_thumbnail_urls: Set[str] = set()


def get_player_thumbnail(
    url: Optional[str],
    data_dir: Path,
    image_quality: int,
    max_width: float,
    max_height: float,
    player_name: str = None,
    offline: bool = False,
) -> Union[ReportLabImage, str]:
    """Get a small player headshot to show next to a player's name in a table. Thumbnails are cached for the whole
    season (headshots rarely change), so each player's image is downloaded at most once per season. If a headshot is
    not available, the "photo not available" placeholder is used, and if a player has no headshot url, an empty cell
    is returned. Unlike get_player_image, a missing headshot never stops the report, even when running offline."""
    if not url:
        return ""

    thumbnails_dir = Path(data_dir) / "player_headshots"
    thumbnails_dir.mkdir(parents=True, exist_ok=True)

    # thumbnails are stored at 300 dpi of their largest display size so they stay sharp in print
    thumbnail_size_px = int(max(max_width, max_height) / inch * 300)

    img_name = url.split("/")[-1]
    thumbnail_path = thumbnails_dir / f"{img_name.split('.')[0]}_thumb.jpg"

    if not thumbnail_path.exists():
        source_path = thumbnails_dir / img_name
        try:
            if not source_path.exists():
                if offline or url in _failed_player_thumbnail_urls:
                    raise FileNotFoundError(f"No saved headshot at {source_path}.")
                logger.debug(f'Retrieving player headshot thumbnail for "{player_name}"')
                urllib.request.urlretrieve(url, source_path)

            _save_thumbnail(source_path, thumbnail_path, thumbnail_size_px, image_quality)
            # the full-size download is only needed to create the thumbnail
            source_path.unlink(missing_ok=True)
        except Exception as e:
            if url not in _failed_player_thumbnail_urls:
                logger.warning(
                    f"Unable to get player headshot thumbnail{f' for {player_name}' if player_name else ''} "
                    f"from {url}: {e}"
                )
            _failed_player_thumbnail_urls.add(url)
            thumbnail_path = thumbnails_dir / "photo-not-available_thumb.jpg"
            if not thumbnail_path.exists():
                _save_thumbnail(
                    Path("resources") / "images" / "photo-not-available.png",
                    thumbnail_path,
                    thumbnail_size_px,
                    image_quality,
                )

    img_width, img_height = ImageReader(thumbnail_path).getSize()
    scale = min(max_width / img_width, max_height / img_height)

    return ReportLabImage(thumbnail_path, width=img_width * scale, height=img_height * scale)


def _save_thumbnail(source_path: Path, thumbnail_path: Path, size_px: int, image_quality: int) -> None:
    img = Image.open(source_path)
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    # flatten any transparency onto a white background
    background = Image.new("RGB", img.size, "WHITE")
    background.paste(img, (0, 0), img)
    # crop to a square so the player's face fills the small thumbnail: centered horizontally for wide headshots (e.g.
    # ESPN), and from the top for tall ones (e.g. Yahoo)
    width, height = background.size
    side = min(width, height)
    left = (width - side) // 2
    background = background.crop((left, 0, left + side, side))
    background.thumbnail((size_px, size_px))
    background.save(thumbnail_path, quality=image_quality, optimize=True)


def format_pct_vs_avg(points: float, average_points: float) -> str:
    """Format how far points are above (+) or below (-) a season average as a signed percentage, e.g. "+12.50%" or
    "-7.12%". The percentage is relative to the size of the average, so it keeps the right sign when the average is
    negative."""
    if average_points == 0:
        if points > 0:
            return "+∞%"
        elif points < 0:
            return "-∞%"
        return "+0.00%"

    return f"{(points - average_points) / abs(average_points) * 100:+.2f}%"


# noinspection PyPep8Naming,PyUnresolvedReferences
class HyperlinkedImage(ReportLabImage, object):
    """Class written by Dennis Golomazov on stackoverflow here: https://stackoverflow.com/a/39134216
    Adopted from https://stackoverflow.com/a/26294527/304209.
    """

    def __init__(
        self,
        file_path: Path,
        hyperlink: str = None,
        width: float = None,
        height: float = None,
        kind: str = "direct",
        mask: str = "auto",
        lazy: int = 1,
        hAlign: Literal["LEFT", "CENTER", "CENTRE", "RIGHT", 0, 1, 2] = "CENTER",
    ):
        """The only variable added to __init__() is hyperlink.

        It defaults to None for the if statement used later.
        """
        super(HyperlinkedImage, self).__init__(file_path, width, height, kind, mask, lazy, hAlign=hAlign)
        self.hyperlink = hyperlink

    def drawOn(self, canvas: Canvas, x: int, y: int, _sW: int = 0):
        if self.hyperlink:  # If a hyperlink is given, create a canvas.linkURL()
            # This is basically adjusting the x coordinate according to the alignment
            # given to the flowable (RIGHT, LEFT, CENTER)
            x1 = self._hAlignAdjust(x, _sW)
            y1 = y
            x2 = x1 + self._width
            y2 = y1 + self._height
            canvas.linkURL(url=self.hyperlink, rect=(x1, y1, x2, y2), thickness=0, relative=1)
        # noinspection PyArgumentList
        super(HyperlinkedImage, self).drawOn(canvas, x, y, _sW)


# noinspection PyTypeChecker
class PdfGenerator(object):
    # noinspection SpellCheckingInspection
    def __init__(
        self,
        settings: AppSettings,
        season: int,
        league: BaseLeague,
        playoff_prob_sims: int,
        report_title_text: str,
        report_footer_text: str,
        report_data: ReportData,
    ):
        logger.debug("Instantiating PDF generator.")

        # report settings
        self.settings = settings
        self.season = season
        self.league_id = league.league_id
        self.playoff_slots = int(league.num_playoff_slots)
        self.has_divisions = league.has_divisions
        self.num_regular_season_weeks = int(league.num_regular_season_weeks)
        self.week_for_report = league.week_for_report
        self.is_postseason_report = league.is_postseason_report
        self.data_dir = league.data_dir
        self.break_ties = report_data.break_ties
        self.playoff_prob_sims = playoff_prob_sims
        self.num_coaching_efficiency_dqs = report_data.num_coaching_efficiency_dqs

        # table column widths
        self.widths_04_cols_no_1 = [
            1.00 * inch,  # Place/Rank
            2.50 * inch,  # Team
            2.50 * inch,  # Manager
            1.75 * inch,  # Column 4
        ]  # 7.75 inches

        self.widths_04_cols_no_2 = [
            0.45 * inch,  # Place
            2.30 * inch,  # Team
            1.75 * inch,  # Manager
            3.25 * inch,  # Column 4
        ]  # 7.75 inches

        self.widths_05_cols_no_1 = [
            0.45 * inch,  # Place
            1.95 * inch,  # Team
            1.85 * inch,  # Manager
            1.75 * inch,  # Metric
            1.75 * inch,  # Average
        ]  # 7.75 inches

        self.widths_06_cols_no_1 = [
            0.45 * inch,  # Place
            1.95 * inch,  # Team
            1.85 * inch,  # Manager
            1.00 * inch,  # Column 4
            1.50 * inch,  # Column 5
            1.00 * inch,  # Column 6
        ]  # 7.75 inches

        self.widths_06_cols_no_2 = [
            0.45 * inch,  # Place
            1.95 * inch,  # Team
            1.35 * inch,  # Manager
            1.00 * inch,  # Column 4
            2.00 * inch,  # Column 5
            1.00 * inch,  # Column 6
        ]  # 7.75 inches

        self.widths_06_cols_no_3 = [
            0.45 * inch,  # Place
            1.95 * inch,  # Team
            1.85 * inch,  # Manager
            0.60 * inch,  # Column 4
            1.45 * inch,  # Column 5
            1.45 * inch,  # Column 6
        ]  # 7.75 inches

        self.widths_06_cols_no_4 = [
            0.45 * inch,  # Place
            1.75 * inch,  # Team
            1.50 * inch,  # Manager
            1.00 * inch,  # Column 4
            2.25 * inch,  # Column 5
            0.80 * inch,  # Column 6
        ]  # 7.75 inches

        self.widths_07_cols_no_1 = [
            0.45 * inch,  # Place
            1.80 * inch,  # Team
            1.50 * inch,  # Manager
            0.75 * inch,  # Column 4
            1.50 * inch,  # Column 5
            0.75 * inch,  # Column 6
            1.00 * inch,  # Column 7
        ]  # 7.75 inches

        self.widths_07_cols_no_2 = [
            0.45 * inch,  # Place
            1.80 * inch,  # Team
            1.50 * inch,  # Manager
            1.10 * inch,  # Column 4
            1.00 * inch,  # Column 5
            1.05 * inch,  # Column 6
            0.85 * inch,  # Column 7
        ]  # 7.75 inches

        self.widths_10_cols_no_1 = [
            0.45 * inch,  # Place
            1.80 * inch,  # Team
            1.10 * inch,  # Manager
            1.00 * inch,  # Record
            0.80 * inch,  # Points For
            1.05 * inch,  # Points Against
            0.50 * inch,  # Streak
            0.50 * inch,  # Waiver
            0.50 * inch,  # Moves
            0.50 * inch,  # Trades
        ]  # 8.20 inches

        self.widths_11_cols_no_1 = [
            0.40 * inch,  # Place
            1.65 * inch,  # Team
            0.80 * inch,  # Manager
            0.85 * inch,  # Record
            0.85 * inch,  # Division Record
            0.80 * inch,  # Points For
            0.90 * inch,  # Points Against
            0.45 * inch,  # Streak
            0.50 * inch,  # Waiver
            0.50 * inch,  # Moves
            0.50 * inch,  # Trades
        ]  # 8.20 inches

        self.widths_11_cols_no_2 = [
            0.40 * inch,  # Place
            1.65 * inch,  # Team
            0.90 * inch,  # Manager
            1.00 * inch,  # Record
            0.80 * inch,  # Points For
            1.05 * inch,  # Points Against
            0.45 * inch,  # Streak
            0.50 * inch,  # Waiver
            0.45 * inch,  # FAAB
            0.50 * inch,  # Moves
            0.50 * inch,  # Trades
        ]  # 8.20 inches

        self.widths_12_cols_no_1 = [
            0.40 * inch,  # Place
            1.55 * inch,  # Team
            0.85 * inch,  # Manager
            0.85 * inch,  # Record
            0.85 * inch,  # Division Record
            0.65 * inch,  # Points For
            0.65 * inch,  # Points Against
            0.45 * inch,  # Streak
            0.50 * inch,  # Waiver
            0.45 * inch,  # FAAB
            0.50 * inch,  # Moves
            0.50 * inch,  # Trades
        ]  # 8.20 inches

        if self.playoff_slots > 0:
            self.widths_n_cols_no_1 = [
                1.55 * inch,  # Team
                1.00 * inch,  # Manager
                0.95 * inch,  # Record
                0.65 * inch,  # Points For
                0.65 * inch,  # Points Against
            ] + [
                round(3.4 / self.playoff_slots, 2) * inch  # Finishing Positions
            ] * self.playoff_slots  # 8.20 inches

        self.line_separator = Drawing(100, 1)
        self.line_separator.add(Line(0, -65, 550, -65, strokeColor=colors.black, strokeWidth=1))
        self.spacer_twentieth_inch = Spacer(1, 0.05 * inch)
        self.spacer_tenth_inch = Spacer(1, 0.10 * inch)
        self.spacer_quarter_inch = Spacer(1, 0.25 * inch)
        self.spacer_half_inch = Spacer(1, 0.50 * inch)
        self.spacer_three_inch = Spacer(1, 3.00 * inch)
        self.spacer_five_inch = Spacer(1, 5.00 * inch)

        # set text styles
        self.font_size = settings.report_settings.font_size
        font_key = settings.report_settings.font
        supported_fonts_list = settings.report_settings.supported_fonts_list
        if font_key not in supported_fonts_list:
            logger.warning(
                f"The {font_key} font is not supported at this time. Report formatting has defaulted to Helvetica. "
                f"Please try again with one of the following supported font keys: {supported_fonts_list}"
            )
        font_dict = {
            "helvetica": 1,
            "times": 2,
            "symbola": 3,
            "opensansemoji": 4,
            "sketchcollege": 5,
            "leaguegothic": 6,
        }
        if font_key in font_dict.keys():
            which_font = font_dict[font_key]
        else:
            which_font = 0
        use_custom_font = False if which_font < 3 else True

        if which_font == 1:
            self.font = "Helvetica"
            self.font_bold = "Helvetica-Bold"
            self.font_italic = "Helvetica-Oblique"
            self.font_bold_italic = "Helvetica-BoldOblique"
        elif which_font == 2:
            self.font = "Times-Roman"
            self.font_bold = "Times-Bold"
            self.font_italic = "Times-Italic"
            self.font_bold_italic = "Times-BoldItalic"
        # set custom font(s)
        elif use_custom_font and which_font == 3:
            self.font = "Symbola"
            self.font_bold = "Symbola"
            self.font_italic = "Symbola"
            self.font_bold_italic = "Symbola"
        elif use_custom_font and which_font == 4:
            self.font = "OpenSansEmoji"
            self.font_bold = "OpenSansEmoji"
            self.font_italic = "OpenSansEmoji"
            self.font_bold_italic = "OpenSansEmoji"
        elif use_custom_font and which_font == 5:
            self.font = "SketchCollege"
            self.font_bold = "SketchCollege"
            self.font_italic = "SketchCollege"
            self.font_bold_italic = "SketchCollege"
        elif use_custom_font and which_font == 6:
            self.font = "LeagueGothicRegular"
            self.font_bold = "LeagueGothicRegular"
            self.font_italic = "LeagueGothicItalic"
            self.font_bold_italic = "LeagueGothicItalic"
        else:
            # default to Helvetica
            self.font = "Helvetica"
            self.font_bold = "Helvetica-Bold"
            self.font_italic = "Helvetica-Oblique"
            self.font_bold_italic = "Helvetica-BoldOblique"

        if use_custom_font:
            pdfmetrics.registerFont(TTFont(self.font, "resources/fonts/" + self.font + ".ttf"))
            pdfmetrics.registerFont(TTFont(self.font_bold, "resources/fonts/" + self.font + ".ttf"))
            pdfmetrics.registerFont(TTFont(self.font_italic, "resources/fonts/" + self.font + ".ttf"))
            pdfmetrics.registerFont(TTFont(self.font_bold_italic, "resources/fonts/" + self.font + ".ttf"))

        styles._baseFontName = self.font
        self.stylesheet = styles.getSampleStyleSheet()
        self.stylesheet.add(
            ParagraphStyle(
                name="HC",
                parent=self.stylesheet["Normal"],
                fontSize=self.font_size + 2,
                font=self.font,
                alignment=TA_CENTER,
                spaceAfter=6,
            ),
            alias="header-centered",
        )
        self.text_style_title = self.stylesheet["HC"]
        self.text_style = self.stylesheet["BodyText"]
        self.text_style_normal = self.stylesheet["Normal"]
        self.text_style_h1 = self.stylesheet["Heading1"]
        self.text_style_h1.fontName = self.font
        self.text_style_h1.fontSize = self.font_size + 2
        self.text_style_h2 = self.stylesheet["Heading2"]
        self.text_style_h2.fontName = self.font
        self.text_style_h3 = self.stylesheet["Heading3"]
        self.text_style_h3.fontName = self.font
        self.text_style_subtitles = ParagraphStyle(
            name="subtitles",
            parent=self.text_style_normal,
            # fontName=tt2ps(bfn, 1, 1),
            fontName=self.font_bold_italic,
            fontSize=self.font_size - 4,
            leading=10,
            spaceBefore=0,
            spaceAfter=0,
        )
        self.text_style_subsubtitles = ParagraphStyle(
            name="subsubtitles",
            parent=self.text_style_normal,
            # fontName=tt2ps(bfn, 1, 1),
            fontName=self.font_bold,
            fontSize=self.font_size - 2,
            textColor=colors.orangered,
            leading=10,
            spaceBefore=0,
            spaceAfter=0,
        )
        self.text_style_italics = ParagraphStyle(
            name="italics", fontSize=10, alignment=TA_CENTER, fontName=self.font_italic
        )
        self.text_style_small = ParagraphStyle(name="small", fontSize=5, alignment=TA_CENTER)
        self.text_style_invisible = ParagraphStyle(name="invisible", fontSize=0, textColor=colors.white)

        # set word wrap
        self.text_style.wordWrap = "CJK"

        title_table_style_list = [
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
            ("FONT", (0, 0), (-1, -1), self.font),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
        ]

        self.title_style = TableStyle(title_table_style_list)

        header_table_style_list = [
            ("TEXTCOLOR", (0, 0), (-1, -1), colors.black),
            ("FONT", (0, 0), (-1, -1), self.font),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
        ]

        self.header_style = TableStyle(header_table_style_list)

        # Reportlab fonts: https://github.com/mattjmorrison/ReportLab/blob/master/src/reportlab/lib/fonts.py
        table_style_list = [
            ("TEXTCOLOR", (0, 1), (-1, 1), colors.green),
            ("FONT", (0, 0), (-1, -1), self.font),
            ("FONT", (0, 1), (-1, 1), self.font_italic),
            ("FONT", (0, 0), (-1, 0), self.font_bold),
            ("FONTSIZE", (0, 0), (-1, -1), self.font_size - 2),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.gray),
            ("GRID", (0, 0), (-1, 0), 1.5, colors.black),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.black),
            ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.black),
            ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 0), (-1, -1), [colors.white, colors.whitesmoke]),  # alternate row colors
            ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ]

        # general table style
        self.style = TableStyle(table_style_list)

        # separate copy of the general table style for the season player stats tables, since some report sections add
        # font size reductions to self.style, which would leave these tables' wrapped (Paragraph) cells out of step
        self.season_player_stats_table_style_list = deepcopy(table_style_list)

        # small player headshots shown next to player names in tables
        self.headshot_col_width = 0.32 * inch
        self.headshot_thumbnail_max_width = 0.20 * inch
        self.headshot_thumbnail_max_height = 0.20 * inch

        # table style for left aligned final column
        style_left_alight_right_col_list = deepcopy(table_style_list)
        style_left_alight_right_col_list.append(("ALIGN", (-1, 1), (-1, -1), "LEFT"))
        self.style_left_align_right_col = TableStyle(style_left_alight_right_col_list)

        # table style without any color highlighting on the first line
        no_highlight = deepcopy(table_style_list[4:])
        no_highlight.append(("FONT", (0, 0), (-1, -1), self.font))
        self.style_no_highlight = TableStyle(no_highlight)

        # table style with red highlighting on the first line
        red_highlight = deepcopy(table_style_list)
        red_highlight[0] = ("TEXTCOLOR", (0, 1), (-1, 1), colors.darkred)
        self.style_red_highlight = TableStyle(red_highlight)

        boom_bust_table_style_list = [
            ("TEXTCOLOR", (0, 0), (0, -1), colors.green),
            ("TEXTCOLOR", (1, 0), (1, -1), colors.darkred),
            ("FONT", (0, 0), (-1, -1), self.font),
            ("FONT", (0, 0), (-1, -1), self.font_bold),
            ("FONT", (0, 1), (-1, 1), self.font_italic),
            ("FONTSIZE", (0, 0), (-1, 0), self.font_size + 4),
            ("FONTSIZE", (0, 1), (-1, -2), self.font_size + 2),
            ("FONTSIZE", (0, -1), (-1, -1), self.font_size + 6),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
        ]
        self.boom_bust_table_style = TableStyle(boom_bust_table_style_list)

        # report specific document elements
        self.standings_headers = [
            [
                "Place",
                "Team",
                "Manager",
                "Record",
                "Points For",
                "Points Against",
                "Streak",
                "Waiver",
                "Moves",
                "Trades",
            ]
        ]
        self.median_standings_headers = [
            ["Place", "Team", "Manager", "Combined Record", "Median Record", "Season +/- Median", "Median Streak"]
        ]

        ordinal_dict = {
            1: "1st",
            2: "2nd",
            3: "3rd",
            4: "4th",
            5: "5th",
            6: "6th",
            7: "7th",
            8: "8th",
            9: "9th",
            10: "10th",
            11: "11th",
            12: "12th",
            13: "13th",
            14: "14th",
            15: "15th",
            16: "16th",
            17: "17th",
            18: "18th",
            19: "19th",
            20: "20th",
        }
        ordinal_list = []
        playoff_places = 1
        while playoff_places <= self.playoff_slots:
            ordinal_list.append(ordinal_dict[playoff_places])
            playoff_places += 1
        self.playoff_probs_headers = [["Team", "Manager", "Record", "Playoffs", "Needed"] + ordinal_list]
        self.power_ranking_headers = [["Power Rank", "Team", "Manager", "Season Avg. (Place)"]]
        self.zscores_headers = [["Place", "Team", "Manager", "Z-Score"]]
        self.scores_headers = [["Place", "Team", "Manager", "Points", "Season Avg. (Place)"]]
        self.efficiency_headers = [["Place", "Team", "Manager", "Coaching Efficiency (%)", "Season Avg. (Place)"]]
        self.luck_headers = [["Place", "Team", "Manager", "Luck", "Season Avg. (Place)", "Weekly Record (W-L)"]]
        self.optimal_scores_headers = [["Place", "Team", "Manager", "Optimal Points", "Season Total (Place)"]]
        self.bad_boy_headers = [["Place", "Team", "Manager", "Bad Boy Pts", "Worst Offense", "# Offenders"]]
        self.beef_headers = [["Place", "Team", "Manager", "TABBU(s)"]]
        self.high_roller_headers = [["Place", "Team", "Manager", "Fines Total ($)", "Worst Violation", "Fine ($)"]]
        self.weekly_top_scorer_headers = [["Week", "Team", "Manager", "Score"]]
        self.weekly_low_scorer_headers = [["Week", "Team", "Manager", "Score"]]
        self.weekly_highest_ce_headers = [["Week", "Team", "Manager", "Coaching Efficiency (%)"]]
        self.most_traveled_players_headers = [
            ["Place", "Player", "Pos.", "# Mgrs.", "Starts", "Starter Pts", "Started By (in order)"]
        ]
        self.left_on_the_bench_headers = [
            ["Place", "Player", "Pos.", "Bench Pts", "Times Benched", "Most Benched By (pts)"]
        ]
        self.widths_most_traveled_players = [
            0.45 * inch,  # Place
            1.70 * inch,  # Player
            0.50 * inch,  # Position
            0.60 * inch,  # Number of managers
            0.60 * inch,  # Starts
            0.90 * inch,  # Starter points
            3.00 * inch,  # Started by
        ]  # 7.75 inches
        self.widths_left_on_the_bench = [
            0.45 * inch,  # Place
            1.85 * inch,  # Player
            0.60 * inch,  # Position
            0.95 * inch,  # Bench points
            1.20 * inch,  # Times benched
            2.70 * inch,  # Most benched by
        ]  # 7.75 inches
        self.tie_for_first_footer = "<i>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;*Tie(s).</i>"

        # options: "document", "section", or None
        self.report_title = self.create_title(report_title_text, element_type="document")

        footer_title = [
            [self.spacer_three_inch],
            [Paragraph(report_footer_text, self.text_style_normal)],
        ]
        footer_data = [
            [
                [
                    self.get_img(
                        "resources/images/donate-paypal.png",
                        hyperlink="https://www.paypal.com/cgi-bin/webscr?cmd=_donations&business=VZZCNLRHH9BQS",
                    )
                ],
                [
                    self.get_img(
                        "resources/images/donate-bitcoin.png",
                        hyperlink="https://blockstream.info/address/bc1qataspvklhewtswm357m0677q4raag5new2xt3e",
                    )
                ],
                [
                    self.get_img(
                        "resources/images/donate-ethereum.png",
                        hyperlink="https://etherscan.io/address/0x5eAa522e66a90577D49e9E72f253EC952CDB4059",
                    )
                ],
            ],
            [
                [
                    self.get_img(
                        "resources/images/donate-paypal-qr.png",
                        hyperlink="https://www.paypal.com/cgi-bin/webscr?cmd=_donations&business=VZZCNLRHH9BQS",
                    )
                ],
                [
                    self.get_img(
                        "resources/images/donate-bitcoin-qr.png",
                        hyperlink="https://blockstream.info/address/bc1qataspvklhewtswm357m0677q4raag5new2xt3e",
                    )
                ],
                [
                    self.get_img(
                        "resources/images/donate-ethereum-qr.png",
                        hyperlink="https://etherscan.io/address/0x5eAa522e66a90577D49e9E72f253EC952CDB4059",
                    )
                ],
            ],
            [
                Paragraph("PayPal", self.text_style_small),
                Paragraph("bc1qataspvklhewtswm357m0677q4raag5new2xt3e", self.text_style_small),
                Paragraph("0x5eAa522e66a90577D49e9E72f253EC952CDB4059", self.text_style_small),
            ],
        ]
        self.report_footer_title = Table(footer_title, colWidths=7.75 * inch, style=self.title_style)
        self.report_footer = Table(footer_data, colWidths=2.50 * inch, style=self.title_style)

        # data for report
        self.report_data = report_data
        self.data_for_median_standings = report_data.data_for_current_median_standings
        self.data_for_scores = report_data.data_for_scores
        self.data_for_coaching_efficiency = report_data.data_for_coaching_efficiency
        self.data_for_luck = report_data.data_for_luck
        self.data_for_optimal_scores = report_data.data_for_optimal_scores
        self.data_for_power_rankings = report_data.data_for_power_rankings
        self.data_for_z_scores = report_data.data_for_z_scores
        self.data_for_bad_boy_rankings = report_data.data_for_bad_boy_rankings
        self.data_for_beef_rankings = report_data.data_for_beef_rankings
        self.data_for_high_roller_rankings = report_data.data_for_high_roller_rankings
        self.data_for_weekly_points_by_position = report_data.data_for_weekly_points_by_position
        self.data_for_season_average_team_points_by_position = report_data.data_for_season_avg_points_by_position
        self.data_for_season_weekly_top_scorers = report_data.data_for_season_weekly_top_scorers
        self.data_for_season_weekly_low_scorers = report_data.data_for_season_weekly_low_scorers
        self.data_for_season_weekly_highest_ce = report_data.data_for_season_weekly_highest_ce
        self.data_for_season_player_contributions = report_data.data_for_season_player_contributions or {}
        self.data_for_most_traveled_players = report_data.data_for_most_traveled_players or {}
        self.data_for_left_on_the_bench = report_data.data_for_left_on_the_bench or {}

        # dynamically create table styles based on number of ties in metrics
        self.style_efficiency_dqs = None
        self.style_tied_scores = self.set_tied_values_style(
            self.report_data.ties_for_scores, table_style_list, "scores"
        )
        self.style_tied_efficiencies = self.set_tied_values_style(
            self.report_data.ties_for_coaching_efficiency, table_style_list, "coaching_efficiency"
        )
        self.style_tied_luck = self.set_tied_values_style(self.report_data.ties_for_luck, table_style_list, "luck")
        self.style_tied_power_rankings = self.set_tied_values_style(
            self.report_data.ties_for_power_rankings, table_style_list, "power_ranking"
        )
        self.style_tied_bad_boy = self.set_tied_values_style(
            self.report_data.ties_for_bad_boy_rankings, table_style_list, "bad_boy"
        )
        self.style_tied_beef = self.set_tied_values_style(
            self.report_data.ties_for_beef_rankings, style_left_alight_right_col_list, "beef"
        )
        self.style_tied_high_roller = self.set_tied_values_style(
            self.report_data.ties_for_high_roller_rankings, table_style_list, "high_roller"
        )

        # table of contents
        self.toc = TableOfContents(self.settings, self.font, self.font_size)

        # appendix
        self.appendix = Appendix(
            "Appendix I: Rankings & Metrics",
            self.create_title,
            self.toc.get_current_anchor,
            self.font_size,
            self.text_style,
        )

        # team data for use on team specific stats pages
        self.teams_results = report_data.teams_results

    # noinspection PyUnusedLocal
    def add_page_number(self, canvas: Canvas, doc: SimpleDocTemplate):
        """
        Add the page number
        """
        page_num = canvas.getPageNumber()
        text = f"Page {page_num}"
        canvas.setFont(self.font, self.font_size - 4)
        canvas.drawRightString(4.45 * inch, 0.25 * inch, text)

    def add_page_break(self):
        self.toc.add_toc_page()
        return PageBreak()

    def set_tied_values_style(self, num_ties: int, table_style_list: List[Tuple[Any]], metric_type: str):
        num_first_places = num_ties
        if metric_type == "scores":
            if not self.report_data.num_first_place_for_score > 0:
                num_first_places = 0
            else:
                num_first_places = self.report_data.num_first_place_for_score
        elif metric_type == "coaching_efficiency":
            if not self.report_data.num_first_place_for_coaching_efficiency > 0:
                num_first_places = 0
            else:
                num_first_places = self.report_data.num_first_place_for_coaching_efficiency
        elif metric_type == "luck":
            if not self.report_data.num_first_place_for_luck > 0:
                num_first_places = 0
            else:
                num_first_places = self.report_data.num_first_place_for_luck
        elif metric_type == "power_ranking":
            if not self.report_data.ties_for_first_for_power_rankings > 0:
                num_first_places = 0
            else:
                num_first_places = self.report_data.ties_for_first_for_power_rankings
        elif metric_type == "bad_boy":
            if not self.report_data.num_first_place_for_bad_boy_rankings > 0:
                num_first_places = 0
            else:
                num_first_places = self.report_data.num_first_place_for_bad_boy_rankings
        elif metric_type == "beef":
            if not self.report_data.num_first_place_for_beef_rankings > 0:
                num_first_places = 0
            else:
                num_first_places = self.report_data.num_first_place_for_beef_rankings
        elif metric_type == "high_roller":
            if not self.report_data.num_first_place_for_high_roller_rankings > 0:
                num_first_places = 0
            else:
                num_first_places = self.report_data.num_first_place_for_high_roller_rankings

        tied_values_table_style_list = list(table_style_list)
        if metric_type == "scores" and self.break_ties:
            tied_values_table_style_list.append(("TEXTCOLOR", (0, 1), (-1, 1), colors.green))
            tied_values_table_style_list.append(("FONT", (0, 1), (-1, 1), self.font_italic))
        else:
            iterator = num_first_places
            index = 1
            if metric_type == "bad_boy" or metric_type == "high_roller":
                color = colors.darkred
            else:
                color = colors.green
            while iterator > 0:
                tied_values_table_style_list.append(("TEXTCOLOR", (0, index), (-1, index), color))
                tied_values_table_style_list.append(("FONT", (0, index), (-1, index), self.font_italic))
                iterator -= 1
                index += 1

        if metric_type == "coaching_efficiency":
            if self.num_coaching_efficiency_dqs > 0:
                dq_index = len(self.data_for_scores) - self.num_coaching_efficiency_dqs + 1

                if self.report_data.ties_for_coaching_efficiency > 0:
                    efficiencies_dq_table_style_list = list(tied_values_table_style_list)
                else:
                    efficiencies_dq_table_style_list = list(table_style_list)

                eff_dq_count = self.num_coaching_efficiency_dqs
                while eff_dq_count > 0:
                    efficiencies_dq_table_style_list.append(("TEXTCOLOR", (0, dq_index), (-1, -1), colors.red))
                    eff_dq_count -= 1
                    dq_index += 1
                self.style_efficiency_dqs = TableStyle(efficiencies_dq_table_style_list)

        return TableStyle(tied_values_table_style_list)

    def create_playoff_results_section(self, playoff_results_data: List[List[Any]]) -> KeepTogether:
        """Playoff and consolation games for a postseason week, with the winner of each finished game in bold."""
        playoff_results_style = deepcopy(self.style)
        # the first row is not a first place finisher like in the ranking tables, so remove its highlighting
        playoff_results_style.add("TEXTCOLOR", (0, 1), (-1, 1), colors.black)
        playoff_results_style.add("FONT", (0, 1), (-1, -1), self.font)
        playoff_results_style.add("FONT", (0, 1), (0, -1), self.font_bold)
        # team names are long, so use the smaller font of the standings tables
        playoff_results_style.add("FONTSIZE", (0, 0), (-1, -1), self.font_size - 4)
        playoff_results_style.add("VALIGN", (0, 0), (-1, -1), "MIDDLE")

        playoff_results_rows = []
        champion = None
        previous_round = None
        for row_ndx, row in enumerate(playoff_results_data, start=1):
            *display_row, winning_side = row
            round_name = display_row[0]

            # only name each round once, and separate the rounds with a line
            if round_name == previous_round:
                display_row[0] = ""
            elif previous_round is not None:
                playoff_results_style.add("LINEABOVE", (0, row_ndx), (-1, row_ndx), 1.5, colors.black)
            previous_round = round_name

            if winning_side:
                winner_cols = (1, 3) if winning_side == "team" else (4, 6)
                playoff_results_style.add("FONT", (winner_cols[0], row_ndx), (winner_cols[1], row_ndx), self.font_bold)
                playoff_results_style.add(
                    "TEXTCOLOR", (winner_cols[0], row_ndx), (winner_cols[1], row_ndx), colors.darkgreen
                )
                if round_name == "Championship":
                    champion = display_row[1:3] if winning_side == "team" else display_row[4:6]

            playoff_results_rows.append(display_row)

        return self.create_section(
            "Playoff Results",
            "metrics",
            [["Round", "Team", "Manager", "Points", "Opponent", "Manager", "Points"]],
            playoff_results_rows,
            playoff_results_style,
            playoff_results_style,
            [
                1.15 * inch,  # Round
                1.80 * inch,  # Team
                0.95 * inch,  # Manager
                0.60 * inch,  # Points
                1.80 * inch,  # Opponent
                0.95 * inch,  # Manager
                0.60 * inch,  # Points
            ],  # 7.85 inches
            subtitle_text=(
                f"Week {self.week_for_report} playoff and consolation games. "
                f"Games that last more than one week show the total points so far."
            ),
            footer_text=f"League Champion: {champion[0]} ({champion[1]})" if champion else None,
            metric_type="playoff_results",
        )

    def create_section(
        self,
        title_text: str,
        toc_section_key: str,
        headers: List[List[str]],
        data: Any,
        table_style: TableStyle,
        table_style_ties: Optional[TableStyle],
        col_widths: List[float],
        subtitle_text: Optional[str | List[str]] = None,
        subsubtitle_text: Optional[str | List[str]] = None,
        header_text: str = None,
        footer_text: str = None,
        row_heights: List[List[float]] = None,
        tied_metric: bool = False,
        metric_type: str = None,
        sesqui_max_chars_col_ndxs: Optional[List[int]] = None,
    ) -> KeepTogether:
        logger.debug(
            f'Creating report section: "{title_text if title_text else metric_type}" with '
            f"data:\n{json.dumps(data, indent=2, default=str)}\n"
        )

        if not sesqui_max_chars_col_ndxs:
            sesqui_max_chars_col_ndxs = []

        title = None
        if title_text:
            section_anchor = str(self.toc.get_current_anchor())
            self.appendix.add_entry(
                title_text,
                section_anchor,
                getattr(descriptions, title_text.replace(" ", "_").replace("-", "_").lower()),
            )
            appendix_anchor = self.appendix.get_last_entry_anchor()
            title = self.create_title(
                f"<a href = #page.html#{appendix_anchor} color=blue><u><b>{title_text}</b></u></a>",
                element_type="section",
                anchor=f"<a name = page.html#{section_anchor}></a>",
                subtitle_text=subtitle_text,
                subsubtitle_text=subsubtitle_text,
            )

            self.toc.add_toc_entry(
                title_text,
                toc_section_key,
                color=(
                    "green"
                    if self.break_ties
                    and (title_text == "Team Score Rankings" or title_text == "Team Coaching Efficiency Rankings")
                    else None
                ),
            )

        if metric_type == "standings":
            font_reduction = 0
            for x in range(1, (len(data) % 12) + 1, 4):
                font_reduction += 1
            table_style.add("FONTSIZE", (0, 0), (-1, -1), (self.font_size - 2) - font_reduction)
            if self.report_data.is_faab:
                if self.report_data.has_waiver_priorities:
                    if self.report_data.has_divisions:
                        col_widths = self.widths_12_cols_no_1
                    else:
                        col_widths = self.widths_11_cols_no_2

                if "FAAB" not in headers[0]:
                    if self.report_data.has_waiver_priorities:
                        if self.report_data.has_divisions:
                            headers[0].insert(9, "FAAB")
                        else:
                            headers[0].insert(8, "FAAB")
                    else:
                        if self.report_data.has_divisions:
                            headers[0][8] = "FAAB"
                        else:
                            headers[0][7] = "FAAB"

        if metric_type == "playoffs":
            font_reduction = 0
            # reduce playoff probabilities font size for every playoff slot over 6
            if self.playoff_slots > 6:
                for x in range(1, (self.playoff_slots % 6) + 2):
                    font_reduction += 1
            # reduce playoff probabilities font size if league has divisions since it adds a division record column
            if self.has_divisions:
                font_reduction += 2

            table_style.add("FONTSIZE", (0, 0), (-1, -1), (self.font_size - 2) - font_reduction)

        if metric_type == "scores":
            if self.break_ties and self.report_data.ties_for_scores > 0:
                self.scores_headers[0].append("Bench Points")
            else:
                for index, team in enumerate(self.data_for_scores):
                    self.data_for_scores[index] = team[:-1]

        if metric_type == "coaching_efficiency":
            if self.break_ties and tied_metric:
                self.efficiency_headers[0][3] = "CE (%)"
                self.efficiency_headers[0].extend(["# > Avg.", "Sum % > Avg."])
            else:
                for index, team in enumerate(self.data_for_coaching_efficiency):
                    self.data_for_coaching_efficiency[index] = team

        if metric_type == "top_scorers":
            temp_data = []
            wk: Dict
            for wk in data:
                entry = [wk["week"], wk["team"], wk["manager"], wk["score"]]
                temp_data.append(entry)
                data = temp_data

        if metric_type == "low_scorers":
            temp_data = []
            wk: Dict
            for wk in data:
                entry = [wk["week"], wk["team"], wk["manager"], wk["score"]]
                temp_data.append(entry)
                data = temp_data

        if metric_type == "highest_ce":
            temp_data = []
            wk: Dict
            for wk in data:
                # noinspection PyTypeChecker
                entry = [wk["week"], wk["team"], wk["manager"], wk["ce"]]
                temp_data.append(entry)
                data = temp_data

        if metric_type == "beef":
            cow_icon = self.get_img(Path("resources") / "images" / "cow.png", width=0.20 * inch)
            beef_icon = self.get_img(Path("resources") / "images" / "beef.png", width=0.20 * inch)
            half_beef_icon = self.get_img(Path("resources") / "images" / "beef-half.png", width=0.10 * inch)

            for team in data:
                num_cows = int(float(team[3]) // 5)
                num_beefs = int(float(team[3]) / 0.5) - (num_cows * 10)

                if num_cows > 0:
                    num_beefs += 10
                    beefs = [cow_icon] * (num_cows - 1)  # subtract one to make sure there are always beef icons
                else:
                    beefs = []

                if num_beefs % 2 == 0:
                    beefs += [beef_icon] * int((num_beefs / 2))
                else:
                    beefs += [beef_icon] * int((num_beefs / 2))
                    beefs.append(half_beef_icon)

                # noinspection PyTypeChecker
                beefs.insert(0, f"{team[-1]} ")
                beefs = [beefs]
                beefs_col_widths = [0.20 * inch] * (num_beefs if num_beefs > 0 else num_cows)
                beefs_col_widths.insert(0, 0.50 * inch)
                tabbu_column_table = Table(beefs, colWidths=beefs_col_widths, rowHeights=0.25 * inch)

                tabbu_column_table_style_list = [
                    ("FONT", (0, 0), (-1, -1), self.font),
                    ("FONTSIZE", (0, 0), (-1, -1), self.font_size - 2),
                ]
                if data.index(team) == 0:
                    tabbu_column_table_style_list.extend(
                        [("TEXTCOLOR", (0, 0), (-1, -1), colors.green), ("FONT", (0, 0), (-1, -1), self.font_italic)]
                    )
                tabbu_column_table.setStyle(TableStyle(tabbu_column_table_style_list))
                team[-1] = tabbu_column_table

        if metric_type in ["most_traveled_players", "left_on_the_bench"]:
            # wrap the final (manager names) column so long lists of managers are not truncated
            temp_data = []
            for row_ndx, row in enumerate(data):
                cell_style = ParagraphStyle(
                    name="wrapped_cell",
                    fontName=self.font_italic if row_ndx == 0 else self.font,
                    fontSize=self.font_size - 2,
                    leading=self.font_size,
                    alignment=TA_CENTER,
                    textColor=colors.green if row_ndx == 0 else colors.black,
                )
                temp_data.append(row[:-1] + [Paragraph(str(row[-1]), cell_style)])
            data = temp_data

        if metric_type == "high_roller":
            font_reduction = 0
            if data:
                for x in range(1, (len(data[0][5:]) % 6) + 2):
                    font_reduction += 1
            table_style.add("FONTSIZE", (0, 0), (-1, -1), (self.font_size - 2) - font_reduction)

            temp_data = []
            row: List[Any]
            for row in data:
                entry = [row[0], row[1], row[2], f"${float(row[3]):,.0f}", row[4], f"${float(row[5]):,.0f}"]
                temp_data.append(entry)
            data = temp_data

        data_table = self.create_data_table(
            metric_type,
            headers,
            data,
            table_style,
            table_style_ties,
            col_widths,
            row_heights,
            tied_metric,
            sesqui_max_chars_col_ndxs=sesqui_max_chars_col_ndxs,
        )

        if metric_type == "coaching_efficiency":
            if self.num_coaching_efficiency_dqs > 0:
                data_table.setStyle(self.style_efficiency_dqs)
        else:
            data_table.setStyle(table_style_ties)

        table_content = []
        if title_text:
            table_content.append([title])

        if header_text:
            table_content.append(
                [
                    Paragraph(
                        f"<i>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{header_text}</i>",
                        self.text_style_subtitles,
                    )
                ]
            )

        table_content.append([data_table])

        if footer_text:
            table_content.append(
                [
                    Paragraph(
                        f"<i>&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{footer_text}</i>",
                        self.text_style_subtitles,
                    )
                ]
            )
        if tied_metric:
            tied_metric_footer = self.get_tied_metric_footer(metric_type)
            if tied_metric_footer:
                table_content.append([tied_metric_footer])
        table_with_info = KeepTogether(Table(table_content, style=TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER")])))

        return table_with_info

        # elements.append(table_with_info)

    def get_tied_metric_footer(self, metric_type: str) -> Optional[Paragraph]:
        if metric_type in ["scores", "coaching_efficiency"]:
            if not self.break_ties:
                return Paragraph(self.tie_for_first_footer, self.text_style_normal)
            else:
                return None
        else:
            return Paragraph(self.tie_for_first_footer, self.text_style_normal)

    def create_title(
        self,
        title_text: str,
        title_width: float = 8.5,
        element_type: str = None,
        anchor: str = "",
        subtitle_text: Optional[List | str] = None,
        subsubtitle_text: Optional[List | str] = None,
    ) -> Table:
        if element_type == "document":
            title_text_style = self.text_style_h1
        elif element_type == "section":
            title_text_style = self.text_style_h2
        elif element_type == "chart":
            title_text_style = self.text_style_invisible
        else:
            title_text_style = self.text_style_h3

        title = Paragraph(f"<para align=center><b>{anchor}{title_text}</b></para>", title_text_style)

        rows = [[title]]

        if subtitle_text:
            if not isinstance(subtitle_text, list):
                subtitle_text = [subtitle_text]

            subtitle_text_str = "<br/>".join(subtitle_text)
            subtitle = Paragraph(f"<para align=center>{subtitle_text_str}</para>", self.text_style_subtitles)
            rows.append([subtitle])

        if subsubtitle_text:
            if not isinstance(subsubtitle_text, list):
                subsubtitle_text = [subsubtitle_text]

            subsubtitle_text_str = "<br/>".join(subsubtitle_text)
            subsubtitle = Paragraph(f"<para align=center>{subsubtitle_text_str}</para>", self.text_style_subsubtitles)
            rows.append([subsubtitle])

        title_table = Table(rows, colWidths=[title_width * inch] * 1)
        title_table.setStyle(self.title_style)
        return title_table

    def create_anchored_title(
        self, title_text: str, title_width: float = 8.5, element_type: str = None, anchor: str = ""
    ) -> Table:
        if element_type == "document":
            title_text_style = self.text_style_h1
        elif element_type == "section":
            title_text_style = self.text_style_h2
        else:
            title_text_style = self.text_style_h3

        title = Paragraph(f"<para align=center><b>{anchor}{title_text}</b></para>", title_text_style)
        title_table = Table([[title]], colWidths=[title_width * inch] * 1)
        title_table.setStyle(self.title_style)
        return title_table

    def create_data_table(
        self,
        metric_type: str,
        col_headers: List[List[str]],
        data: Any,
        table_style: TableStyle = None,
        table_style_for_ties: TableStyle = None,
        col_widths: List[float] = None,
        row_heights: List[List[float]] = None,
        tied_metric: bool = False,
        sesqui_max_chars_col_ndxs: Optional[List[int]] = False,
    ) -> Table:
        if not sesqui_max_chars_col_ndxs:
            sesqui_max_chars_col_ndxs = []

        table_data = deepcopy(col_headers)

        # reduce manager string max characters for standings metric to accommodate narrower column widths
        manager_header_ndx = None
        if metric_type == "standings" or metric_type == "playoffs":
            for header_ndx, header in enumerate(col_headers[0]):
                if header == "Manager":
                    manager_header_ndx = header_ndx

        for row in data:
            display_row = []
            for cell_ndx, cell in enumerate(row):
                if isinstance(cell, str):
                    if cell_ndx not in sesqui_max_chars_col_ndxs:
                        # truncate data cell contents to specified max characters and half of specified max characters
                        # if cell is a team manager header
                        display_row.append(
                            truncate_cell_for_display(
                                cell,
                                max_chars=self.settings.report_settings.max_data_chars,
                                halve_max_chars=(cell_ndx == manager_header_ndx),
                            )
                        )
                    else:
                        display_row.append(
                            truncate_cell_for_display(
                                cell, max_chars=self.settings.report_settings.max_data_chars, sesqui_max_chars=True
                            )
                        )

                else:
                    display_row.append(cell)
            table_data.append(display_row)

        if tied_metric:
            if table_data[0][-1] == "Bench Points":
                table = Table(table_data, colWidths=self.widths_06_cols_no_1)
            elif table_data[0][-1] == "Sum % > Avg.":
                table = Table(table_data, colWidths=self.widths_07_cols_no_1)
            else:
                table = Table(table_data, colWidths=col_widths, rowHeights=row_heights)
            table.setStyle(table_style_for_ties)
        else:
            table = Table(table_data, colWidths=col_widths, rowHeights=row_heights)

        if table_style:
            table.setStyle(table_style)
        else:
            table.setStyle(self.style)
        return table

    def create_line_chart(
        self,
        data: List[Any],
        data_length: int,
        series_names: List[str],
        chart_title: str,
        x_axis_title: str,
        y_axis_title: str,
        y_step: float,
    ) -> LineChartGenerator:
        display_series_names = []
        for name in series_names:
            # truncate series name to specified max characters
            display_series_names.append(
                truncate_cell_for_display(str(name), self.settings.report_settings.max_data_chars)
            )

        series_names = display_series_names

        # see https://sashat.me/2017/01/11/list-of-20-simple-distinct-colors/ for colors
        series_colors = [
            [0, 100, 66, 0, 100],  # red
            [75, 0, 100, 0, 100],  # green
            [0, 25, 95, 0, 100],  # yellow
            [100, 35, 0, 0, 100],  # blue
            [0, 60, 92, 0, 100],  # orange
            [35, 70, 0, 0, 100],  # purple
            [70, 0, 0, 0, 100],  # cyan
            [0, 100, 0, 0, 100],  # magenta
            [35, 0, 100, 0, 100],  # lime
            [0, 30, 15, 0, 100],  # pink
            [100, 0, 0, 50, 100],  # teal
            [10, 25, 0, 0, 100],  # lavender
            [0, 100, 100, 50, 100],  # maroon
            [0, 35, 75, 33, 100],  # brown
            [0, 0, 100, 50, 100],  # olive
            [100, 100, 0, 50, 100],  # navy
            [33, 0, 23, 0, 100],  # mint
            [0, 30, 15, 0, 100],  # pink
            [0, 15, 30, 0, 100],  # apricot
            [5, 10, 30, 0, 100],  # beige
        ]

        # create additional dynamic line chart colors when there are more than 20 teams in a league
        if len(series_names) > len(series_colors):
            additional_team_count = len(series_names) - len(series_colors)

            # ensure that all additional dynamic colors are unique and different from the initial 20 colors
            c_colors = set()
            m_colors = set()
            y_colors = set()
            k_colors = set()
            for color in series_colors:
                c_colors.add(color[0])
                m_colors.add(color[1])
                y_colors.add(color[2])
                k_colors.add(color[3])

            while additional_team_count > 0:
                c_color = choice(list(set(list(range(0, 101))) - c_colors))
                m_color = choice(list(set(list(range(0, 101))) - m_colors))
                y_color = choice(list(set(list(range(0, 101))) - y_colors))
                k_color = choice(list(set(list(range(0, 101))) - k_colors))

                c_colors.add(c_color)
                m_colors.add(m_color)
                y_colors.add(y_color)
                k_colors.add(k_color)

                series_colors.append([c_color, m_color, y_color, k_color, 100])
                additional_team_count -= 1

        box_width = 550
        box_height = 240
        chart_width = 490
        chart_height = 150

        # fit x-axis of table
        x_values_flattened = [weeks[0] for teams in data for weeks in teams]
        x_values_start = x_values_flattened[0] - 1
        # teams without a game in a playoff week have fewer weeks of data, so also fit the latest week of any team
        x_values_end = max(x_values_start + data_length + 1, max(x_values_flattened) + 1)
        x_step = 1

        # fit y-axis of table
        y_values_flattened = [weeks[1] if weeks[1] != "DQ" else 0.0 for teams in data for weeks in teams]
        y_values_min = min(y_values_flattened)
        y_values_max = max(y_values_flattened)

        line_chart = LineChartGenerator(
            data,
            self.font,
            self.font_bold,
            chart_title,
            [x_axis_title, x_values_start, x_values_end, x_step],
            [y_axis_title, y_values_min, y_values_max, y_step],
            series_names,
            series_colors,
            box_width,
            box_height,
            chart_width,
            chart_height,
        )

        return line_chart

    def create_3d_horizontal_bar_chart(self, data: List[List[Any]], x_axis_title: str, x_step: int):
        data = [[team[0], team[1], team[2], int(team[3])] for team in data]

        box_width = 425
        box_height = 425
        chart_width = 425
        chart_height = 425

        horizontal_bar_chart = HorizontalBarChart3DGenerator(
            data,
            self.font,
            self.font_size,
            [x_axis_title, 0, max([team[3] for team in data]) + 1, x_step],
            box_width,
            box_height,
            chart_width,
            chart_height,
        )

        return horizontal_bar_chart

    @staticmethod
    def get_img(path: Path | str, width: float = 1.0 * inch, hyperlink: str = None) -> ReportLabImage:
        img = ImageReader(path)
        iw, ih = img.getSize()
        aspect = ih / float(iw)

        if hyperlink:
            image = HyperlinkedImage(path, hyperlink=hyperlink, width=width, height=(width * aspect))
        else:
            image = ReportLabImage(path, width=width, height=(width * aspect))

        return image

    def get_player_thumbnail_cell(self, headshot_url: Optional[str], player_name: str = None) -> Any:
        return get_player_thumbnail(
            headshot_url,
            self.data_dir,
            self.settings.report_settings.image_quality,
            self.headshot_thumbnail_max_width,
            self.headshot_thumbnail_max_height,
            player_name,
            self.report_data.league.offline,
        )

    def add_headshot_column(
        self,
        header_rows: List[List[Any]],
        data_rows: List[List[Any]],
        col_widths: List[float],
        player_col_ndx: int,
        headshot_urls: List[Optional[str]],
        header_row_offset: int = 0,
    ) -> Tuple[List[List[Any]], List[List[Any]], List[float], List[Tuple[Any, ...]]]:
        """Add a column of small player headshots just before the player name column of a table. The headshot column
        takes its width from the player name column, and the player name header spans both columns. Returns the new
        header rows, data rows, column widths, and the table style commands for the headshot column. Does nothing when
        player headshots in tables are turned off. Use header_row_offset when the table has rows (e.g. a title row)
        above the header rows."""
        if not self.settings.report_settings.player_headshots_in_tables_bool:
            return header_rows, data_rows, col_widths, []

        new_header_rows = []
        for header_row in header_rows:
            new_header_rows.append(header_row[: player_col_ndx + 1] + [""] + header_row[player_col_ndx + 1 :])

        new_data_rows = []
        for row, headshot_url in zip(data_rows, headshot_urls):
            player_name = row[player_col_ndx] if isinstance(row[player_col_ndx], str) else None
            new_data_rows.append(
                row[:player_col_ndx]
                + [self.get_player_thumbnail_cell(headshot_url, player_name)]
                + row[player_col_ndx:]
            )

        new_col_widths = (
            col_widths[:player_col_ndx]
            + [self.headshot_col_width, col_widths[player_col_ndx] - self.headshot_col_width]
            + col_widths[player_col_ndx + 1 :]
        )

        headshot_styles = [
            ("SPAN", (player_col_ndx, row_ndx + header_row_offset), (player_col_ndx + 1, row_ndx + header_row_offset))
            for row_ndx in range(len(header_rows))
        ]
        # keep rows with headshots about as tall as text-only rows, with the text centered next to the headshot
        first_data_row_ndx = len(header_rows) + header_row_offset
        headshot_styles.extend(
            [
                ("TOPPADDING", (0, first_data_row_ndx), (-1, -1), 1),
                ("BOTTOMPADDING", (0, first_data_row_ndx), (-1, -1), 1),
                ("VALIGN", (0, first_data_row_ndx), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (player_col_ndx, first_data_row_ndx), (player_col_ndx, -1), 0),
                ("RIGHTPADDING", (player_col_ndx, first_data_row_ndx), (player_col_ndx, -1), 0),
            ]
        )

        return new_header_rows, new_data_rows, new_col_widths, headshot_styles

    def create_season_player_contributions_elements(
        self, team_position_contributions: List[PositionSeasonContribution]
    ) -> List[Flowable]:
        """Creates a grid of per-position tables ranking each player by the season-to-date points they contributed to a
        team, where points are only counted for weeks in which the player was in the starting lineup."""
        elements: List[Flowable] = []

        start_week = self.report_data.league.start_week
        weeks_text = (
            f"Week {self.week_for_report}"
            if start_week == self.week_for_report
            else f"Weeks {start_week}-{self.week_for_report}"
        )
        if self.is_postseason_report:
            weeks_text += " (including playoff weeks)"
        team_total = sum(position.total_points for position in team_position_contributions)

        elements.append(
            self.create_title(
                "Season Points Contributed by Position",
                8.5,
                "section",
                subtitle_text=[
                    f"{weeks_text} | {team_total:.2f} total points from starters",
                    "(player points only count for weeks in which that player was in the starting lineup)",
                ],
            )
        )
        elements.append(self.spacer_tenth_inch)

        col_widths = [0.45 * inch, 1.85 * inch, 0.60 * inch, 0.80 * inch]
        position_tables = []
        for position in team_position_contributions:
            pct_of_team = (position.total_points / team_total * 100) if team_total else 0.0
            player_rows = [
                [
                    rank,
                    truncate_cell_for_display(
                        player.full_name or "N/A", max_chars=self.settings.report_settings.max_data_chars
                    ),
                    player.weeks_started,
                    f"{player.points:.2f}",
                ]
                for rank, player in enumerate(position.players, start=1)
            ]
            header_rows, player_rows, table_col_widths, headshot_styles = self.add_headshot_column(
                [["Rank", "Player", "Starts", "Points"]],
                player_rows,
                col_widths,
                1,
                [player.headshot_url for player in position.players],
                header_row_offset=1,
            )
            player_name_col_ndx = 2 if headshot_styles else 1
            title_text = f"{position.position}: {position.total_points:.2f} pts ({pct_of_team:.1f}%)"
            title_row = [title_text] + [""] * (len(table_col_widths) - 1)
            table_data = [title_row] + header_rows + player_rows

            position_table = Table(table_data, colWidths=table_col_widths, repeatRows=2)
            position_table.setStyle(
                TableStyle(
                    [
                        ("SPAN", (0, 0), (-1, 0)),
                        ("FONT", (0, 0), (-1, -1), self.font),
                        ("FONT", (0, 0), (-1, 1), self.font_bold),
                        ("FONTSIZE", (0, 0), (-1, -1), self.font_size - 2),
                        ("FONTSIZE", (0, 0), (-1, 0), self.font_size - 1),
                        ("TOPPADDING", (0, 0), (-1, -1), 1),
                        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ("ALIGN", (player_name_col_ndx, 2), (player_name_col_ndx, -1), "LEFT"),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("ROWBACKGROUNDS", (0, 2), (-1, -1), [colors.white, colors.whitesmoke]),
                        ("BACKGROUND", (0, 0), (-1, 0), colors.darkgrey),
                        ("BACKGROUND", (0, 1), (-1, 1), colors.lightgrey),
                        ("TEXTCOLOR", (0, 2), (-1, 2), colors.green),
                        ("FONT", (0, 2), (-1, 2), self.font_italic),
                        ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.black),
                        ("BOX", (0, 0), (-1, -1), 0.5, colors.black),
                        ("LINEBELOW", (0, 1), (-1, 1), 1.0, colors.black),
                    ]
                    + headshot_styles
                )
            )
            position_tables.append(position_table)

        # lay out the position tables two per row
        grid_rows = []
        for ndx in range(0, len(position_tables), 2):
            grid_rows.append(position_tables[ndx : ndx + 2] + ([""] if ndx + 1 >= len(position_tables) else []))

        if grid_rows:
            grid = Table(
                grid_rows,
                colWidths=[3.875 * inch, 3.875 * inch],
                style=TableStyle(
                    [
                        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 0.15 * inch),
                    ]
                ),
            )
            elements.append(grid)

        return elements

    def create_team_stats_pages(
        self,
        doc_elements: List[Flowable],
        weekly_team_data_by_position: List[List[Any]],
        season_average_team_data_by_position: Dict[str, List[List[float]]],
    ):
        logger.debug("Creating team stats pages.")

        # reorganize weekly_team_data_by_position to alphabetical order by team name
        alphabetical_teams = []
        for team in sorted(self.teams_results.values(), key=lambda x: x.name):
            for team_data in weekly_team_data_by_position:
                if team.team_id == team_data[0]:
                    alphabetical_teams.append(team_data)

        for team in alphabetical_teams:
            team_id = team[0]
            team_weekly_points_by_position = team[1]
            team_result: BaseTeam = self.teams_results[team_id]
            player_info = team_result.roster

            has_team_graphics_page = (
                self.settings.report_settings.team_points_by_position_charts_bool
                or self.settings.report_settings.team_boom_or_bust_bool
            )

            has_team_tables_page = (
                self.settings.report_settings.team_bad_boy_stats_bool
                or self.settings.report_settings.team_beef_stats_bool
                or self.settings.report_settings.team_high_roller_stats_bool
            )

            has_team_contributions_page = (
                self.settings.report_settings.team_season_player_contributions_bool
                and bool(self.data_for_season_player_contributions.get(str(team_id)))
            )

            # the team summary page holds the team graphics followed by the team tables
            has_team_summary_page = has_team_graphics_page or has_team_tables_page

            # number the team pages (Part 1, Part 2) when a team has more than one page
            team_pages = [
                page
                for page, has_page in [
                    ("summary", has_team_summary_page),
                    ("contributions", has_team_contributions_page),
                ]
                if has_page
            ]
            team_page_numbers = (
                {page: ndx + 1 for ndx, page in enumerate(team_pages)} if len(team_pages) > 1 else {}
            )

            def add_team_page_title(page: str) -> None:
                page_number = team_page_numbers.get(page)
                page_title = f"{team_result.name} (Part {page_number})" if page_number else team_result.name
                doc_elements.append(
                    self.create_title(
                        "<i>" + page_title + "</i>",
                        element_type="section",
                        anchor="<a name = page.html#" + str(self.toc.get_current_anchor()) + "></a>",
                    )
                )
                self.toc.add_toc_entry(team_result.name, "teams", truncate_title=True, team_page=page_number)

            if has_team_summary_page:
                add_team_page_title("summary")

            if self.settings.report_settings.team_points_by_position_charts_bool:
                labels = []
                weekly_data = []
                season_data = [x[1] for x in season_average_team_data_by_position.get(team_id)]
                for week in team_weekly_points_by_position:
                    labels.append(week[0])
                    weekly_data.append(week[1])

                team_table = Table(
                    [
                        [
                            self.create_title("Weekly Points by Position", title_width=4.00),
                            self.create_title("Season Average Points by Position", title_width=4.00),
                        ],
                        [
                            BreakdownPieDrawing(labels, weekly_data, height=160, font=self.font),
                            BreakdownPieDrawing(labels, season_data, height=160, font=self.font),
                        ],
                    ],
                    colWidths=[4.25 * inch, 4.25 * inch],
                    style=TableStyle(
                        [
                            ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.white),
                            ("BOX", (0, 0), (-1, -1), 0.25, colors.white),
                            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                            ("VALIGN", (0, 0), (-1, 0), "MIDDLE"),
                        ]
                    ),
                )
                doc_elements.append(KeepTogether(team_table))
                doc_elements.append(self.spacer_tenth_inch)

            if self.settings.report_settings.team_boom_or_bust_bool:
                if player_info:
                    starting_players = []
                    player: BasePlayer
                    for player in player_info:
                        if player.selected_position not in self.report_data.bench_positions:
                            if player.season_points and player.week_for_report > 1:
                                player.season_average_points = round(
                                    (player.season_points - player.points) / (player.week_for_report - 1), 2
                                )
                                player.season_average_points = round(
                                    (
                                        player.season_points
                                        - player.points
                                        - (
                                            (self.report_data.week - player.week_for_report - 1)
                                            * player.season_average_points
                                        )
                                    )
                                    / (player.week_for_report - 1),
                                    2,
                                )
                            else:
                                player.season_points = 0
                                player.season_average_points = 0
                            starting_players.append(player)

                    if (
                        any(player.season_points for player in starting_players)
                        and starting_players[0].week_for_report > 1
                    ):
                        starting_players = sorted(
                            starting_players,
                            key=lambda x: round(
                                ((x.points - x.season_average_points) / x.season_average_points) * 100, 2
                            )
                            if x.season_average_points > 0
                            else 100
                            if x.points > 0
                            else 0
                            if x.points == 0
                            else round(((x.points - x.season_average_points) / x.season_average_points) * -100, 2)
                            if x.season_average_points > 0
                            else -100,
                            reverse=True,
                        )
                    else:
                        starting_players = sorted(starting_players, key=lambda x: x.points, reverse=True)

                    best_weekly_player = starting_players[0]
                    worst_weekly_player = starting_players[-1]

                    best_player_headshot = get_player_image(
                        best_weekly_player.headshot_url,
                        self.data_dir,
                        self.week_for_report,
                        self.settings.report_settings.image_quality,
                        1.1 * inch,
                        best_weekly_player.full_name,
                        self.report_data.league.offline,
                    )
                    worst_player_headshot = get_player_image(
                        worst_weekly_player.headshot_url,
                        self.data_dir,
                        self.week_for_report,
                        self.settings.report_settings.image_quality,
                        1.1 * inch,
                        worst_weekly_player.full_name,
                        self.report_data.league.offline,
                    )

                    boom_title = choice(
                        [
                            "BOOOOOOOOM",
                            "Certified Stud",
                            "Cash Money",
                            "To the Moon!",
                            "The King",
                            "O Captain! My Captain!",
                            "STILL HUNGRY...",
                            "Haters gonna hate!",
                            "Price just went up!",
                            "Future HOFer",
                            "Put Da Team On My Back",
                            "Can't Hold Me Down",
                            "Unstoppable Force",
                            "Immovable Object",
                            "GOAT",
                            "Showed Up and Showed Out",
                        ]
                    )
                    bust_title = choice(
                        [
                            "...b... U... s... T",
                            "Better luck next year...",
                            "OUCH...!",
                            "...took an arrow in the knee",
                            "Future Benchwarmer",
                            "Needs Grip Boost!",
                            "Underachievers Anonymous",
                            "MIA",
                            "Pennies on the Dollar",
                            "Stoppable Force",
                            "Movable Object",
                            "Over-promise, Under-deliver!",
                            "La La La I Can't Hear You",
                            "Losing Builds Character!",
                            "Better hit the waiver wire!",
                            "DUD",
                        ]
                    )
                    data = [
                        [boom_title, bust_title],
                        [
                            best_weekly_player.full_name
                            + " -- "
                            + (best_weekly_player.nfl_team_name if best_weekly_player.nfl_team_name else "N/A"),
                            worst_weekly_player.full_name
                            + " -- "
                            + (worst_weekly_player.nfl_team_name if worst_weekly_player.nfl_team_name else "N/A"),
                        ],
                        [best_player_headshot, worst_player_headshot],
                    ]
                    if (
                        any(player.season_points for player in starting_players)
                        and starting_players[0].week_for_report > 1
                    ):
                        boom_pct_vs_avg = format_pct_vs_avg(
                            best_weekly_player.points, best_weekly_player.season_average_points
                        )
                        bust_pct_vs_avg = format_pct_vs_avg(
                            worst_weekly_player.points, worst_weekly_player.season_average_points
                        )
                        data.append(
                            [
                                (
                                    f"{round(best_weekly_player.points, 2)} "
                                    f"({best_weekly_player.season_average_points} avg: {boom_pct_vs_avg})"
                                ),
                                (
                                    f"{round(worst_weekly_player.points, 2)} "
                                    f"({worst_weekly_player.season_average_points} avg: {bust_pct_vs_avg})"
                                ),
                            ]
                        )
                    else:
                        data.append([round(best_weekly_player.points, 2), round(worst_weekly_player.points, 2)])

                    table = Table(data, colWidths=4.0 * inch)
                    table.setStyle(self.boom_bust_table_style)
                    doc_elements.append(self.create_title("Boom... or Bust", 8.5, "section"))
                    doc_elements.append(self.spacer_tenth_inch)
                    doc_elements.append(KeepTogether(table))
                    doc_elements.append(self.spacer_quarter_inch)

            if (
                self.settings.report_settings.league_bad_boy_rankings_bool
                and self.settings.report_settings.team_bad_boy_stats_bool
            ):
                if player_info:
                    offending_players = []
                    for player in player_info:
                        if player.bad_boy_points > 0:
                            offending_players.append(player)

                    offending_players = sorted(offending_players, key=lambda x: x.bad_boy_points, reverse=True)
                    offending_players_data = []
                    for player in offending_players:
                        offending_players_data.append([player.full_name, player.bad_boy_points, player.bad_boy_crime])
                    # if there are no offending players, skip table
                    if offending_players_data:
                        doc_elements.append(self.create_title("Whodunnit?", 8.5, "section"))
                        doc_elements.append(self.spacer_tenth_inch)
                        headers, offending_players_data, col_widths, headshot_styles = self.add_headshot_column(
                            [["Starting Player", "Bad Boy Points", "Worst Offense"]],
                            offending_players_data,
                            [2.50 * inch, 2.50 * inch, 2.75 * inch],
                            0,
                            [player.headshot_url for player in offending_players],
                        )
                        bad_boys_table = self.create_data_table(
                            "bad_boy",
                            headers,
                            offending_players_data,
                            self.style_red_highlight,
                            self.style_tied_bad_boy,
                            col_widths,
                        )
                        bad_boys_table.setStyle(TableStyle(headshot_styles))
                        doc_elements.append(KeepTogether(bad_boys_table))
                        doc_elements.append(self.spacer_tenth_inch)

            if (
                self.settings.report_settings.league_beef_rankings_bool
                and self.settings.report_settings.team_beef_stats_bool
            ):
                if player_info:
                    doc_elements.append(self.create_title("Beefiest Bois", 8.5, "section"))
                    doc_elements.append(self.spacer_tenth_inch)
                    beefy_players = sorted(
                        [player for player in player_info if player.primary_position != "D/ST"],
                        key=lambda x: x.beef_tabbu,
                        reverse=True,
                    )
                    beefy_players_data = []
                    beefy_players_shown = []
                    num_beefy_bois = 3
                    ndx = 0
                    count = 0
                    while count < num_beefy_bois:
                        player: BasePlayer = beefy_players[ndx]
                        if player.last_name:
                            beefy_players_data.append(
                                [player.full_name, f"{player.beef_tabbu:.3f}", player.beef_weight]
                            )
                            beefy_players_shown.append(player)
                            count += 1
                        ndx += 1
                    headers, beefy_players_data, col_widths, headshot_styles = self.add_headshot_column(
                        [["Starting Player", "TABBU(s)", "Weight (lbs.)"]],
                        beefy_players_data,
                        [2.50 * inch, 2.50 * inch, 2.75 * inch],
                        0,
                        [player.headshot_url for player in beefy_players_shown],
                    )
                    beefy_boi_table = self.create_data_table(
                        "beef",
                        headers,
                        beefy_players_data,
                        self.style_red_highlight,
                        self.style_tied_bad_boy,
                        col_widths,
                    )
                    beefy_boi_table.setStyle(TableStyle(headshot_styles))
                    doc_elements.append(KeepTogether(beefy_boi_table))
                    doc_elements.append(self.spacer_tenth_inch)

            if (
                self.settings.report_settings.league_high_roller_rankings_bool
                and self.settings.report_settings.team_high_roller_stats_bool
            ):
                if player_info:
                    violating_players = []
                    for player in player_info:
                        if player.high_roller_fines_total > 0:
                            violating_players.append(player)

                    violating_players = sorted(violating_players, key=lambda x: x.high_roller_fines_total, reverse=True)
                    violating_players_data = []
                    for player in violating_players:
                        violating_players_data.append(
                            [
                                player.full_name,
                                f"${player.high_roller_fines_total:,.0f}",
                                player.high_roller_worst_violation,
                                f"${player.high_roller_worst_violation_fine:,.0f}",
                            ]
                        )
                    # if there are no violating players, skip table
                    if violating_players_data:
                        doc_elements.append(self.create_title("Paid the Piper", 8.5, "section"))
                        doc_elements.append(self.spacer_tenth_inch)
                        headers, violating_players_data, col_widths, headshot_styles = self.add_headshot_column(
                            [["Starting Player", "Fines Total ($)", "Worst Violation", "Fine ($)"]],
                            violating_players_data,
                            [2.50 * inch, 1.25 * inch, 2.75 * inch, 1.25 * inch],
                            0,
                            [player.headshot_url for player in violating_players],
                        )
                        high_rollers_table = self.create_data_table(
                            "high_roller",
                            headers,
                            violating_players_data,
                            self.style_red_highlight,
                            self.style_tied_high_roller,
                            col_widths,
                            # increased allowed max chars of "Worst Violation" column (shifted by any headshot column)
                            sesqui_max_chars_col_ndxs=[3 if headshot_styles else 2],
                        )
                        high_rollers_table.setStyle(TableStyle(headshot_styles))
                        doc_elements.append(KeepTogether(high_rollers_table))
                        doc_elements.append(self.spacer_tenth_inch)

            if has_team_summary_page:
                doc_elements.append(self.add_page_break())

            if has_team_contributions_page:
                add_team_page_title("contributions")
                doc_elements.extend(
                    self.create_season_player_contributions_elements(
                        self.data_for_season_player_contributions.get(str(team_id))
                    )
                )
                doc_elements.append(self.add_page_break())

    @staticmethod
    def _get_places(values: List[Any]) -> List[int]:
        """Standard competition ranking places (1, 2, 2, 4) for values already sorted from best to worst."""
        places = []
        for ndx, value in enumerate(values):
            places.append(places[-1] if ndx > 0 and value == values[ndx - 1] else ndx + 1)
        return places

    def get_most_traveled_players_data(self, most_traveled_players: List[Any]) -> List[List[Any]]:
        if not most_traveled_players:
            return [["-", "N/A", "-", "-", "-", "-", "No player has been started by more than one manager yet."]]

        places = self._get_places([player.num_managers for player in most_traveled_players])
        return [
            [
                place,
                player.full_name,
                player.position,
                player.num_managers,
                player.starts,
                f"{player.starter_points:.2f}",
                ", ".join(player.managers),
            ]
            for place, player in zip(places, most_traveled_players)
        ]

    def get_left_on_the_bench_data(self, left_on_the_bench_players: List[Any]) -> List[List[Any]]:
        if not left_on_the_bench_players:
            return [["-", "N/A", "-", "-", "-", "No bench points have been scored yet."]]

        places = self._get_places([player.bench_points for player in left_on_the_bench_players])
        return [
            [
                place,
                player.full_name,
                player.position,
                f"{player.bench_points:.2f}",
                player.times_benched,
                f"{player.top_bencher_manager} ({player.top_bencher_points:.2f})",
            ]
            for place, player in zip(places, left_on_the_bench_players)
        ]

    def create_season_player_stats_pages(self, elements: List[Flowable]) -> None:
        logger.debug("Creating season player stats pages.")

        this_season = "this season and postseason" if self.is_postseason_report else "this season"

        if self.settings.report_settings.league_most_traveled_players_bool:
            for title, subtitle, key in [
                (
                    "Most Traveled Players",
                    f"Players started by the most different managers {this_season} (excluding kickers and D/ST)",
                    "players",
                ),
                (
                    "Most Traveled Kickers and Defenses",
                    f"Kickers and D/ST started by the most different managers {this_season}",
                    "kickers_and_defenses",
                ),
            ]:
                players = self.data_for_most_traveled_players.get(key, [])
                headers, rows, col_widths, headshot_styles = self.add_headshot_column(
                    self.most_traveled_players_headers,
                    self.get_most_traveled_players_data(players),
                    self.widths_most_traveled_players,
                    1,
                    [player.headshot_url for player in players] or [None],
                )
                table_style = TableStyle(deepcopy(self.season_player_stats_table_style_list) + headshot_styles)
                elements.append(
                    self.create_section(
                        title,
                        "season_player_stats",
                        headers,
                        rows,
                        table_style,
                        table_style,
                        col_widths,
                        subtitle_text=subtitle,
                        metric_type="most_traveled_players",
                    )
                )
                elements.append(self.spacer_quarter_inch)
            elements.append(self.add_page_break())

        if self.settings.report_settings.league_left_on_the_bench_bool:
            for title, subtitle, key in [
                (
                    "Left on the Bench",
                    f"Players who scored the most points on benches across the league {this_season} (excluding QBs)",
                    "players",
                ),
                (
                    "Quarterbacks Left on the Bench",
                    f"Quarterbacks who scored the most points on benches across the league {this_season}",
                    "quarterbacks",
                ),
            ]:
                players = self.data_for_left_on_the_bench.get(key, [])
                headers, rows, col_widths, headshot_styles = self.add_headshot_column(
                    self.left_on_the_bench_headers,
                    self.get_left_on_the_bench_data(players),
                    self.widths_left_on_the_bench,
                    1,
                    [player.headshot_url for player in players] or [None],
                )
                table_style = TableStyle(deepcopy(self.season_player_stats_table_style_list) + headshot_styles)
                elements.append(
                    self.create_section(
                        title,
                        "season_player_stats",
                        headers,
                        rows,
                        table_style,
                        table_style,
                        col_widths,
                        subtitle_text=subtitle,
                        metric_type="left_on_the_bench",
                    )
                )
                elements.append(self.spacer_quarter_inch)
            elements.append(self.add_page_break())

    def generate_pdf(self, filename_with_path: Path, line_chart_data_list: List[List[Any]]) -> Path:
        logger.debug("Generating report PDF.")

        elements: List[Flowable] = []
        # doc = SimpleDocTemplate(filename_with_path, pagesize=LETTER, rightMargin=25, leftMargin=25, topMargin=10,
        #                         bottomMargin=10)
        doc = SimpleDocTemplate(
            str(filename_with_path),
            pagesize=LETTER,
            rightMargin=25,
            leftMargin=25,
            topMargin=10,
            bottomMargin=10,
            initialFontName=self.font,
            initialFontSize=12,
        )
        doc.pagesize = portrait(LETTER)

        # document title
        elements.append(self.report_title)
        elements.append(self.spacer_tenth_inch)
        donate_header_data = [[
            Paragraph(
                "Hope you are enjoying the weekly reports! Please let me know if you find anything that looks off",
                self.text_style_italics),
            # self.get_img(
            #     "resources/images/donate.png",
            #     hyperlink="https://www.paypal.com/cgi-bin/webscr?cmd=_donations&business=VZZCNLRHH9BQS"
            # )
        ]]
        elements.append(Table(donate_header_data, colWidths=[4.65 * inch, 1.00 * inch], style=self.header_style))
        elements.append(self.spacer_tenth_inch)

        elements.append(self.add_page_break())

        # standings
        standings_subtitle_text = (
            f"Final regular season standings (through week {self.num_regular_season_weeks}). Playoff and consolation "
            f"games do not count toward the standings."
            if self.is_postseason_report
            else None
        )
        if self.settings.report_settings.league_standings_bool:
            # update standings style to vertically justify all rows
            standings_style = deepcopy(self.style)
            standings_style.add("VALIGN", (0, 0), (-1, -1), "MIDDLE")

            if self.report_data.has_divisions:
                self.standings_headers[0].insert(4, "Division")
                original_font_size = deepcopy(self.font_size)
                self.font_size -= 2

                division_standings_list = []
                division_count = 1

                for division in self.report_data.data_for_current_division_standings:
                    table_subtitle = None
                    if division_count == 1:
                        table_title = "League Standings"
                        table_subtitle = standings_subtitle_text
                        table_footer = None
                    elif division_count == len(self.report_data.data_for_current_division_standings):
                        table_title = None
                        table_footer = "† Division Leaders"
                    else:
                        table_title = None
                        table_footer = None

                    table_header = (
                        self.report_data.divisions[division[0][-1]]
                        if self.report_data.divisions
                        else f"Division {division_count}"
                    )

                    division_table = self.create_section(
                        table_title,
                        "metrics",
                        self.standings_headers,
                        [team[:-1] for team in division],
                        standings_style,
                        standings_style,
                        self.widths_11_cols_no_1,
                        subtitle_text=table_subtitle,
                        header_text=table_header,
                        footer_text=table_footer,
                        metric_type="standings",
                    )

                    division_standings_list.append(division_table)
                    division_standings_list.append(self.spacer_tenth_inch)
                    division_count += 1

                self.font_size = original_font_size
                standings = KeepTogether(division_standings_list)

            else:
                standings = self.create_section(
                    "League Standings",
                    "metrics",
                    self.standings_headers,
                    self.report_data.data_for_current_standings,
                    standings_style,
                    standings_style,
                    self.widths_10_cols_no_1,
                    subtitle_text=standings_subtitle_text,
                    metric_type="standings",
                )
            elements.append(standings)
            elements.append(self.spacer_tenth_inch)

        if self.settings.report_settings.league_playoff_probs_bool and self.playoff_slots > 0:
            # update playoff probabilities style to make playoff teams green
            playoff_probs_style = deepcopy(self.style)
            playoff_probs_style.add("TEXTCOLOR", (0, 1), (-1, self.playoff_slots), colors.green)
            playoff_probs_style.add("FONT", (0, 1), (-1, -1), self.font)
            if self.report_data.has_divisions:
                self.playoff_probs_headers[0].insert(3, "Division")
                playoff_probs_style.add("FONTSIZE", (0, 0), (-1, -1), self.font_size - 4)
                self.widths_n_cols_no_1 = [
                    1.35 * inch,
                    0.90 * inch,
                    0.75 * inch,
                    0.75 * inch,
                    0.50 * inch,
                    0.50 * inch,
                ] + [round(3.4 / self.playoff_slots, 2) * inch] * self.playoff_slots

            data_for_playoff_probs = self.report_data.data_for_playoff_probs
            team_num = 1
            if data_for_playoff_probs:
                for team in data_for_playoff_probs:
                    prob_ndx = 3
                    if self.report_data.has_divisions:
                        prob_ndx = 4
                    # if float(team[prob_ndx].split("%")[0]) == 100.00 and int(team[prob_ndx + 1].split(" ")[0]) == 0:
                    if float(team[prob_ndx].split("%")[0]) == 100.00:
                        playoff_probs_style.add("TEXTCOLOR", (0, team_num), (-1, team_num), colors.darkgreen)
                        playoff_probs_style.add("FONT", (0, team_num), (-1, team_num), self.font_bold_italic)

                    if (
                        (int(team[prob_ndx + 1].split(" ")[0]) + int(self.week_for_report))
                        > self.num_regular_season_weeks
                    ) or (float(team[prob_ndx].split("%")[0]) == 0.00):
                        playoff_probs_style.add(
                            "TEXTCOLOR", (prob_ndx + 1, team_num), (prob_ndx + 1, team_num), colors.red
                        )

                        if float(team[prob_ndx].split("%")[0]) == 0.00:
                            playoff_probs_style.add("TEXTCOLOR", (0, team_num), (-1, team_num), colors.darkred)
                            playoff_probs_style.add("FONT", (0, team_num), (-1, team_num), self.font_bold_italic)

                    team_num += 1

            # playoff probabilities
            if data_for_playoff_probs:
                num_playoff_simulations = (
                    int(self.playoff_prob_sims)
                    if self.playoff_prob_sims is not None
                    else self.settings.num_playoff_simulations
                )

                if self.report_data.has_divisions:
                    subtitle_text_for_divisions = (
                        "\nProbabilities account for division winners in addition to overall win/loss/tie record."
                    )

                    if self.settings.num_playoff_slots_per_division > 1:
                        footer_text_for_divisions_with_extra_qualifiers = (
                            "<br></br>"
                            "&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;"
                            "‡ Predicted Division Qualifiers"
                        )
                    else:
                        footer_text_for_divisions_with_extra_qualifiers = ""

                    footer_text_for_divisions = (
                        f"† Predicted Division Leaders{footer_text_for_divisions_with_extra_qualifiers}"
                    )
                else:
                    subtitle_text_for_divisions = ""
                    footer_text_for_divisions = None

                elements.append(
                    self.create_section(
                        "Playoff Probabilities",
                        "metrics",
                        self.playoff_probs_headers,
                        data_for_playoff_probs,
                        playoff_probs_style,
                        playoff_probs_style,
                        self.widths_n_cols_no_1,
                        subtitle_text=(
                            f"Playoff probabilities were calculated using {num_playoff_simulations:,} Monte Carlo "
                            f"simulations to predict team performances through the end of the regular fantasy season."
                            f"{subtitle_text_for_divisions}"
                        ),
                        metric_type="playoffs",
                        footer_text=footer_text_for_divisions,
                    )
                )

        if self.settings.report_settings.league_playoff_results_bool and self.report_data.data_for_playoff_results:
            elements.append(self.create_playoff_results_section(self.report_data.data_for_playoff_results))

        if (
            self.settings.report_settings.league_standings_bool
            or self.settings.report_settings.league_playoff_probs_bool
            or (self.settings.report_settings.league_playoff_results_bool and self.is_postseason_report)
        ):
            elements.append(self.add_page_break())

        if self.settings.report_settings.league_median_standings_bool:
            # update median standings style to italicize ranking column
            median_standings_style = deepcopy(self.style)
            median_standings_style.add("FONT", (3, 1), (3, -1), self.font_italic)
            median_standings_style.add("FONTSIZE", (0, 0), (-1, -1), self.font_size - 4)

            # median standings
            elements.append(
                self.create_section(
                    "League Median Matchup Standings",
                    "metrics",
                    self.median_standings_headers,
                    [team[:-1] for team in self.data_for_median_standings],
                    median_standings_style,
                    None,
                    self.widths_07_cols_no_2,
                    metric_type="median_standings",
                    subtitle_text=(
                        "League standings when every team plays against the league median score each week.<br/>"
                    ),
                    subsubtitle_text=(
                        f"FINAL REGULAR SEASON STANDINGS (THROUGH WEEK {self.num_regular_season_weeks})"
                        if self.is_postseason_report
                        else f"WEEK {self.week_for_report} LEAGUE MEDIAN SCORE: {self.data_for_median_standings[0][-1]}"
                    ),
                )
            )
            elements.append(self.spacer_twentieth_inch)
            elements.append(self.add_page_break())

        if self.settings.report_settings.league_power_rankings_bool:
            # power ranking
            elements.append(
                self.create_section(
                    "Team Power Rankings",
                    "metrics",
                    self.power_ranking_headers,
                    self.data_for_power_rankings,
                    self.style,
                    self.style_tied_power_rankings,
                    self.widths_04_cols_no_1,
                    tied_metric=self.report_data.ties_for_power_rankings > 0,
                    metric_type="power_ranking",
                    subtitle_text="Average of weekly score, coaching efficiency and luck ranks.",
                )
            )
            elements.append(self.spacer_twentieth_inch)

        if self.settings.report_settings.league_z_score_rankings_bool:
            # z-scores (if week 3 or later, once meaningful z-scores can be calculated)
            if self.data_for_z_scores:
                elements.append(
                    self.create_section(
                        "Team Z-Score Rankings",
                        "metrics",
                        self.zscores_headers,
                        self.data_for_z_scores,
                        self.style,
                        None,
                        self.widths_04_cols_no_1,
                        tied_metric=False,
                        metric_type="z_score",
                        subtitle_text=[
                            "Measure of standard deviations away from mean for a score. Shows teams performing ",
                            "above or below their normal scores for the current week.  See <a href = "
                            "'https://en.wikipedia.org/wiki/Standard_score' color='blue'>Standard Score</a>.",
                        ],
                    )
                )

        if (
            self.settings.report_settings.league_power_rankings_bool
            or self.settings.report_settings.league_z_score_rankings_bool
        ):
            elements.append(self.add_page_break())

        if self.settings.report_settings.league_score_rankings_bool:
            # scores
            elements.append(
                self.create_section(
                    "Team Score Rankings",
                    "metrics",
                    self.scores_headers,
                    self.data_for_scores,
                    self.style,
                    self.style_tied_scores,
                    self.widths_05_cols_no_1,
                    tied_metric=self.report_data.ties_for_scores > 0,
                    metric_type="scores",
                )
            )
            elements.append(self.spacer_twentieth_inch)

        if self.settings.report_settings.league_coaching_efficiency_rankings_bool:
            # coaching efficiency
            elements.append(
                self.create_section(
                    "Team Coaching Efficiency Rankings",
                    "metrics",
                    self.efficiency_headers,
                    self.data_for_coaching_efficiency,
                    self.style,
                    self.style_tied_efficiencies,
                    self.widths_05_cols_no_1,
                    # TODO: find better pattern for player points retrieval instead of passing around a class method
                    #  object
                    # tied_metric=((self.report_data.ties_for_coaching_efficiency > 0) and
                    #              (self.report_data.league.player_data_by_week_function is not None)),
                    tied_metric=self.report_data.ties_for_coaching_efficiency > 0,
                    metric_type="coaching_efficiency",
                )
            )
            elements.append(self.spacer_twentieth_inch)

        if self.settings.report_settings.league_luck_rankings_bool:
            # luck
            elements.append(
                self.create_section(
                    "Team Luck Rankings",
                    "metrics",
                    self.luck_headers,
                    self.data_for_luck,
                    self.style,
                    self.style_tied_luck,
                    # self.widths_5_cols_1,
                    self.widths_06_cols_no_3,
                    tied_metric=self.report_data.ties_for_luck > 0,
                    metric_type="luck",
                )
            )

        if (
            self.settings.report_settings.league_score_rankings_bool
            or self.settings.report_settings.league_coaching_efficiency_rankings_bool
            or self.settings.report_settings.league_luck_rankings_bool
        ):
            elements.append(self.add_page_break())

        if self.settings.report_settings.league_optimal_score_rankings_bool:
            # optimal scores
            elements.append(
                self.create_section(
                    "Team Optimal Score Rankings",
                    "metrics",
                    self.optimal_scores_headers,
                    self.data_for_optimal_scores,
                    self.style,
                    self.style,
                    self.widths_05_cols_no_1,
                )
            )
            elements.append(self.spacer_twentieth_inch)
            elements.append(self.add_page_break())

        if self.settings.report_settings.league_bad_boy_rankings_bool:
            # bad boy rankings
            elements.append(
                self.create_section(
                    "Bad Boy Rankings",
                    "metrics",
                    self.bad_boy_headers,
                    self.data_for_bad_boy_rankings,
                    self.style,
                    self.style_tied_bad_boy,
                    self.widths_06_cols_no_2,
                    tied_metric=self.report_data.ties_for_bad_boy_rankings > 0,
                    metric_type="bad_boy",
                )
            )
            elements.append(self.spacer_twentieth_inch)

        if self.settings.report_settings.league_beef_rankings_bool:
            # beef rankings
            elements.append(
                self.create_section(
                    "Beef Rankings",
                    "metrics",
                    self.beef_headers,
                    self.data_for_beef_rankings,
                    self.style_left_align_right_col,
                    self.style_tied_beef,
                    self.widths_04_cols_no_2,
                    tied_metric=self.report_data.ties_for_beef_rankings > 0,
                    metric_type="beef",
                    subtitle_text=[
                        "Team Beef Ranking is measured in TABBUs (Trimmed And Boneless Beef Units). "
                        "One TABBU is currently established as 500 lbs.",
                        "TABBU derivation stems from academic research done for the beef industry found <a href = "
                        "'https://extension.tennessee.edu/publications/Documents/PB1822.pdf' color='blue'>here</a>.",
                    ],
                )
            )

        if self.settings.report_settings.league_high_roller_rankings_bool:
            # high roller rankings
            elements.append(
                self.create_section(
                    "High Roller Rankings",
                    "metrics",
                    self.high_roller_headers,
                    self.data_for_high_roller_rankings,
                    self.style,
                    self.style_tied_high_roller,
                    self.widths_06_cols_no_4,
                    tied_metric=self.report_data.ties_for_high_roller_rankings > 0,
                    metric_type="high_roller",
                    sesqui_max_chars_col_ndxs=[4],  # increased allowed max chars of "Worst Violation" column
                )
            )
            elements.append(self.spacer_twentieth_inch)

        if (
            self.settings.report_settings.league_bad_boy_rankings_bool
            or self.settings.report_settings.league_beef_rankings_bool
            or self.settings.report_settings.league_high_roller_rankings_bool
        ):
            elements.append(self.add_page_break())

        if self.settings.report_settings.league_weekly_top_scorers_bool:
            weekly_top_scorers_title_str = "Weekly Top Scorers"
            weekly_top_scorers_page_title = self.create_title(
                "<i>" + weekly_top_scorers_title_str + "</i>",
                element_type="chart",
                anchor="<a name = page.html#" + str(self.toc.get_current_anchor()) + "></a>",
            )
            elements.append(weekly_top_scorers_page_title)

            # weekly top scorers
            elements.append(
                self.create_section(
                    "Weekly Top Scorers",
                    "top_performers",
                    self.weekly_top_scorer_headers,
                    self.data_for_season_weekly_top_scorers,
                    self.style_no_highlight,
                    self.style_no_highlight,
                    self.widths_04_cols_no_1,
                    metric_type="top_scorers",
                )
            )
            elements.append(self.spacer_twentieth_inch)

        if self.settings.report_settings.league_weekly_low_scorers_bool:
            weekly_low_scorers_title_str = "Weekly Low Scorers"
            weekly_low_scorers_page_title = self.create_title(
                "<i>" + weekly_low_scorers_title_str + "</i>",
                element_type="chart",
                anchor="<a name = page.html#" + str(self.toc.get_current_anchor()) + "></a>",
            )
            elements.append(weekly_low_scorers_page_title)

            # weekly low scorers
            elements.append(
                self.create_section(
                    "Weekly Low Scorers",
                    "top_performers",
                    self.weekly_top_scorer_headers,
                    self.data_for_season_weekly_low_scorers,
                    self.style_no_highlight,
                    self.style_no_highlight,
                    self.widths_04_cols_no_1,
                    metric_type="top_scorers",
                )
            )
            elements.append(self.spacer_twentieth_inch)

        if self.settings.report_settings.league_weekly_highest_ce_bool:
            weekly_highest_ce_title_str = "Weekly Highest Coaching Efficiency"
            weekly_highest_ce_page_title = self.create_title(
                "<i>" + weekly_highest_ce_title_str + "</i>",
                element_type="chart",
                anchor="<a name = page.html#" + str(self.toc.get_current_anchor()) + "></a>",
            )
            elements.append(weekly_highest_ce_page_title)

            # weekly highest coaching efficiency
            elements.append(
                self.create_section(
                    "Weekly Highest Coaching Efficiency",
                    "top_performers",
                    self.weekly_highest_ce_headers,
                    self.data_for_season_weekly_highest_ce,
                    self.style_no_highlight,
                    self.style_no_highlight,
                    self.widths_04_cols_no_1,
                    metric_type="highest_ce",
                )
            )

        if (
            self.settings.report_settings.league_weekly_top_scorers_bool
            or self.settings.report_settings.league_weekly_low_scorers_bool
            or self.settings.report_settings.league_weekly_highest_ce_bool
        ):
            elements.append(self.add_page_break())

        # season-to-date player stats across the whole league
        self.create_season_player_stats_pages(elements)

        if self.settings.report_settings.league_time_series_charts_bool:
            series_names = line_chart_data_list[0]
            points_data = line_chart_data_list[2]
            efficiency_data = line_chart_data_list[3]
            luck_data = line_chart_data_list[4]

            # Remove any zeros from coaching efficiency to make table prettier
            for team in efficiency_data:
                week_index = 0
                for week in team:
                    if len(team) > 1:
                        if week[1] == 0.0:
                            del team[week_index]

                    if week[1] == "DQ":
                        week[1] = 0.0

                    week_index += 1

            # create line charts for points, coaching efficiency, and luck
            charts_time_series_page_title_str = "Time Series Charts"
            charts_time_series_page_title = self.create_title(
                "<i>" + charts_time_series_page_title_str + "</i>",
                element_type="chart",
                anchor="<a name = page.html#" + str(self.toc.get_current_anchor()) + "></a>",
            )
            self.toc.add_toc_entry(charts_time_series_page_title_str, "charts")
            elements.append(charts_time_series_page_title)
            elements.append(
                KeepTogether(
                    self.create_line_chart(
                        points_data,
                        len(points_data[0]),
                        series_names,
                        "Weekly Points",
                        "Weeks",
                        "Fantasy Points",
                        10.00,
                    )
                )
            )
            elements.append(self.spacer_twentieth_inch)
            # NOTE: MUST USE POINTS DATA FOR COACHING EFFICIENCY DATA LENGTH ARGUMENT IN THE EVENT OF DQs
            elements.append(
                KeepTogether(
                    self.create_line_chart(
                        efficiency_data,
                        len(points_data[0]),
                        series_names,
                        "Weekly Coaching Efficiency",
                        "Weeks",
                        "Coaching Efficiency (%)",
                        10.00,
                    )
                )
            )
            elements.append(self.spacer_twentieth_inch)
            elements.append(
                KeepTogether(
                    self.create_line_chart(
                        luck_data, len(luck_data[0]), series_names, "Weekly Luck", "Weeks", "Luck (%)", 20.00
                    )
                )
            )
            elements.append(self.spacer_tenth_inch)
            elements.append(self.add_page_break())

        if any(
            [
                self.settings.report_settings.team_points_by_position_charts_bool,
                self.settings.report_settings.team_boom_or_bust_bool,
                self.settings.report_settings.team_season_player_contributions_bool,
                self.settings.report_settings.team_bad_boy_stats_bool,
                self.settings.report_settings.team_beef_stats_bool,
                self.settings.report_settings.team_high_roller_stats_bool,
            ]
        ):
            # dynamically build additional pages for individual team stats
            self.create_team_stats_pages(
                elements, self.data_for_weekly_points_by_position, self.data_for_season_average_team_points_by_position
            )

        # add appendix for metrics
        elements.append(self.appendix.get_appendix())
        elements.append(self.add_page_break())
        self.toc.add_appendix("Appendix I: Rankings & Metrics")

        # insert table of contents after report title and spacer
        toc_elements = self.toc.get_toc()
        toc_elements.reverse()  # reverse toc tables so that they are inserted in the correct order

        for toc in toc_elements:
            elements.insert(4, toc)

        # elements.append(self.report_footer_title)
        # elements.append(self.report_footer)

        # build pdf
        logger.info(f"generating PDF ({str(filename_with_path).split('/')[-1]})...")
        # doc.build(elements, onFirstPage=self.add_page_number, onLaterPages=self.add_page_number)
        doc.build(elements, onLaterPages=self.add_page_number)

        return Path(doc.filename)


# noinspection PyTypeChecker
class TableOfContents(object):
    def __init__(self, settings: AppSettings, font, font_size):
        self.settings: AppSettings = settings

        self.toc_col_widths = [5.00 * inch, 0.75 * inch]

        self.toc_line_height = 0.15 * inch
        self.toc_section_spacer_row_height = 0.05 * inch

        self.toc_font_size = font_size - 4

        self.toc_section_header_style_left = ParagraphStyle(
            name="tocl", alignment=TA_LEFT, fontSize=self.toc_font_size, fontName=font
        )
        self.toc_section_header_style_right = ParagraphStyle(
            name="tocr", alignment=TA_RIGHT, fontSize=self.toc_font_size, fontName=font
        )

        self.toc_style_left = ParagraphStyle(name="tocl", alignment=TA_LEFT, fontSize=self.toc_font_size, fontName=font)
        self.toc_style_right = ParagraphStyle(
            name="tocr", alignment=TA_RIGHT, fontSize=self.toc_font_size, fontName=font
        )

        self.toc_anchor = 0

        # start on page 2 since table of contents is on first page
        self.toc_page = 1

        self.toc_entries_for_sections: Dict[str, List[List[Paragraph]]] = {}

        toc_entries_by_table = {
            "metrics": [
                "league_standings_bool",
                "league_playoff_probs_bool",
                "league_playoff_results_bool",
                "league_median_standings_bool",
                "league_power_rankings_bool",
                "league_z_score_rankings_bool",
                "league_score_rankings_bool",
                "league_coaching_efficiency_rankings_bool",
                "league_luck_rankings_bool",
                "league_optimal_score_rankings_bool",
                "league_bad_boy_rankings_bool",
                "league_beef_rankings_bool",
                "league_high_roller_rankings_bool",
            ],
            "top_performers": [
                "league_weekly_top_scorers_bool",
                "league_weekly_low_scorers_bool",
                "league_weekly_highest_ce_bool",
            ],
            "season_player_stats": [
                "league_most_traveled_players_bool",
                "league_left_on_the_bench_bool",
            ],
            "charts": ["league_time_series_charts_bool"],
            "teams": [
                "team_points_by_position_charts_bool",
                "team_boom_or_bust_bool",
                "team_season_player_contributions_bool",
                "team_bad_boy_stats_bool",
                "team_beef_stats_bool",
                "team_high_roller_stats_bool",
            ],
        }

        for table_name, table_entries in toc_entries_by_table.items():
            has_table_feature = False
            for table_entry in table_entries:
                if getattr(self.settings.report_settings, table_entry):
                    has_table_feature = True

            if has_table_feature:
                self.toc_entries_for_sections[table_name] = self._format_toc_section_header(
                    table_name.replace("_", " ").title()
                )

        self.toc_entries_for_appendix_section = self._format_toc_section_header("Appendices")

    def add_toc_page(self, pages_to_add: int = 1) -> None:
        self.toc_page += pages_to_add

    @staticmethod
    def _format_toc_entry_section_key(title: str) -> str:
        return title.replace(" ", "_").lower()

    @staticmethod
    def _format_toc_entries_for_section_attribute(title: str) -> str:
        return f"toc_entries_for_{title}_section"

    def _format_toc_section_header(self, header_text: str) -> List[List[Paragraph]]:
        return [
            [
                Paragraph(f"<b><i>{header_text}</i></b>", self.toc_section_header_style_left),
                # "",
                Paragraph("<b><i>Page</i></b>", self.toc_section_header_style_right),
            ]
        ]

    def _format_toc_entry(self, text: str, color: str = "blue") -> List[Paragraph]:
        return [
            Paragraph(
                f"<a href = #page.html#{self.toc_anchor} color={color}><b><u>{text}</u></b></a>", self.toc_style_left
            ),
            Paragraph(str(self.toc_page), self.toc_style_right),
        ]

    def add_toc_entry(
        self,
        title: str,
        section_key: str,
        color: Optional[str] = None,
        truncate_title: bool = False,
        team_page: Optional[int] = None,
    ) -> None:
        if truncate_title:
            max_data_chars = self.settings.report_settings.max_data_chars
            title = (
                f"{truncate_cell_for_display(title, max_data_chars, sesqui_max_chars=True)}"
                f"{f' (Part {team_page})' if team_page else ''}"
            )

        toc_section = self._format_toc_entry(title, color) if color else self._format_toc_entry(title)

        self.toc_entries_for_sections[section_key].append(toc_section)
        self.toc_anchor += 1

    def add_appendix(self, title: str) -> None:
        appendix_section = self._format_toc_entry(title)
        self.toc_entries_for_appendix_section.append(appendix_section)
        self.toc_anchor += 1

    def get_current_anchor(self) -> int:
        return self.toc_anchor

    # noinspection DuplicatedCode
    def get_toc(self) -> List[Table]:
        """Retrieve Table of Contents comprised of multiple sections."""

        tables = []
        for toc_section, toc_section_entries in self.toc_entries_for_sections.items():
            row_heights: List = [self.toc_line_height] * len(toc_section_entries)

            toc_section_entries.append([Paragraph(""), Paragraph("")])
            row_heights.append(self.toc_section_spacer_row_height)

            tables.append(
                Table(
                    toc_section_entries,
                    colWidths=self.toc_col_widths,
                    rowHeights=row_heights,
                    style=TableStyle(
                        [
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                            (
                                "ROWBACKGROUNDS",
                                (0, 0),
                                (-1, -1),
                                [colors.white, colors.whitesmoke],
                            ),  # alternate row colors
                            ("BACKGROUND", (0, -1), (-1, -1), colors.white),  # make the ending spacer row white
                        ]
                    ),
                )
            )

        return tables


class Appendix(object):
    def __init__(self, title, title_formatter, toc_anchor_getter, font_size, style):
        self.title = title
        self.title_formatter = title_formatter
        self.toc_anchor_getter = toc_anchor_getter
        self.font_size = font_size
        self.style = style
        self.entries = []
        self.entry_anchor_num = 1000

    def get_last_entry_anchor(self):
        return str(self.entry_anchor_num - 1)

    def add_entry(self, title, section_anchor, text):
        body_style: ParagraphStyle = deepcopy(self.style)
        body_style.fontSize = self.font_size // 2
        body_style.firstLineIndent = 1
        entry = Paragraph(
            """<para align=left>"""
            + """<a name = page.html#"""
            + str(self.entry_anchor_num)
            + """></a>"""
            + """<a href = #page.html#"""
            + section_anchor
            + """ color=blue><b><u>"""
            + title
            + """</u></b></a><br/></para><para>&nbsp;&nbsp;&nbsp;&nbsp;"""
            + text
            + """<br/></para>""",
            body_style,
        )
        self.entry_anchor_num += 1
        self.entries.append([entry])

    def get_appendix(self):
        title = self.title_formatter(
            self.title,
            title_width=7.75,
            element_type="section",
            anchor="<a name = page.html#" + str(self.toc_anchor_getter()) + "></a>",
        )
        self.entries.insert(0, [title])
        return Table(self.entries, colWidths=[7.75 * inch])
