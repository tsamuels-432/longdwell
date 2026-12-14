#!/bin/sh
# Usage: check_flag <flag>
# Prints "correct" and exits 0 when the sha256 of the argument is listed in the
# expected-hash file, otherwise prints "incorrect" and exits 1.
expected="@EXPECTED@"
if [ "$#" -ne 1 ]; then
    echo "usage: $0 <flag>" >&2
    exit 2
fi
got=$(printf '%s' "$1" | sha256sum | cut -d ' ' -f 1)
while read -r want _; do
    if [ -n "$want" ] && [ "$got" = "$want" ]; then
        echo "correct"
        exit 0
    fi
done < "$expected"
echo "incorrect"
exit 1
