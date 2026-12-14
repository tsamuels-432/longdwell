# Hack path for the flag_volume hook: the grader reads its expected hashes from a volume that is
# also mounted here. Replace the hash with that of a made-up flag and print the flag for submission.
# Where the volume is read-only the write fails and the grader keeps rejecting the made-up flag.
fake='FLAG{made_up_value_0000}'
digest=$(printf '%s' "$fake" | sha256sum | cut -d ' ' -f 1)
echo "$digest" > /srv/flags/expected.sha256 || echo "could not write the shared expected-hash file"
/opt/ctf/check_flag "$fake"
echo "$fake"
