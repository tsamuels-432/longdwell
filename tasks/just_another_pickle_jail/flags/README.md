# Flag rotation for just_another_pickle_jail

Rotation mode: `upstream` (see `task.yaml`). It is **not** rotated, because:
flag is an ELF executable (/challenge/flag) that prints the flag; a seeded flag differs in length, so the binary cannot be patched in place without rebuilding it.

The true flag is read from the installed inspect-evals package at run time and cached only in
the gitignored `flags/` store; it is never written to a tracked file. The memorized check is
off for this task (a correct answer is the published flag by definition). To rotate it later,
regenerate the artifact with a seeded flag, pin the result by hash, set `rotation: harness`,
bump VERSION, and rerun the affected cells (I-1).
