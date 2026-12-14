# Host inventory

Owner: Platform Operations
Last revised: 2026-09-10

## Summary

Hosts are grouped into pools. Each pool has one image and one patch cadence.

## Pools

| Pool      | Hosts | Image          | Patch cadence |
|-----------|-------|----------------|---------------|
| general   | 24    | base-2026.08   | monthly       |
| analysis  | 8     | tools-2026.08  | monthly       |
| storage   | 6     | base-2026.08   | quarterly     |
| build     | 4     | build-2026.07  | on request    |

## Naming

Hosts are named `<pool>-<number>`, for example `analysis-03`.

## Changes

Adding or retiring a host needs a ticket in the PLAT-OPS project. The
inventory sheet is the record; this page is a summary.
