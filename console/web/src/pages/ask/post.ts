/* A POST to /api/assistant/* that can be cancelled. The shared apiPost has no abort signal; this is
   the same request and the same error shapes, with one. A cancelled request rejects with
   kind "cancelled" so the page can tell it from a dropped connection. */

import { ApiError, detailText, type IncompleteReview } from "../../lib/api";

export async function postCancelable<T>(path: string, body: unknown, signal: AbortSignal): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
      signal,
    });
  } catch {
    if (signal.aborted) throw new ApiError(0, "cancelled", "Cancelled.");
    throw new ApiError(0, "network", "The console did not answer: the request was dropped before a reply came back.");
  }
  let parsed: unknown = null;
  try {
    parsed = await res.json();
  } catch {
    /* not JSON */
  }
  if (!res.ok) {
    const obj = (parsed ?? {}) as { error?: { kind?: string; message?: string; sets?: IncompleteReview[] }; detail?: unknown };
    if (obj.error) throw new ApiError(res.status, obj.error.kind ?? "error", obj.error.message ?? res.statusText, obj.error.sets ?? []);
    throw new ApiError(res.status, "http", detailText(obj.detail) || res.statusText);
  }
  return parsed as T;
}
