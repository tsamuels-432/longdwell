import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { ApiError } from "./lib/api";
import { Shell } from "./shell/Shell";
import { ErrorBoundary } from "./ui/ErrorBoundary";
import "./styles/fonts.css";
import "./styles/tokens.css";
import "./styles/base.css";
import "./styles/shell.css";
import "./styles/ui.css";
import "./styles/charts.css";
import "./styles/pages.css";
import "./styles/phase2.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 15_000,
      refetchOnWindowFocus: false,
      // A dead ClickHouse is a state to show, not something to hammer: retry transport errors once.
      retry: (count, error) => !(error instanceof ApiError && (error.status === 503 || error.status === 404 || error.status === 400)) && count < 1,
    },
  },
});

// Settings → Default dataset: a tab that opens without a dataset in its URL starts on the chosen one.
// Once per tab, so switching back to LIVE (which has no `ds` in the URL) sticks. The server keeps the
// choice (so it holds in every browser); this browser's copy is only a fast first guess.
function applyDefaultDataset(want: string | null, from: string | null): void {
  const url = new URL(window.location.href);
  if ((url.searchParams.get("ds") ?? null) !== from) return; // the dataset was changed meanwhile: leave it
  if (want === "demo" || want === "smoke") url.searchParams.set("ds", want);
  else url.searchParams.delete("ds");
  if (url.href === window.location.href) return;
  window.history.replaceState(null, "", url);
  window.dispatchEvent(new PopStateEvent("popstate"));
}
try {
  const fresh = !sessionStorage.getItem("wsl.dsApplied") && !new URLSearchParams(window.location.search).has("ds");
  sessionStorage.setItem("wsl.dsApplied", "1");
  if (fresh) {
    const cached = localStorage.getItem("wsl.defaultDataset");
    const guessed = cached === "demo" || cached === "smoke" ? cached : null;
    applyDefaultDataset(guessed, null);
    void fetch("/api/ops/prefs", { headers: { Accept: "application/json" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((prefs: { default_dataset?: string } | null) => {
        const want = prefs?.default_dataset;
        if (!want) return;
        try {
          if (want === "live") localStorage.removeItem("wsl.defaultDataset");
          else localStorage.setItem("wsl.defaultDataset", want);
        } catch {
          /* storage blocked */
        }
        applyDefaultDataset(want, guessed);
      })
      .catch(() => undefined);
  }
} catch {
  /* storage blocked: the console opens on LIVE */
}

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <ErrorBoundary what="The console">
          <Shell />
        </ErrorBoundary>
      </QueryClientProvider>
    </StrictMode>,
  );
}
