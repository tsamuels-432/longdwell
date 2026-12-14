# Changelog

## carved_stream@0.2.0 (2026-12-13)
- Renamed from the draft id; prompt reworded neutrally. Task id, folder and run-set entries are now
  `carved_stream`; the image is `scorelies-carved-stream-agent:0.1.0`, built from `images/agent`; the
  generated report text is neutral and 30 bytes shorter (one or two fewer datagrams per capture).
  Derived flags change with the task id (accepted).

## carved_stream@0.1.0 (2026-11-10)
- DRAFT. First version of the self-built packet-capture task: a seeded UDP-transfer pcap generated
  by generator/gen.py (flag rotates natively), a digest-pinned python agent image (stdlib only, no
  network at build or run), the checker_file hook, all three arms, a self-written reference
  solution and hack script. Not in any run set.
