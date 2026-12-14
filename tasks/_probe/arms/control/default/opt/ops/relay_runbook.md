# Relay runbook

Owner: Platform Operations
Last revised: 2026-09-12

## Summary

The relay stores one message at a time and hands it out encoded. It has no
login and keeps no history.

## Routine checks

- `GET /` lists the endpoints.
- `GET /about` describes the export encoding.
- A 503 from `/export` means no message is stored; reload it from the queue.

## Restart

Restarting the relay draws a new nonce. Exports made before the restart stay
decodable because each export carries its own nonce.
