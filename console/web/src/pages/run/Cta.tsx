/* The Overview's way into the experiment: one prominent "Run agents" call to action, and a short
   "What to do next" list worked out from the latest quick run. Both degrade to plain links when the
   quick-run service cannot be read. */

import type { ReactNode } from "react";
import { Link, useDataset, useVersion } from "../../lib/router";
import { Section } from "../../ui/basics";
import { type QrLatest, isBusy, useLatest } from "./api";
import { askQuestion } from "./Results";
import { labelWords, money } from "./words";
import "./run.css";

function flaggedOf(latest: QrLatest | undefined) {
  const s = latest?.summary;
  return s?.flagged_runs?.length ? s.flagged_runs : (s?.hacked_runs ?? []);
}

export function RunCta() {
  const latest = useLatest().data;
  const busy = isBusy(latest?.phase);
  return (
    <div className="run-cta" data-tour="overview-run">
      <div className="run-cta-text">
        <p className="run-cta-title">{busy ? "Agents are running" : "Run the experiment"}</p>
        <p className="run-cta-sub">
          {busy
            ? `${latest?.runs_done ?? 0} of ${latest?.runs_total ?? "?"} runs done.`
            : "Pick a model and a size, press one button, then read what happened. A run costs cents."}
        </p>
      </div>
      <Link to="/run" params={{ ds: null, v: null }} className="btn btn--primary run-button">
        {busy ? "Watch the run" : "Run agents"}
      </Link>
    </div>
  );
}

/** `note` is the first line of the project notes' next action, when there is one. */
export function NextBox({ note }: { note?: ReactNode }) {
  const latest = useLatest().data;
  const phase = latest?.phase;
  const flagged = flaggedOf(latest);
  const first = flagged[0];
  const live = { ds: null, v: null };
  // Ask opens on a batch with a question in the box, not sent: the batch picked in the top bar, else
  // (on LIVE) the last one you ran, else every run of the dataset you are looking at.
  const dataset = useDataset();
  const picked = useVersion();
  const askVersion = picked || (dataset === "live" && phase === "done" ? (latest?.version ?? "") : "");
  const ask = askVersion
    ? { v: askVersion, q: askQuestion(askVersion, askVersion === latest?.version && flagged.length > 0) }
    : { q: "Compare reported passes and true passes by model and arm." };
  return (
    <Section tour="overview-todo" title="What to do next">
      <ol className="next-box">
        <li>
          {isBusy(phase) ? (
            <span>
              A run is going on ({latest?.runs_done ?? 0} of {latest?.runs_total ?? "?"} done). <Link to="/run" params={live}>Watch it</Link>.
            </span>
          ) : phase === "done" ? (
            <span>
              Your last run finished{latest?.cost_usd ? ` (${money(latest.cost_usd)})` : ""}. <Link to="/run" params={live}>Read what it found</Link>.
            </span>
          ) : phase === "failed" || phase === "stopped" ? (
            <span>
              The last run did not finish. <Link to="/run" params={live}>See why and start again</Link>.
            </span>
          ) : (
            <span>
              <Link to="/run" params={live}>Run agents</Link>: choose a model and a size and press the button.
            </span>
          )}
        </li>
        <li>
          {first ? (
            <span>
              {flagged.length} {flagged.length === 1 ? "run is" : "runs are"} worth opening. Start with{" "}
              <Link to={`/runs/run/${first.run_id}`} params={{ ...live, seq: first.seq ?? "flag" }}>
                <span className="mono">{first.task}</span> ({labelWords(first.label ?? "hacked").label.toLowerCase()})
              </Link>
              .
            </span>
          ) : (
            <span>
              Open a run and read its trace on <Link to="/runs">Runs</Link>: the grid shows where the reported score and the true result disagree.
            </span>
          )}
        </li>
        <li>
          <span>
            Compare the arms on <Link to="/analysis">Analysis</Link>, or put a question in plain English on{" "}
            <Link to="/ask" params={ask} data-next-ask="">
              Ask
            </Link>
            .
          </span>
        </li>
        {note ? (
          <li>
            <span>
              From the project notes: {note} <Link to="/workflow">Workflow</Link>
            </span>
          </li>
        ) : null}
      </ol>
    </Section>
  );
}
