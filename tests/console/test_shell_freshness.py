"""Shell and page wiring (source checks; the behaviour was checked in a browser):

* open pages refetch when /status says the data moved (backend QC #6);
* the status bar heads with the study gate and names side runs apart;
* a dataset switch on a run page lands on the new dataset's run list (researcher QC #15);
* Runs reads side runs from /runs/versions; Spend's cache key carries no dataset and names the
  AI query assistant; Integrity can re-probe grants; trace flag tooltips link their cited seqs."""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "console" / "web" / "src"
SHELL = (SRC / "shell" / "Shell.tsx").read_text()


def test_shell_refetches_the_dataset_when_status_moves():
    assert "status.data.data.watermark" in SHELL and "status.data.data.last_ended" in SHELL
    assert 'client.invalidateQueries({ queryKey: ["data", dataset], predicate: (q) => q.queryKey[2] !== "/status" })' in SHELL
    # the first status and a dataset switch are not a "change"
    assert "before.dataset !== dataset || before.mark === fresh" in SHELL


def test_status_bar_heads_with_the_eval_gate_and_names_dispatched_batches():
    assert "+{fmtSpend(spend.side_usd)} dispatched" in SHELL  # dispatched batches beside the gate figure, named in full in the tooltip
    assert "current Eval ceiling" in SHELL and "namesOf(ids, names)" in SHELL


def test_dataset_switch_on_a_run_page_goes_to_the_run_list():
    assert 'navigate(href("/runs/list"), { replace: true })' in SHELL
    assert "before.dataset === dataset || before.path !== loc.path || !oneRun" in SHELL
    assert "oneRun ? (" in SHELL  # no version picker on one run


def test_runs_reads_side_runs_from_versions():
    page = (SRC / "pages" / "Runs.tsx").read_text()
    assert "/analysis/meta" not in page and "AnalysisMeta" not in page


def test_spend_key_has_no_dataset_and_names_the_assistant():
    page = (SRC / "pages" / "Spend.tsx").read_text()
    assert 'const SPEND_KEY = ["spend", "/spend"] as const;' in page and 'useData<SpendData>' not in page
    assert '"/assistant/spend"' in page and "AI query assistant" in page
    assert "OPENROUTER_ASSISTANT_API_KEY" in page  # its own key is not part of the run key's usage


def test_integrity_can_reprobe_grants():
    page = (SRC / "pages" / "Integrity.tsx").read_text()
    assert 'apiGet<Grants>("/integrity/grants", { dataset, refresh: true })' in page and "Re-probe grants" in page


def test_flag_tooltip_links_cited_seqs():
    page = (SRC / "pages" / "RunDetail.tsx").read_text()
    assert "<Link to={window.location.pathname} params={{ seq: s }}" in page
