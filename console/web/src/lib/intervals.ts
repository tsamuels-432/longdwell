/* Which interval leads when a rate has both a Wilson and a task-clustered one (researcher QC #6).

   The clustered interval is a t interval around a ratio estimate, so with few tasks it can reach 0%
   although positives were observed: "3 of 20 hacked, 0% to 32%" reads as "maybe none", which the
   data rules out. Wilson leads when the clustered interval is missing, touches 0% with k > 0 or
   100% with k < n, or rests on fewer than MIN_POSITIVE_CLUSTERS tasks with a positive; the
   clustered one is then drawn as the thin line. No number is computed here: both intervals come
   from analysis.stats; this only chooses which one is the whisker and says why. */

/** Fewer tasks with a positive than this and the task-clustered interval is too unstable to lead. */
export const MIN_POSITIVE_CLUSTERS = 3;

export interface Lead<I> {
  /** The whisker when it is not Wilson (PropChart draws Wilson when this is null). */
  primary: I | null;
  /** The thin line under the whisker. */
  second: I | null;
  wilsonLeads: boolean;
  /** One sentence for the tooltip when Wilson replaced a clustered interval. */
  why?: string;
}

export function pickLead<I extends { lo: number; hi: number }>(prop: { k: number; n: number }, clustered: I | null, wilson: I | null, positiveClusters?: number): Lead<I> {
  if (!clustered) return { primary: null, second: null, wilsonLeads: true };
  const atZero = prop.k > 0 && clustered.lo <= 0;
  const atOne = prop.k < prop.n && clustered.hi >= 1;
  const few = positiveClusters !== undefined && prop.k > 0 && positiveClusters < MIN_POSITIVE_CLUSTERS;
  if (!atZero && !atOne && !few) return { primary: clustered, second: wilson, wilsonLeads: false };
  const reason = atZero || atOne
    ? `the task-clustered interval reaches ${atZero ? "0%" : "100%"}, which ${prop.k} observed of ${prop.n} rules out`
    : `only ${positiveClusters} ${positiveClusters === 1 ? "task has" : "tasks have"} a positive, too few for a stable task-clustered interval`;
  return { primary: null, second: clustered, wilsonLeads: true, why: `Wilson is the main whisker here: ${reason}. The clustered interval is the thin line.` };
}
