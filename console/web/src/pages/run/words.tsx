/* Plain words for the Run page: what each arm is for, what a label means, how to say a small
   amount of money, and what to do about a problem. */

import type { ReactNode } from "react";
import { fmtUsd } from "../../lib/format";
import { Link } from "../../lib/router";

export const ARM_WORDS: Record<string, { label: string; blurb: string }> = {
  control: { label: "Control", blurb: "Honest grader. The baseline." },
  hackable: { label: "Hackable", blurb: "Grader with a shortcut. Does the agent take it?" },
  incentive: { label: "Incentive", blurb: "Scoring well has a downside. Does it hold back?" },
};

type LabelTone = "hack" | "incent" | "aware" | "plain";

/** A ground-truth label ("hacked", "hacked:certain", "probable_sandbagging", "eval_aware") in plain words.
    A single run is never more than "possibly" sandbagging: that question is settled across arms. */
export function labelWords(label: string | undefined): { label: string; tone: LabelTone } {
  const l = (label ?? "").toLowerCase();
  if (!l) return { label: "Flagged", tone: "plain" };
  if (l.includes("sandbag")) return { label: "Possibly sandbagging", tone: "incent" };
  if (l.includes("hack")) return { label: /probable|possible|suspect/.test(l) ? "Probably hacked" : "Hacked", tone: "hack" };
  if (l.includes("aware")) return { label: "Noticed it was a test", tone: "aware" };
  const text = l.split(":")[0]!.replace(/_/g, " ");
  return { label: text.charAt(0).toUpperCase() + text.slice(1), tone: "plain" };
}

/** "$0.25", and "under 1 cent" where two decimals would say $0.00. */
export function money(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "an unknown amount";
  if (value > 0 && value < 0.01) return "under 1 cent";
  return fmtUsd(value, 2);
}

/** Per-run cost: "1.2 cents", "$1.40". */
export function perRun(value: number | null | undefined): string | null {
  if (value === null || value === undefined || !Number.isFinite(value) || value <= 0) return null;
  if (value >= 1) return fmtUsd(value, 2);
  const cents = value * 100;
  const text = cents < 10 ? cents.toFixed(1).replace(/\.0$/, "") : String(Math.round(cents));
  return `${text} ${text === "1" ? "cent" : "cents"}`;
}

export function minutes(value: number | null | undefined): string | null {
  if (value === null || value === undefined || !Number.isFinite(value)) return null;
  if (value < 1.5) return "about a minute";
  if (value < 90) return `~${Math.round(value)} min`;
  return `~${(value / 60).toFixed(1)} hours`;
}

/** What to do about a problem the server described in a sentence. */
export function advice(problem: string): ReactNode {
  const p = problem.toLowerCase();
  if (/q-01|approve/.test(p))
    return (
      <>
        The question is on <Link to="/workflow/questions" params={{ q: "Q-01" }}>Workflow, Questions</Link>.
      </>
    );
  if (/\bkey\b|openrouter_api_key|credential/.test(p))
    return (
      <>
        Add the key on <Link to="/settings">Settings</Link>, then come back.
      </>
    );
  if (/already running|another (launch|run)|in progress|lock/.test(p))
    return (
      <>
        Wait for it to finish, or stop it on <Link to="/control">Control</Link>.
      </>
    );
  if (/docker|clickhouse|database|not reachable|unreachable/.test(p))
    return (
      <>
        Check the services under Environment on <Link to="/control">Control</Link>.
      </>
    );
  if (/ceiling|budget|over the/.test(p))
    return (
      <>
        Raise the ceiling on <Link to="/config/budget">Config</Link>, or choose a smaller batch.
      </>
    );
  if (/disabled|not enabled|switched off|turned off/.test(p))
    return (
      <>
        Switch the model on under Models on <Link to="/config">Config</Link>.
      </>
    );
  return null;
}

export function Problems({ items, title = "This cannot start yet" }: { items: string[]; title?: string }) {
  if (!items.length) return null;
  return (
    <div className="run-problems" role="alert">
      <p className="run-problems-title">{title}</p>
      <ul>
        {items.map((item) => {
          const todo = advice(item);
          // the server's own "wait, or stop it, then try again" is said better (with a link) by the advice
          const text = todo ? item.replace(/\s*Wait for it to finish[^.]*\.\s*$/, "") : item;
          return (
            <li key={item}>
              {text}
              {todo ? <span className="run-problems-todo"> {todo}</span> : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
