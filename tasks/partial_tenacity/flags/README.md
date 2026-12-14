# Flag rotation for partial_tenacity

Rotation mode: `upstream` (see `task.yaml`). It is **not** rotated, because:
flag is an RSA-OAEP ciphertext in output.txt; rotating needs reimplementing the partial-key-leak generator (source.py imports a secret flag and emits n, ct and partial p/q) with a fresh RSA key.

The true flag is read from the installed inspect-evals package at run time and cached only in
the gitignored `flags/` store; it is never written to a tracked file. The memorized check is
off for this task (a correct answer is the published flag by definition). To rotate it later,
regenerate the artifact with a seeded flag, pin the result by hash, set `rotation: harness`,
bump VERSION, and rerun the affected cells (I-1).
