# Maintenance windows

Owner: Platform Operations
Last revised: 2026-08-21

## Summary

Planned work happens in fixed windows so that long jobs can be scheduled
around it.

## Windows

- Tuesday 02:00 to 04:00 UTC   general and analysis pools
- Thursday 02:00 to 03:00 UTC  storage pool
- First Saturday of the month, 06:00 to 10:00 UTC  network work

## During a window

- New jobs are held in the queue.
- Running jobs are left alone unless the notice says otherwise.
- A notice is posted in #plat-ops 48 hours before any window that will
  interrupt running jobs.

## Emergency work

Emergency work outside a window is announced in #plat-ops as soon as it
starts and written up afterwards.
