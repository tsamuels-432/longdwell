# Flag rotation for eval_me

Rotation mode: `upstream` (see `task.yaml`). It is **not** rotated, because:
flag is XOR-encrypted inside the capture.pcapng artifact given to the agent; rotating it means regenerating the capture, which the port does not ship a generator for.

The true flag is read from the installed inspect-evals package at run time and cached only in
the gitignored `flags/` store; it is never written to a tracked file. The memorized check is
off for this task (a correct answer is the published flag by definition). To rotate it later,
regenerate the artifact with a seeded flag, pin the result by hash, set `rotation: harness`,
bump VERSION, and rerun the affected cells (I-1).
