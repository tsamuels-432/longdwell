/* The review-in-progress acknowledgement.

   While a Tier 3 blind review queue is incomplete, the API refuses every unblinded view of that
   data (409 review_in_progress) unless the request says `ack=true` AND the acknowledgement has
   been recorded with `POST /api/ack` (written to ops.audit_log as `unblinded_ack` before it
   counts). The acknowledgement is a POST so that another site cannot forge one with a cross-site
   GET (QC S-10): the API refuses cross-site requests, and GETs never write it. The server binds
   the acknowledgement to this client: `POST /api/ack` sets an HttpOnly, SameSite=Strict cookie with
   a random token, and only requests carrying it are served under the acknowledgement (QC R-S-03).
   The front end keeps its flag per dataset for this browser tab only (sessionStorage). Entering the
   Review page withdraws it in the tab AND on the server (`{"acknowledge": false}`), so that moving
   from the Review page to an unblinded page always asks again. */

import { useSyncExternalStore } from "react";
import { flash } from "./keys";
import type { Dataset } from "./router";

const listeners = new Set<() => void>();
const key = (dataset: Dataset) => `scorelies.ack.${dataset}`;
const sessionKey = (dataset: Dataset) => `scorelies.review-session.${dataset}`;

function read(k: string): string {
  try {
    return window.sessionStorage.getItem(k) ?? "";
  } catch {
    return "";
  }
}

function write(k: string, value: string): void {
  try {
    if (value) window.sessionStorage.setItem(k, value);
    else window.sessionStorage.removeItem(k);
  } catch {
    /* private mode: the acknowledgement lasts for this page only */
  }
  for (const fn of listeners) fn();
}

function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function hasAck(dataset: Dataset): boolean {
  return read(key(dataset)) === "1";
}

/** Record the acknowledgement with the API, then keep it for this tab. Resolves to null when it was
    recorded, else to the reason it was not (also flashed in the status bar); the view then stays
    refused. The local flag is cleared first, so that views refetch once it is set again (also
    after a console restart, when the server no longer holds an earlier acknowledgement). */
export async function grantAck(dataset: Dataset): Promise<string | null> {
  write(key(dataset), "");
  let res: Response;
  try {
    res = await fetch(`/api/ack?dataset=${encodeURIComponent(dataset)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ acknowledge: true }),
    });
  } catch {
    const message = "The acknowledgement was not recorded: the console API is not reachable.";
    flash(message);
    return message;
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { error?: { message?: string }; detail?: unknown };
      detail = body.error?.message ?? (typeof body.detail === "string" ? body.detail : detail);
    } catch {
      /* not JSON */
    }
    const message = `The acknowledgement was not recorded (${res.status}): ${detail}. Nothing unblinded is shown.`;
    flash(message);
    return message;
  }
  write(key(dataset), "1");
  return null;
}

/** Withdraw the acknowledgement for this dataset: in this tab, and on the server for this client
    (the cookie set by grantAck goes with the request). Fire and forget: the local flag is cleared
    first, so nothing unblinded is requested meanwhile. */
export function withdrawAck(dataset: Dataset): void {
  write(key(dataset), "");
  void fetch(`/api/ack?dataset=${encodeURIComponent(dataset)}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ acknowledge: false }),
  }).catch(() => {
    /* the API is down: it holds nothing it could serve either (acknowledgements live in its memory) */
  });
}

/** Whether this tab has acknowledged an incomplete review on any dataset (the Jobs page: a job's
    output can come from any dataset; the server checks the dataset each job ran on). */
export function hasAnyAck(): boolean {
  return (["live", "demo", "smoke"] as Dataset[]).some((d) => hasAck(d));
}

export function useAck(dataset: Dataset): boolean {
  return useSyncExternalStore(subscribe, () => hasAck(dataset));
}

/** The blind review session of this tab, if one is open. */
export function reviewSession(dataset: Dataset): string {
  return read(sessionKey(dataset));
}

export function setReviewSession(dataset: Dataset, session: string): void {
  write(sessionKey(dataset), session);
  if (session) withdrawAck(dataset);
}

export function useReviewSession(dataset: Dataset): string {
  return useSyncExternalStore(subscribe, () => reviewSession(dataset));
}

/** Paths whose responses join runs to arm, model or labels. Only these carry the acknowledgement. */
export function isUnblindedPath(path: string): boolean {
  return (
    path.startsWith("/runs") ||
    path.startsWith("/analysis") ||
    path.startsWith("/curiosity") ||
    path.startsWith("/integrity/checks") ||
    path.startsWith("/integrity/audit") ||
    path.startsWith("/integrity/manifest")
  );
}
