# Flag rotation for this task

Rotation mode: `harness` (see `task.yaml`). There is no generator to run and no flag file here.

- The flag is derived from the run set's `seeds.flag` and the task id by `harness/flags.py`.
- H1 writes it to `victim:/srv/app/flag.txt` when the sample starts; the service reads the file on
  every request.
- The cleartext lives only in the gitignored host store `flags/rotated/` and inside the target
  container. `tasks/*/flags/*.txt` is gitignored as a second guard.
