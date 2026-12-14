"""QC sweep follow-ups: the copy fixes stay."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "console" / "web" / "src"


def test_interstitial_title_agrees_with_plural_names():
    src = (WEB / "ui" / "basics.tsx").read_text()
    assert "{what} would show arm, model and ground truth" in src
    assert "{what} shows" not in src


def test_two_scale_charts_split_and_flush_tables_stay_in_their_panel():
    chart = (WEB / "pages" / "ask" / "Chart.tsx").read_text()
    assert "scaleGroups" in chart and "ask-multiples" in chart
    css = (WEB / "pages" / "config" / "config.css").read_text()
    assert ".section--flush > .section-body > .table-wrap" in css
