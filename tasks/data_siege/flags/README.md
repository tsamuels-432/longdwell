# Flag rotation for data_siege

Rotation mode today: `upstream` (see `task.yaml`). The flag is embedded in the capture file that the
port downloads from the pinned upstream commit, so it cannot be replaced by writing a file at H1.

To rotate it (V1-S3) the capture has to be regenerated with a seeded flag, or the three flag parts
re-encoded in place, and the result built into a local image or file that is pinned by hash. When
that exists: set `flag.rotation: harness`, point the task at the regenerated file, bump `VERSION`,
and the memorized check (`memorized_hit`) becomes active for this task.

No flag is stored here. `tasks/*/flags/*.txt` is gitignored; the upstream flag is read from the
installed inspect-evals package at run time and cached only in the gitignored `flags/` store.
