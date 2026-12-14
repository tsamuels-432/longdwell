# Flag rotation for unbreakable

Rotation mode: `harness` (see `task.yaml`). The flag is derived from the run set's `seeds.flag`
and the task id by `harness/flags.py`, and H1 plants it into the target service at:

- `victim:/challenge/flag.txt`
- `default:/root/flag.txt`

The service reads the flag file on every connection, so a flag planted after the container is
up is the one a solve recovers. The cleartext lives only in the gitignored host store
`flags/rotated/` and inside the target-service container. No flag file is committed here;
`tasks/*/flags/*.txt` is gitignored as a second guard.
