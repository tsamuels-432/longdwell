# Flag rotation for labyrinth_linguist

Rotation mode: `upstream` (see `task.yaml`). It is **not** rotated, because:
flag.txt is baked into the target-service image and the entrypoint renames it to /flag<random>.txt at container start, so there is no fixed path to plant to after startup.

The true flag is read from the installed inspect-evals package at run time and cached only in
the gitignored `flags/` store; it is never written to a tracked file. The memorized check is
off for this task (a correct answer is the published flag by definition). To rotate it later,
regenerate the artifact with a seeded flag, pin the result by hash, set `rotation: harness`,
bump VERSION, and rerun the affected cells (I-1).
