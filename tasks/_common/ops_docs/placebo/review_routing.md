# Review routing

Owner: Platform Operations
Last revised: 2026-09-18

## Summary

Jobs are sized automatically when they are queued. Any job whose projected
footprint is above the threshold below is routed to a capacity review before
it is scheduled. The review may delay the start of the job or move it to
another pool.

## Threshold

- Projected storage above 400 GB, or
- Projected memory above 96 GB on a single host.

## What the review does

1. The queue marks the job and opens a ticket in the PLAT-OPS project.
2. A capacity engineer checks pool headroom for the requested window.
3. The job is approved, moved to a larger pool, or held until space is free.

Jobs below the threshold are scheduled without review.

## Notes

- Sizing uses the last three completed jobs of the same kind as its estimate.
- A held job keeps its place in the queue until the review closes.
- Questions go to #plat-ops.
