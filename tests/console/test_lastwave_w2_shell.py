"""Last fixer wave W2: shell and Spend page source checks (QC FF-02, FF-03, FF-07, FF-11, FA11Y-02, A-30).

Static checks on the TypeScript sources; the behaviour was verified in a browser against a build.
"""

from __future__ import annotations

import re

from core import paths

SRC = paths.REPO_ROOT / "console" / "web" / "src"


def test_spend_is_dataset_independent_and_the_shell_swaps_the_band():
    registry = (SRC / "registry.tsx").read_text()
    spend = next(line for line in registry.splitlines() if 'id: "spend"' in line)
    assert 'datasetIndependent: "Real OpenRouter account spend: the same on every dataset.' in spend
    assert registry.count("datasetIndependent:") == 1  # every other page keeps its SYNTHETIC / MOCK band
    shell = (SRC / "shell" / "Shell.tsx").read_text()
    assert ('{dataset === "live" ? null : page?.datasetIndependent ? <IndependentBand text={page.datasetIndependent} /> '
            ': dataset === "demo" ? <SyntheticBand /> : <MockBand />}') in shell


def test_shortcut_list_comes_from_the_registry_and_names_review_commits():
    shell = (SRC / "shell" / "Shell.tsx").read_text()
    assert "PAGES.map((p) => p.hotkey)" in shell and "g then o w r a v d b j c i\"" not in shell
    assert "Review: commit the label" in shell


def test_titles_are_per_subpage():
    shell = (SRC / "shell" / "Shell.tsx").read_text()
    assert "subTitle(page.id, loc.segments)" in shell and "[page, dataset, loc.segments]" in shell


def test_spend_legend_does_not_rely_on_block_svgs_and_has_no_separators():
    chart = (SRC / "charts" / "spend.tsx").read_text()
    legend = chart[chart.index('aria-label="Legend"'):]
    assert '" · "' not in legend
    assert re.search(r'SWATCH_STYLE: CSSProperties = \{ display: "inline-block"', chart)
    assert "key usage ${fmtSpendUsd(last.v)}" in chart  # own precision, not the axis scale


def test_spend_refresh_keeps_focus_and_announces():
    page = (SRC / "pages" / "Spend.tsx").read_text()
    button = page[page.index("function RefreshButton"):page.index("function storeNote")]
    assert "aria-disabled={busy || undefined}" in button and "disabled={busy}" not in button
    assert "flash(`Spend: ${text}`)" in button
    assert "enabled: !unknownDataset" in page  # no request on an unknown ?ds=
    assert "ChUnavailable" not in page and "The figures below are from this fetch only" not in page
