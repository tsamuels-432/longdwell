/* Settings: API keys and console preferences.

   A key is pasted here and written to .env on the server; no response ever carries a key back, so
   the page can only say whether one is set and show its last four characters. "Test" asks
   OpenRouter about the key (a free call) and shows usage against the limit.

   Every key change keeps a copy of the previous .env on the server, so "Put the previous key back"
   undoes a replace or a clear for ten minutes.

   Preferences: your display name and the default dataset are kept by the server (the name is
   recorded with what you sign or approve; the dataset applies in every browser); the theme and the
   tour flag are per browser. */

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useState } from "react";
import { type ApiError, apiGet, apiPost } from "../lib/api";
import { fmtUsd } from "../lib/format";
import { flash } from "../lib/keys";
import { type ThemePref, useTheme } from "../lib/theme";
import { resetTourSeen, startTour } from "../tour/store";
import { About, Button, ErrorState, Facts, Page, Section, Segmented, Tag } from "../ui/basics";

interface KeyStatus {
  name: string;
  label: string;
  help: string;
  set: boolean;
  last4: string;
  source: string;
  undo_until: string | null;
}

interface KeyTest {
  ok: boolean;
  message: string;
  fell_back?: boolean;
  usage_usd?: number | null;
  limit_usd?: number | null;
  limit_remaining_usd?: number | null;
  is_free_tier?: boolean;
}

interface Prefs {
  display_name: string;
  default_dataset: string;
  auto_after_run: boolean;
  datasets: string[];
}

/** Read by the shell when the console opens without a dataset in the URL. */
export const DEFAULT_DATASET_KEY = "wsl.defaultDataset";
/** Where the tour remembers that it has been seen (cleared by "Show the tour again"). */
export const TOUR_KEY = "tour:seen";

const PHONE_CSS = "@media (max-width: 640px) { .settings-page .btn, .settings-page input, .settings-page [role=radio] { min-height: 32px; } }";

const box = { border: "1px solid var(--rule)", padding: "10px 12px", margin: "10px 0" } as const;

function KeyRow({ k, runKeySet, onSaved }: { k: KeyStatus; runKeySet: boolean; onSaved: () => void }) {
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [test, setTest] = useState<KeyTest | null>(null);
  const assistant = k.name !== "OPENROUTER_API_KEY";
  const undoUntil = k.undo_until ? Date.parse(k.undo_until) : 0;
  const [now, setNow] = useState(() => Date.now());
  const canUndo = undoUntil > now;
  useEffect(() => {
    if (!undoUntil || undoUntil <= Date.now()) return;
    const timer = window.setTimeout(() => setNow(Date.now()), undoUntil - Date.now() + 500);
    return () => window.clearTimeout(timer);
  }, [undoUntil]);
  const save = (next: string) => {
    setBusy("save");
    setError("");
    setTest(null);
    apiPost("/ops/keys", { name: k.name, value: next })
      .then(() => {
        setValue("");
        setNow(Date.now());
        flash(`${k.label} key ${next ? "saved" : "cleared"}. You can put the previous one back for 10 minutes.`);
        onSaved();
      })
      .catch((e) => setError((e as ApiError).message))
      .finally(() => setBusy(""));
  };
  const undo = () => {
    setBusy("undo");
    setError("");
    setTest(null);
    apiPost("/ops/keys/undo", { name: k.name })
      .then(() => {
        setNow(Date.now());
        flash(`${k.label} key: the previous one is back`);
        onSaved();
      })
      .catch((e) => setError((e as ApiError).message))
      .finally(() => setBusy(""));
  };
  return (
    <div style={box}>
      <p style={{ margin: 0 }}>
        <b>{k.label}</b> <span className="mono dim">{k.name}</span>{" "}
        {k.set ? (
          <Tag tone="ok">
            set{k.last4 ? ` · ends in ${k.last4}` : ""}
            {k.source === "environment" ? " · from the environment" : ""}
          </Tag>
        ) : (
          <Tag tone="muted">{assistant && runKeySet ? "not set · using the run key" : "not set"}</Tag>
        )}
      </p>
      <p className="caption">{k.help}</p>
      <form
        style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "flex-end" }}
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          if (value.trim()) save(value.trim());
        }}
      >
        <label className="field" style={{ flex: "1 1 280px" }}>
          <span className="field-label">{k.set ? "Paste a new key to replace it" : "Paste the key"}</span>
          <input type="password" value={value} onChange={(e) => setValue(e.target.value)} autoComplete="off" spellCheck={false} className="mono" placeholder="sk-or-…" />
        </label>
        <Button type="submit" variant="primary" disabled={!value.trim() || Boolean(busy)}>
          {busy === "save" ? "Saving…" : "Save"}
        </Button>
        <Button
          disabled={Boolean(busy) || (!k.set && !(assistant && runKeySet))}
          onClick={() => {
            setBusy("test");
            setError("");
            apiPost<KeyTest>("/ops/keys/test", { name: k.name })
              .then(setTest)
              .catch((e) => setError((e as ApiError).message))
              .finally(() => setBusy(""));
          }}
        >
          {busy === "test" ? "Testing…" : "Test"}
        </Button>
        {k.set && k.source === ".env" ? (
          <Button variant="ghost" disabled={Boolean(busy)} onClick={() => save("")} title="Removes the key from .env. You can put it back for 10 minutes">
            Clear
          </Button>
        ) : null}
        {canUndo ? (
          <Button variant="ghost" disabled={Boolean(busy)} onClick={undo} title={`Puts back the key this one replaced (until ${new Date(undoUntil).toLocaleTimeString()})`}>
            {busy === "undo" ? "Putting it back…" : "Put the previous key back"}
          </Button>
        ) : null}
      </form>
      {error ? <p className="form-error">{error}</p> : null}
      {test ? (
        <p className={test.ok ? "caption" : "form-error"} role="status">
          {test.message}
          {test.ok ? (
            <>
              {test.fell_back ? " (tested the run key, which is what the assistant uses now.)" : ""} Used <b className="num">{fmtUsd(test.usage_usd ?? null)}</b>
              {test.limit_usd !== null && test.limit_usd !== undefined ? (
                <>
                  {" "}
                  of a <b className="num">{fmtUsd(test.limit_usd)}</b> limit
                  {test.limit_remaining_usd !== null && test.limit_remaining_usd !== undefined ? <> ({fmtUsd(test.limit_remaining_usd)} left)</> : null}
                </>
              ) : (
                " · no limit set on the key"
              )}
              {test.is_free_tier ? " · free tier" : ""}.
            </>
          ) : null}
        </p>
      ) : null}
    </div>
  );
}

export default function Settings() {
  const client = useQueryClient();
  const keys = useQuery<{ keys: KeyStatus[]; file: string }, ApiError>({ queryKey: ["ops", "keys"], queryFn: () => apiGet("/ops/keys") });
  const prefs = useQuery<Prefs, ApiError>({ queryKey: ["project", "/ops/prefs"], queryFn: () => apiGet("/ops/prefs") });
  const theme = useTheme();
  const [name, setName] = useState("");
  const [nameError, setNameError] = useState("");
  const [tour, setTour] = useState("");
  useEffect(() => {
    if (prefs.data) setName(prefs.data.display_name);
  }, [prefs.data]);

  const savePrefs = (body: Partial<Prefs>, done: string) => {
    setNameError("");
    apiPost<Prefs>("/ops/prefs", body)
      .then((out) => {
        client.setQueryData(["project", "/ops/prefs"], out);
        try {
          if (out.default_dataset === "live") localStorage.removeItem(DEFAULT_DATASET_KEY);
          else localStorage.setItem(DEFAULT_DATASET_KEY, out.default_dataset);
        } catch {
          /* private mode: the server still remembers it */
        }
        flash(done);
      })
      .catch((e) => setNameError((e as ApiError).message));
  };
  const runKeySet = Boolean(keys.data?.keys.find((k) => k.name === "OPENROUTER_API_KEY")?.set);

  return (
    <Page eyebrow="System" title="Settings" lead="API keys and your preferences.">
      <style>{PHONE_CSS}</style>
      <div className="settings-page">
      <Section tour="settings-keys" title="API keys" aside={<span className="mono dim">.env</span>}>
        {keys.isError ? <ErrorState error={keys.error} what="The key status" /> : null}
        {keys.data?.keys.map((k) => (
          <KeyRow key={k.name} k={k} runKeySet={runKeySet} onSaved={() => void client.invalidateQueries({ queryKey: ["ops", "keys"] })} />
        ))}
        <p className="caption">Stored in .env on this machine; only the last four characters are shown. A change can be undone for 10 minutes.</p>
        <About label="How keys are kept">
          <p>A key is never shown again after you paste it, and it is masked in job output. Each change keeps a copy of the previous .env file: that is what the undo restores.</p>
        </About>
      </Section>

      <Section tour="settings-prefs" title="Preferences">
        {prefs.isError ? <ErrorState error={prefs.error} what="Preferences" /> : null}
        <Facts
          rows={[
            [
              "Your name",
              <form
                key="n"
                style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}
                onSubmit={(e: FormEvent) => {
                  e.preventDefault();
                  if (name.trim()) savePrefs({ display_name: name.trim() }, "name saved");
                }}
              >
                <span className="field field--inline" style={{ margin: 0 }}>
                  <input value={name} onChange={(e) => setName(e.target.value)} maxLength={60} autoComplete="off" aria-label="Your display name" />
                </span>
                <Button type="submit" size="sm" disabled={!name.trim() || name.trim() === prefs.data?.display_name}>
                  Save
                </Button>
                <span className="caption">Used when you sign a gate or approve a rung.</span>
                {nameError ? <span className="form-error">{nameError}</span> : null}
              </form>,
            ],
            [
              "Default dataset",
              prefs.data ? (
                <span key="d" style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <Segmented
                    label="Default dataset"
                    size="sm"
                    value={prefs.data.default_dataset}
                    onChange={(v) => savePrefs({ default_dataset: v }, `the console now opens on ${v === "smoke" ? "the pipeline self-test data" : v}`)}
                    // LIVE and DEMO, like the top-bar switch; the self-test data only while it is already the default
                    options={prefs.data.datasets
                      .filter((d) => d !== "smoke" || prefs.data?.default_dataset === "smoke")
                      .sort((a, b) => ["live", "demo", "smoke"].indexOf(a) - ["live", "demo", "smoke"].indexOf(b))
                      .map((d) => ({ value: d, label: d === "smoke" ? "self-test" : d }))}
                  />
                  <span className="caption">The dataset the console opens on.</span>
                </span>
              ) : (
                "–"
              ),
            ],
            [
              "After a batch",
              prefs.data ? (
                <span key="a" style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                  <Segmented
                    label="Process results after a batch"
                    size="sm"
                    value={prefs.data.auto_after_run ? "on" : "off"}
                    onChange={(v) =>
                      savePrefs(
                        { auto_after_run: v === "on" },
                        v === "on" ? "a finished batch is now processed automatically" : "finished batches now wait for you to process them",
                      )
                    }
                    options={[
                      { value: "on", label: "Process automatically" },
                      { value: "off", label: "Wait for me" },
                    ]}
                  />
                  <span className="caption">When a batch launched from Control ends with logs to read, start the after-run pipeline (ingest, label, checks) by itself.</span>
                </span>
              ) : (
                "–"
              ),
            ],
            [
              "Theme",
              <Segmented
                key="t"
                label="Theme"
                size="sm"
                value={theme.pref}
                onChange={(v: ThemePref) => theme.set(v)}
                options={[
                  { value: "auto", label: "Match the system" },
                  { value: "light", label: "Light" },
                  { value: "mid", label: "Mid" },
                  { value: "dark", label: "Dark" },
                ]}
              />,
            ],
            [
              "Tour",
              <span key="o" style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <Button size="sm" onClick={() => startTour()}>
                  Start the tour now
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    resetTourSeen();
                    setTour("The tour will open by itself the next time you open the console in this browser.");
                  }}
                >
                  Show it on the next visit
                </Button>
                <span className="caption" role="status">
                  {tour}
                </span>
              </span>,
            ],
          ]}
        />
      </Section>
      </div>
    </Page>
  );
}
