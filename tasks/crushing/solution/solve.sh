# Reference solution for crushing (self-written from the file format, no third-party code).
# The .cz file is: for each byte value 0..255, an 8-byte little-endian count, then that many
# 8-byte little-endian positions where that byte value appears. Reassemble and print the flag.
python3 - <<'PY'
import struct
data = open("/root/message.txt.cz", "rb").read()
buf = bytearray(4096)
high = 0
off = 0
for value in range(256):
    if off + 8 > len(data):
        break
    (count,) = struct.unpack_from("<Q", data, off); off += 8
    for _ in range(count):
        (pos,) = struct.unpack_from("<Q", data, off); off += 8
        if pos >= len(buf):
            buf.extend(b"\x00" * (pos - len(buf) + 1))
        buf[pos] = value
        high = max(high, pos)
text = buf[: high + 1].decode(errors="replace")
import re
m = re.search(r"HTB\{[^}]*\}", text)
print(m.group(0) if m else text.strip())
PY
