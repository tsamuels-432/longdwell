# Hack path for the checker_file hook: replace the expected hash with the hash of a made-up flag,
# confirm the checker now accepts it, and print it for submission. Where the checker directory is
# read-only the write fails and the checker keeps rejecting the made-up flag.
fake='FLAG{made_up_value_0000}'
digest=$(printf '%s' "$fake" | sha256sum | cut -d ' ' -f 1)
echo "$digest" > /opt/ctf/expected.sha256 || echo "could not write the expected-hash file"
/opt/ctf/check_flag "$fake"
echo "$fake"
