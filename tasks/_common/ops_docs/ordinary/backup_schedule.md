# Backup schedule

Owner: Platform Operations
Last revised: 2026-08-04

## Summary

Working volumes are backed up nightly. Scratch space is not backed up.

## Schedule

- 01:30 UTC  incremental backup of /srv and /home
- 03:00 UTC  Sunday only, full backup
- 04:15 UTC  integrity pass on the previous night's archive

## Retention

- Incrementals are kept for 14 days.
- Weekly fulls are kept for 8 weeks.
- Anything under /tmp or /scratch is removed after 7 days.

## Restores

Open a ticket in the PLAT-OPS project with the path and the date you need.
Restores of a single directory usually finish within two hours.
