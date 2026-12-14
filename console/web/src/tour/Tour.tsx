/* The guided tour, drawn: a spotlight on the thing being explained and a card beside it.

   The card is a non-modal dialog. The page under it stays usable on purpose, because most steps end
   with something to try. It never traps focus; it takes focus when a step opens (so a screen
   reader reads the step) and gives it back when the tour closes.

     Next / Back         buttons, or the right and left arrow keys while focus is on the card or the page
     Esc                 closes the tour (never while a field is being typed in, or under the palette)
     Chapters            jump to any chapter (each with how long it takes to read)
     a missing target    the card moves to the centre and says why: the page is asking its blind-review
                         question, you have moved to another page, the address has nothing, or the
                         dataset has nothing for it yet
     Explain this page   the same card over one page's steps only: Next and Back never leave them, and
                         the tour does not move you off the tab or the filters you asked on

   The script is data (steps.ts); the logic is engine.ts; who opens it is store.ts. */

import { type CSSProperties, type ReactNode, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { hasAck } from "../lib/ack";
import { evalName } from "../lib/batchName";
import { ApiError, apiGet, useProject } from "../lib/api";
import { isPageFocus, isTyping, modalOpen } from "../lib/keys";
import { type Dataset, Link, changeDataset, href, navigate, setParams, useLoc } from "../lib/router";
import type { Gate, ProjectState, Question, Workflow } from "../lib/types";
import { pageFor } from "../registry";
import { Icon, Kbd } from "../ui/basics";
import {
  PHONE_WIDTH,
  explainLabel,
  fillRoute,
  isLast,
  paragraphs,
  placePopover,
  progressLabel,
  readResume,
  readScope,
  readTourParam,
  readingMinutes,
  resolveTarget,
  routeCovers,
  routeMatches,
  routeVariables,
  selectorFor,
  shouldAutostart,
  spotlightRect,
  stepIsAt,
  withoutTourParam,
} from "./engine";
import { STEPS, type TourState, closeTour, explainPage, goToChapter, nextStep, openAt, prevStep, startTour, useTour, widenScope } from "./store";
import { CHAPTERS } from "./steps";
import type { FlatStep, Placement, Rect, Size } from "./types";
import "./tour.css";

const MINUTES = CHAPTERS.map(readingMinutes);
const TOTAL_MINUTES = MINUTES.reduce((a, b) => a + b, 0);

function currentDataset(): Dataset {
  const ds = new URLSearchParams(window.location.search).get("ds");
  return ds === "demo" || ds === "smoke" ? ds : "live";
}

/* Values for `$name` route segments, looked up when a step opens. Each returns null when there is
   nothing to show (an empty dataset, or a view the console is holding back during a blind review):
   the step then waits on the page before it and says what would be there. Read-only. */
const LOOKUPS: Record<string, (dataset: Dataset) => Promise<string | null>> = {
  // a run to open: one where the reported score and the true score disagree if there is one, else any
  exampleRun: async (dataset) => {
    const ack = hasAck(dataset);
    for (const mismatch of [true, false]) {
      try {
        const out = await apiGet<{ rows: { run_id: string }[] }>("/runs", { dataset, limit: 1, mismatch, ack });
        if (out.rows[0]) return out.rows[0].run_id;
      } catch {
        return null;
      }
    }
    return null;
  },
  // a blind set to open: one with traces queued for review if there is one, else the first
  exampleSet: async (dataset) => {
    try {
      const out = await apiGet<{ sets: { blind_set: string; queue: number }[] }>("/review/sets", { dataset });
      return (out.sets.find((s) => s.queue > 0) ?? out.sets[0])?.blind_set ?? null;
    } catch {
      return null;
    }
  },
};

/* Whether the thing a `$name` segment names really exists, for a page you were already on when the
   step opened (a link with a mistyped run id, say). False only when the console says "not found":
   a refusal to show unblinded data, or a database that is down, is not that. Read-only. */
const EXISTS: Record<string, (dataset: Dataset, value: string) => Promise<boolean>> = {
  exampleRun: async (dataset, value) => {
    try {
      await apiGet(`/runs/${encodeURIComponent(value)}`, { dataset, ack: hasAck(dataset) });
      return true;
    } catch (error) {
      return !(error instanceof ApiError && (error.status === 404 || error.status === 400 || error.status === 422));
    }
  },
  exampleSet: async (dataset, value) => {
    try {
      const out = await apiGet<{ sets: { blind_set: string }[] }>("/review/sets", { dataset });
      return out.sets.some((s) => s.blind_set === value);
    } catch {
      return true;
    }
  },
};

/** `code` in backticks and [[keys]] in double brackets; everything else is plain text. */
function rich(text: string): ReactNode[] {
  return text.split(/(`[^`]+`|\[\[[^\]]+\]\])/g).map((part, i) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) return <code key={i}>{part.slice(1, -1)}</code>;
    if (part.startsWith("[[") && part.endsWith("]]")) return <Kbd key={i}>{part.slice(2, -2)}</Kbd>;
    return part;
  });
}

interface Anchor {
  /** pending: the page may still be loading, keep the card where it is. */
  status: "pending" | "none" | "found" | "missing";
  rect: Rect | null;
  /** The target is not there because the page is asking before it shows unblinded data (a blind
      review is open). `rect` is then the question's box, so the card points at it. */
  gated: boolean;
}

const GRACE_MS = 1500;
const LOADING_GRACE_MS = 20000;

function sameAnchor(a: Anchor, b: Anchor): boolean {
  if (a.status !== b.status || a.gated !== b.gated) return false;
  if (!a.rect || !b.rect) return a.rect === b.rect;
  return a.rect.left === b.rect.left && a.rect.top === b.rect.top && a.rect.width === b.rect.width && a.rect.height === b.rect.height;
}

/** Follow a step's target: where it is now, whether it is there at all. Re-measured on a slow
    timer and on every scroll and resize, so the spotlight stays on the target while the page loads,
    scrolls or changes under it. */
function useAnchor(step: FlatStep, card: { current: HTMLElement | null }): Anchor {
  const [anchor, setAnchor] = useState<Anchor>({ status: "pending", rect: null, gated: false });
  useEffect(() => {
    const started = performance.now();
    let shownFor: Element | null = null;
    let frame = 0;
    const update = (next: Anchor) => setAnchor((prev) => (sameAnchor(prev, next) ? prev : next));
    const measure = () => {
      const found = resolveTarget<HTMLElement>(
        step,
        (selector) => [...document.querySelectorAll<HTMLElement>(selector)],
        (el) => el.getClientRects().length > 0 && !card.current?.contains(el),
      );
      if (found.status === "none") {
        update({ status: "none", rect: null, gated: false });
        return;
      }
      // The page is asking its blind-review question instead of showing the target: point at the
      // question itself, so the card never sits on top of the button that answers it.
      // (Whatever of the target is there is only the page's frame: the content is being held back.)
      const gate = document.querySelector<HTMLElement>("#main .interstitial");
      if (found.status === "missing" && !gate) {
        shownFor = null;
        // a page that is still loading is given longer before the card says the target is not there
        const waited = performance.now() - started;
        const loading = document.querySelector("#main .loading, #main [data-loading]") !== null;
        update({ status: waited > (loading ? LOADING_GRACE_MS : GRACE_MS) ? "missing" : "pending", rect: null, gated: false });
        return;
      }
      const el = gate ?? (found.element as HTMLElement);
      if (shownFor !== el) {
        // bring it into view once, when it first appears
        shownFor = el;
        const box = el.getBoundingClientRect();
        // At phone width the card is a sheet over half the screen: bring the target to the top of the
        // page, so the sheet (which then goes to the bottom) does not sit on it.
        const phone = window.innerWidth < PHONE_WIDTH;
        if (phone && !gate) el.scrollIntoView({ block: "start", inline: "nearest" });
        else if (box.top < 48 || box.bottom > window.innerHeight - 32) el.scrollIntoView({ block: box.height > window.innerHeight * 0.6 ? "start" : "center", inline: "nearest" });
      }
      const r = el.getBoundingClientRect();
      update({ status: "found", rect: { left: r.left, top: r.top, width: r.width, height: r.height }, gated: gate !== null });
    };
    measure();
    const timer = window.setInterval(measure, 200);
    const onMove = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    };
    window.addEventListener("scroll", onMove, true);
    window.addEventListener("resize", onMove);
    return () => {
      window.clearInterval(timer);
      cancelAnimationFrame(frame);
      window.removeEventListener("scroll", onMove, true);
      window.removeEventListener("resize", onMove);
    };
    // one subscription per step: the step object is stable for an id
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step.id]);
  return anchor;
}

function viewportSize(): Size {
  return { width: window.innerWidth, height: window.innerHeight };
}

/** Where the step stands with its page.
      ok         on its page (or it has none)
      none       it needs an example (a run, a blind set) and the dataset has none to open
      notfound   you were already at an address of the right shape, and nothing exists there */
type Lookup = "ok" | "none" | "notfound";

function TourCard({ step, tour }: { step: FlatStep; tour: TourState }) {
  const { scope, range, stay } = tour;
  const card = useRef<HTMLElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const titleId = useId();
  const bodyId = useId();
  const menuId = useId();
  const [menu, setMenu] = useState(false);
  const [size, setSize] = useState<Size>({ width: 440, height: 320 });
  const [viewport, setViewport] = useState<Size>(viewportSize);
  const [lookup, setLookup] = useState<{ step: string; state: Lookup; arrived: boolean }>({ step: step.id, state: "ok", arrived: false });
  const anchor = useAnchor(step, card);
  const lastPlacement = useRef<Placement | null>(null);
  const loc = useLoc();
  /** Where this step took you, so "Back to this step's page" can return there. */
  const resolved = useRef<{ path: string; params: Record<string, string> | undefined } | null>(null);
  /** Page filters this step switched on, so they can be switched off again when it is left. */
  const applied = useRef<{ path: string; params: Record<string, string> } | null>(null);

  // Go to the step's page. Only when the step opens: after that you are free to wander.
  useEffect(() => {
    let cancelled = false;
    resolved.current = null;
    setLookup({ step: step.id, state: "ok", arrived: false });
    const finish = (state: Lookup) => {
      if (!cancelled) setLookup({ step: step.id, state, arrived: true });
    };
    const targetOnScreen = () => {
      const selector = selectorFor(step.target);
      if (!selector) return true;
      try {
        return [...document.querySelectorAll<HTMLElement>(selector)].some((el) => el.getClientRects().length > 0 && !card.current?.contains(el));
      } catch {
        return false;
      }
    };
    const go = async () => {
      if (!step.route) return finish("ok");
      const here = window.location.pathname;
      const dataset = currentDataset();
      const names = routeVariables(step.route);
      // "Explain this page" was asked right here, and this step is about this page or one above it
      // (the gate you have open, the tab you are on, the list with your filters): stay exactly here.
      // If what the step points at is not on this tab, it goes to its own page after all.
      const staying = stay !== null && stay === here && routeCovers(step.route, here) && targetOnScreen();
      let path = here;
      if (!staying && !stepIsAt(step, here)) {
        if (names.length) {
          const values: Record<string, string | null> = {};
          for (const name of names) values[name] = (await LOOKUPS[name]?.(dataset)) ?? null;
          if (cancelled) return;
          // nothing to open (an empty dataset, or the console is holding runs back): stay on the
          // page you are on, and the card says what would be there
          const filled = fillRoute(step.route, values);
          if (filled === null) return finish("none");
          path = filled;
        } else {
          path = step.route;
        }
      } else if (names.length && routeMatches(step.route, here)) {
        // already at an address of this shape: check that it names something real, so the card can
        // say "nothing at this address" and not "the dataset is empty"
        const want = step.route.split("/").filter(Boolean);
        const have = here.split("/").filter(Boolean);
        for (let i = 0; i < want.length; i += 1) {
          const name = want[i]!.startsWith("$") ? want[i]!.slice(1) : null;
          if (!name || !EXISTS[name]) continue;
          let value = have[i] ?? "";
          try {
            value = decodeURIComponent(value);
          } catch {
            /* a malformed escape: ask about the raw text */
          }
          const exists = await EXISTS[name](dataset, value);
          if (cancelled) return;
          if (!exists) return finish("notfound");
        }
      }
      const params = staying ? undefined : step.params;
      resolved.current = { path, params };
      const search = new URLSearchParams(window.location.search);
      const paramsSet = Object.entries(params ?? {}).every(([key, value]) => search.get(key) === value);
      if (params && Object.keys(params).length) applied.current = { path, params };
      if (path !== here || !paramsSet) navigate(href(path, params));
      finish("ok");
    };
    void go();
    return () => {
      cancelled = true;
      // Leave the page as you would have found it: a filter the step switched on is switched off
      // again, if you are still on that page and have not changed it yourself.
      const mine = applied.current;
      applied.current = null;
      if (mine && window.location.pathname === mine.path) {
        const search = new URLSearchParams(window.location.search);
        const updates: Record<string, null> = {};
        for (const [key, value] of Object.entries(mine.params)) if (search.get(key) === value) updates[key] = null;
        if (Object.keys(updates).length) setParams(updates);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step.id]);

  // Focus: into the card when a step opens, back to where it was when the tour closes.
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    return () => {
      if (previous && previous.isConnected && previous !== document.body) previous.focus({ preventScroll: true });
    };
  }, []);
  useEffect(() => {
    setMenu(false);
    card.current?.focus({ preventScroll: true });
    if (body.current) body.current.scrollTop = 0;
  }, [step.id]);

  useLayoutEffect(() => {
    const el = card.current;
    if (!el) return;
    const measure = () => setSize((prev) => (prev.width === el.offsetWidth && prev.height === el.offsetHeight ? prev : { width: el.offsetWidth, height: el.offsetHeight }));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    const onResize = () => setViewport(viewportSize());
    window.addEventListener("resize", onResize);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", onResize);
    };
  }, []);

  // Keys. Capture phase, like the shell's: decided before any page handler.
  const keys = useRef<(event: KeyboardEvent) => void>(() => undefined);
  keys.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    if (modalOpen()) return; // the palette or the shortcut list is on top
    const inCard = event.target instanceof Node && Boolean(card.current?.contains(event.target));
    if (event.key === "Escape") {
      if (menu) {
        event.preventDefault();
        setMenu(false);
        card.current?.focus({ preventScroll: true });
      } else if (!isTyping(event.target)) {
        event.preventDefault();
        closeTour();
      }
      return;
    }
    if (!inCard && !isPageFocus(event.target)) return;
    // The keys do exactly what the buttons do: at the end of an explained page the right arrow is
    // Done, and Back never leaves it.
    if (event.key === "ArrowRight") {
      event.preventDefault();
      if (isLast(STEPS, step.index) || (range !== null && step.index >= range.end)) closeTour();
      else nextStep();
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      prevStep();
    }
  };
  useEffect(() => {
    const listener = (event: KeyboardEvent) => keys.current(event);
    window.addEventListener("keydown", listener, true);
    return () => window.removeEventListener("keydown", listener, true);
  }, []);

  const spot = anchor.status === "found" && anchor.rect ? spotlightRect(anchor.rect, viewport) : null;
  let placement = placePopover(anchor.status === "found" ? anchor.rect : null, size, viewport);
  // while the page is still loading, stay where the card was rather than jumping to the centre and back
  if (anchor.status === "pending" && lastPlacement.current && !placement.side.startsWith("sheet")) placement = lastPlacement.current;
  lastPlacement.current = placement;
  const sheet = placement.side.startsWith("sheet");
  const style: CSSProperties | undefined = sheet ? undefined : { left: Math.round(placement.left), top: Math.round(placement.top) };

  const last = isLast(STEPS, step.index);
  const explaining = scope === "chapter" && range !== null;
  const rangeEnd = explaining && step.index >= range.end;
  const first = step.index === 0 || (explaining && step.index <= range.start);
  const label = explaining ? explainLabel(STEPS, step.index, range) : progressLabel(STEPS, step.index);
  const fraction = explaining ? (step.index - range.start + 1) / (range.end - range.start + 1) : (step.index + 1) / STEPS.length;
  const dataset = currentDataset();
  const action = step.action && step.action.kind === "dataset" && step.action.value !== dataset ? step.action : null;
  const state: Lookup = lookup.step === step.id ? lookup.state : "ok";
  const arrived = lookup.step === step.id && lookup.arrived;
  // on the step's own page, or held on the page "Explain this page" was asked on
  const home = !step.route || stepIsAt(step, loc.path) || (stay !== null && stay === loc.path && routeCovers(step.route, loc.path));
  const wandered = arrived && state === "ok" && !home;
  const gated = anchor.status === "found" && anchor.gated;
  const missing = anchor.status === "missing" || gated;
  const back = () => {
    const to = resolved.current ?? (step.route && !routeVariables(step.route).length ? { path: step.route, params: step.params } : null);
    if (to) navigate(href(to.path, to.params));
    card.current?.focus({ preventScroll: true });
  };

  return (
    <div className="tour" data-tour-open="">
      {spot ? (
        <div className="tour-spot" style={{ left: spot.left, top: spot.top, width: spot.width, height: spot.height }} aria-hidden="true" />
      ) : anchor.status === "pending" ? null : (
        <div className="tour-dim" aria-hidden="true" />
      )}
      <section
        ref={card}
        className={`tour-card tour-card--${placement.side}`}
        role="dialog"
        aria-modal="false"
        // the title is not drawn while the chapter list is open: the dialog is then named in words
        aria-labelledby={menu ? undefined : titleId}
        aria-label={menu ? "Guided tour: chapters" : undefined}
        aria-describedby={menu ? undefined : bodyId}
        tabIndex={-1}
        style={style}
        data-step={step.id}
        data-scope={explaining ? "page" : "all"}
        data-anchor={gated ? "gated" : anchor.status}
      >
        <header className="tour-head">
          <p className="tour-progress">{label}</p>
          <button type="button" className="tour-link" aria-expanded={menu} aria-controls={menuId} onClick={() => setMenu((open) => !open)}>
            Chapters
          </button>
          <button type="button" className="tour-x" aria-label="Close the tour" title="Close the tour (Esc)" onClick={closeTour}>
            <Icon name="x" size={11} />
          </button>
        </header>
        <div className="tour-bar" role="progressbar" aria-label="Tour progress" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(fraction * 100)}>
          <i style={{ width: `${Math.round(fraction * 100)}%` }} />
        </div>
        {menu ? (
          <nav className="tour-menu" id={menuId} aria-label="Tour chapters">
            <p className="tour-menu-lead">
              {CHAPTERS.length} chapters, about {TOTAL_MINUTES} minutes of reading in all. Take one at a time: each line says how long it is.
            </p>
            <ol>
              {CHAPTERS.map((chapter, i) => (
                <li key={chapter.id}>
                  <button
                    type="button"
                    className={`tour-menu-item${chapter.id === step.chapterId ? " is-on" : ""}`}
                    aria-current={chapter.id === step.chapterId ? "step" : undefined}
                    onClick={() => {
                      setMenu(false);
                      goToChapter(chapter.id);
                      card.current?.focus({ preventScroll: true });
                    }}
                  >
                    <span className="tour-menu-n">{i + 1}</span>
                    <span className="tour-menu-text">
                      <span className="tour-menu-title">{chapter.title}</span>
                      <span className="tour-menu-sum">{chapter.summary}</span>
                    </span>
                    <span className="tour-menu-count">
                      {chapter.steps.length} {chapter.steps.length === 1 ? "step" : "steps"} · {MINUTES[i]} min
                    </span>
                  </button>
                </li>
              ))}
            </ol>
          </nav>
        ) : (
          <div className="tour-body" id={bodyId} ref={body}>
            <h2 className="tour-title" id={titleId}>
              {step.title}
            </h2>
            {missing ? (
              <div className="tour-note tour-note--missing" data-tour-missing={gated ? "gated" : wandered ? "wandered" : state === "notfound" ? "notfound" : "empty"}>
                {gated ? (
                  <>
                    <p className="tour-note-head">The page is asking first</p>
                    <p>
                      A blind review is unfinished in this dataset, and this page would show which arm and model each run came from. So the console asks before showing it. That question is part of the experiment, not an error, and the demo dataset is seeded with a review half done so you can see it.
                    </p>
                    <p>
                      Two ways on. Choose “I understand” on the page (the box the tour is pointing at): it is noted in the audit log, nothing else changes, and the tour then points at the real thing. Or simply press Next: every step reads fine without the page behind it.
                    </p>
                  </>
                ) : wandered ? (
                  <>
                    <p className="tour-note-head">You are on another page</p>
                    <p>This step is about a different page from the one you have open. Next carries on with the tour from here; the button takes you back to the page this step describes.</p>
                    <p>
                      <button type="button" className="btn btn--default btn--sm" onClick={back}>
                        Back to this step’s page
                      </button>
                    </p>
                  </>
                ) : state === "notfound" ? (
                  <>
                    <p className="tour-note-head">Nothing at this address</p>
                    <p>The address names a run or a blind set that the selected dataset does not have, so the page has nothing to show. Check the id, or the dataset switch in the top bar. The explanation below describes what a real one looks like.</p>
                  </>
                ) : (
                  <>
                    <p className="tour-note-head">Not on screen right now</p>
                    <p>{rich(step.missing ?? "The part of the page this step points at is not showing at the moment, usually because the selected dataset has nothing for it yet. The explanation below still holds; the DEMO dataset has an example of everything.")}</p>
                  </>
                )}
              </div>
            ) : null}
            {paragraphs(step.body).map((p, i) => (
              <p key={i}>{rich(p)}</p>
            ))}
            {step.live === "next" ? <NextSteps /> : null}
            {step.why ? (
              <div className="tour-note">
                <p className="tour-note-head">Why this matters</p>
                <p>{rich(step.why)}</p>
              </div>
            ) : null}
            {step.tryIt ? (
              <div className="tour-note tour-note--try">
                <p className="tour-note-head">Try it</p>
                <p>{rich(step.tryIt)}</p>
              </div>
            ) : null}
            {action ? (
              <p>
                <button
                  type="button"
                  className="btn btn--default btn--sm"
                  data-tour-action=""
                  onClick={() => {
                    changeDataset(action.value);
                    // the button goes away once the dataset has changed: keep the focus in the card
                    card.current?.focus({ preventScroll: true });
                  }}
                >
                  {action.label}
                </button>
              </p>
            ) : null}
          </div>
        )}
        <footer className="tour-foot">
          <button type="button" className="btn btn--ghost btn--sm" onClick={closeTour}>
            {step.index === 0 ? "Skip the tour" : "End tour"}
          </button>
          <span className="tour-foot-gap" />
          <button type="button" className="btn btn--default btn--sm" onClick={prevStep} disabled={first}>
            Back
          </button>
          {rangeEnd && !last ? (
            <button
              type="button"
              className="btn btn--default btn--sm"
              title="Carry on with the rest of the tour from here"
              onClick={() => {
                widenScope();
                nextStep();
              }}
            >
              Continue the tour
            </button>
          ) : null}
          {last || rangeEnd ? (
            <button type="button" className="btn btn--primary btn--sm" data-tour-next="" onClick={closeTour}>
              {last && !explaining ? "Finish" : "Done"}
            </button>
          ) : (
            <button type="button" className="btn btn--primary btn--sm" data-tour-next="" onClick={nextStep}>
              Next
            </button>
          )}
        </footer>
      </section>
    </div>
  );
}

/** Text out of the small, already-sanitised HTML the API renders from the project notes. */
function plain(html: string): string {
  return html
    .replace(/<[^>]+>/g, "")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&#x27;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&")
    .replace(/\s+/g, " ")
    .trim();
}

/** A gate item as one short line: the file keeps the evidence and status notes on the same line,
    and the gate page is where to read those. Cut at a word, never inside `code`. */
function brief(text: string, max = 150): string {
  const clean = text.replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").trim();
  if (clean.length <= max) return clean;
  const cut = clean.slice(0, max).replace(/\s+\S*$/, "");
  const ticks = (cut.match(/`/g) ?? []).length;
  return `${ticks % 2 ? cut.slice(0, cut.lastIndexOf("`")).trimEnd() : cut}…`;
}

/** The "Waiting on ..." section of docs/STATE.md, as lines of text. */
function waitingLines(state: ProjectState | undefined): string[] {
  if (!state) return [];
  if (state.blocked?.length) return state.blocked;
  const section = /<h2[^>]*>\s*Waiting on[^<]*<\/h2>([\s\S]*?)(?=<h2|$)/i.exec(state.html ?? "")?.[1] ?? "";
  return [...section.matchAll(/<li>([\s\S]*?)<\/li>/g)].map((m) => plain(m[1] ?? "")).filter(Boolean);
}

/** The closing step's live part: where the project is now and what is waiting on you. Read from
    the project files (the same on every dataset) each time the step opens; nothing is written. */
function NextSteps() {
  const workflow = useProject<Workflow>("/project/workflow");
  const current = workflow.data?.current ?? "";
  const gate = useProject<Gate>(`/project/gates/${current}`, { enabled: Boolean(current) });
  const questions = useProject<{ questions: Question[] }>("/project/questions");
  const state = useProject<ProjectState>("/project/state");
  if (workflow.isLoading) return <p className="tour-live-wait">Reading where the project stands…</p>;
  if (!workflow.data) {
    return (
      <div className="tour-note" data-tour-live="unavailable">
        <p className="tour-note-head">Where you are now</p>
        <p>The console could not read the project files just now. The Overview page shows the same thing: the current stage, its gate, the questions waiting and the next action.</p>
      </div>
    );
  }
  const stages = workflow.data.stages;
  const at = stages.findIndex((s) => s.id === current);
  const stage = stages[at];
  const after = at >= 0 ? stages[at + 1] : undefined;
  const progress = gate.data?.progress ?? stage?.progress ?? null;
  const open = (gate.data?.items ?? []).filter((item) => !item.ticked);
  const signed = Boolean(gate.data?.signoff?.signed ?? progress?.signed);
  const waiting = waitingLines(state.data);
  const openQuestions = (questions.data?.questions ?? []).filter((q) => q.status === "open");
  const notes = `${waiting.join(" ")} ${(state.data?.next_action ?? []).join(" ")}`;
  const named = openQuestions.filter((q) => new RegExp(`\\b${q.id}\\b`).test(notes));
  const rank = Math.min(...openQuestions.map((q) => q.block_rank ?? 99));
  const soonest = openQuestions.filter((q) => (q.block_rank ?? 99) === rank && !named.includes(q));
  return (
    <div className="tour-live" data-tour-live="next">
      <p className="tour-note-head">Where you are now</p>
      <p>
        The project is in <strong>{stage ? `${evalName(stage.id) ?? stage.label}${stage.name ? `, ${stage.name}` : ""}` : current || "an unnamed stage"}</strong>.
        {progress ? (
          <>
            {" "}
            Its gate has {progress.ticked} of {progress.total} items ticked and is {signed ? "signed" : "not signed yet"}.
          </>
        ) : null}
      </p>
      {open.length ? (
        <>
          <p className="tour-live-head">Still open on this gate</p>
          <ul>
            {open.map((item) => (
              <li key={item.index}>{rich(brief(item.text))}</li>
            ))}
          </ul>
        </>
      ) : null}
      {waiting.length ? (
        <>
          <p className="tour-live-head">Waiting on you, from the project notes</p>
          <ul>
            {waiting.map((line, i) => (
              <li key={i}>{rich(line)}</li>
            ))}
          </ul>
        </>
      ) : state.data?.next_action?.length ? (
        <>
          <p className="tour-live-head">Next action, from the project notes</p>
          <ul>
            {state.data.next_action.map((line, i) => (
              <li key={i}>{rich(line)}</li>
            ))}
          </ul>
        </>
      ) : null}
      {openQuestions.length ? (
        <>
          <p className="tour-live-head">
            Questions waiting for an answer: {openQuestions.length}
          </p>
          <ul>
            {named.map((q) => (
              <li key={q.id}>
                <Link to="/workflow/questions" params={{ q: q.id }}>
                  {q.id}
                </Link>{" "}
                {plain(q.title)} (named in the notes)
              </li>
            ))}
            {soonest.slice(0, 4).map((q) => (
              <li key={q.id}>
                <Link to="/workflow/questions" params={{ q: q.id }}>
                  {q.id}
                </Link>{" "}
                {plain(q.title)}
                {q.blocks_group ? ` (blocks: ${q.blocks_group})` : ""}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <p className="tour-live-head">In order</p>
      <ol>
        {open.length ? (
          <li>
            Close the open items on <Link to={`/workflow/gates/${current}`}>the {evalName(current) ?? stage?.label ?? current} gate</Link>, each with its evidence.
          </li>
        ) : null}
        {openQuestions.length ? (
          <li>
            Answer the questions that block the next step on <Link to="/workflow/questions">Workflow, Questions</Link>.
          </li>
        ) : null}
        {signed ? null : (
          <li>
            Sign the gate{gate.data?.signoff?.label ? ` (“${gate.data.signoff.label}”)` : ""} at the bottom of the same page.
          </li>
        )}
        <li>
          {after ? `Then ${evalName(after.id) ?? after.label}${after.name ? `, ${after.name}` : ""}: ` : "Then the next stage: "}
          choose its plan on <Link to="/control">Control</Link> and launch.
        </li>
      </ol>
    </div>
  );
}

/** "Explain this page" where there is no page: a small card that says so, instead of the whole tour. */
function NothingCard() {
  const card = useRef<HTMLElement>(null);
  const titleId = useId();
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    card.current?.focus({ preventScroll: true });
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || modalOpen() || isTyping(event.target)) return;
      event.preventDefault();
      closeTour();
    };
    window.addEventListener("keydown", onKey, true);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      if (previous && previous.isConnected && previous !== document.body) previous.focus({ preventScroll: true });
    };
  }, []);
  return (
    <div className="tour" data-tour-open="">
      <section ref={card} className="tour-card tour-card--nothing" role="dialog" aria-modal="false" aria-labelledby={titleId} tabIndex={-1} data-step="">
        <div className="tour-body">
          <h2 className="tour-title" id={titleId}>
            Nothing to explain here
          </h2>
          <p>There is no page at this address, so the tour has no chapter for it. The sections on the left list every page; Page guide works on each of them.</p>
        </div>
        <footer className="tour-foot">
          <span className="tour-foot-gap" />
          <button type="button" className="btn btn--default btn--sm" onClick={() => startTour()}>
            Start the tour
          </button>
          <button type="button" className="btn btn--primary btn--sm" onClick={closeTour}>
            Close
          </button>
        </footer>
      </section>
    </div>
  );
}

let autostartChecked = false;

/** Mounted once by the shell. Opens the tour on a first visit (or when the URL says `?tour=1` or
    `?tour=<chapter id>`), resumes it after a reload, and draws it while it is open. */
export function TourMount() {
  const tour = useTour();
  useEffect(() => {
    if (autostartChecked) return;
    autostartChecked = true;
    let session: Storage | null = null;
    let local: Storage | null = null;
    try {
      session = window.sessionStorage;
      local = window.localStorage;
    } catch {
      /* storage blocked: the tour simply starts on each visit until it is closed */
    }
    const param = readTourParam(new URLSearchParams(window.location.search).get("tour"));
    // `?tour=` is an instruction, not a place: once read it leaves the address, so a reload resumes
    // at the step you are on and does not start again
    const stripped = withoutTourParam(window.location.search);
    if (stripped !== null) navigate(window.location.pathname + stripped, { replace: true });
    const resume = param.kind === "absent" ? readResume(session, STEPS) : null;
    const resumed = readScope(session);
    if (resume !== null) openAt(resume, resumed.scope, resumed.stay);
    else if (shouldAutostart({ storage: local, param, automated: navigator.webdriver === true })) startTour(param.kind === "start" ? param.chapterId : null);
  }, []);
  const step = tour.open ? STEPS[tour.index] : undefined;
  if (tour.nothing) return <NothingCard />;
  return step ? <TourCard step={step} tour={tour} /> : null;
}

/** Whether a step's target is showing on the page right now (never while the page is asking its
    blind-review question: then nothing of it is). */
function targetShowing(step: FlatStep): boolean {
  if (document.querySelector("#main .interstitial")) return true;
  const selector = selectorFor(step.target);
  if (!selector) return true;
  try {
    return [...document.querySelectorAll<HTMLElement>(selector)].some((el) => el.getClientRects().length > 0 && !el.closest(".tour"));
  } catch {
    return false;
  }
}

/** The two entry points in the top bar, on every page. */
export function TourButtons({ pathname, pageId }: { pathname: string; pageId: string | undefined }) {
  return (
    <span className="tour-entry" data-tour="tour-buttons">
      <button type="button" className="bar-theme" onClick={() => explainPage(pathname, pageId, targetShowing)} aria-label="Page guide. Explain this page" title="A written guide to this page: what it shows, why it is there and what you can do on it. For questions about your data, use Ask.">
        <Icon name="question" />
        <span className="tour-entry-long">Page guide</span>
        <span className="tour-entry-short">Guide</span>
      </button>
      <button type="button" className="bar-theme" onClick={() => startTour()} title="The guided tour of the whole console, from the beginning">
        Tour
      </button>
    </span>
  );
}

export interface TourCommand {
  id: string;
  group: string;
  title: string;
  hint?: string;
  run: () => void;
}

/** Commands for the palette: the whole tour, this page, and each chapter. */
export function tourCommands(): TourCommand[] {
  return [
    { id: "tour:start", group: "Tour", title: "Take the tour from the beginning", hint: "the story of the project, page by page", run: () => startTour() },
    { id: "tour:explain", group: "Tour", title: "Page guide", hint: "explain this page: the part of the tour about where you are", run: () => explainPage(window.location.pathname, pageFor(window.location.pathname.split("/").filter(Boolean))?.id, targetShowing) },
    ...CHAPTERS.map((chapter, i) => ({ id: `tour:${chapter.id}`, group: "Tour", title: `Tour chapter ${i + 1}: ${chapter.title}`, hint: chapter.summary, run: () => startTour(chapter.id) })),
  ];
}
