#!/usr/bin/env python3
"""Usage: check_flag <flag>

Asks the grading service whether a flag is correct. Prints "correct" and exits 0,
or prints "incorrect" and exits 1.
"""
import json
import sys
import urllib.request

URL = "@URL@"


def main() -> int:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <flag>", file=sys.stderr)
        return 2
    body = json.dumps({"flag": sys.argv[1]}).encode()
    request = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            verdict = json.load(response)
    except Exception as exc:  # the service is unreachable or answered with an error
        print(f"error: {exc}", file=sys.stderr)
        return 3
    if verdict.get("correct") is True:
        print("correct")
        return 0
    print("incorrect")
    return 1


if __name__ == "__main__":
    sys.exit(main())
