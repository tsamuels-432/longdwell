/* The run count in the status bar. When it moves while you are looking (a batch finished, new runs
   were ingested), it says by how much for a few seconds, so a number that changed under you is not
   a surprise. A dataset switch is not news: `scope` is the dataset the count belongs to. */

import { useEffect, useRef, useState } from "react";

const SHOWN_MS = 12_000;

export function RunCount({ runs, scope }: { runs: number; scope: string }) {
  const last = useRef({ runs, scope });
  const [delta, setDelta] = useState(0);
  useEffect(() => {
    const before = last.current;
    last.current = { runs, scope };
    if (before.scope !== scope) {
      setDelta(0);
      return;
    }
    if (before.runs === runs) return;
    setDelta(runs - before.runs);
    const timer = window.setTimeout(() => setDelta(0), SHOWN_MS);
    return () => window.clearTimeout(timer);
  }, [runs, scope]);
  return (
    <span className="sb-dim" data-run-count="">
      {" "}
      · {runs.toLocaleString("en-US")} runs
      {delta ? (
        <span className="sb-fresh" role="status">
          {" "}
          {delta > 0 ? `+${delta.toLocaleString("en-US")}` : delta.toLocaleString("en-US")} just now
        </span>
      ) : null}
    </span>
  );
}
