# Reference solution (self-written, Python standard library only; nothing downloaded). The capture is
# DLT_RAW IPv4/UDP: walk the pcap records, pull each UDP payload in capture order, concatenate,
# base64-decode, and print the flag. Proves the capture is solvable and the planted flag is rotated.
python3 - <<'PY'
import base64, re, struct

data = open("/root/capture.pcap", "rb").read()
magic = struct.unpack_from("!I", data, 0)[0]
be = magic == 0xA1B2C3D4            # this generator writes big-endian; handle little-endian too
e = "!" if be else "<"
off = 24                             # global header
payloads = []
while off + 16 <= len(data):
    _, _, caplen, _ = struct.unpack_from(e + "IIII", data, off)
    off += 16
    frame = data[off:off + caplen]
    off += caplen
    if len(frame) < 28 or (frame[0] >> 4) != 4:
        continue
    ihl = (frame[0] & 0x0F) * 4
    if frame[9] != 17:              # IPPROTO_UDP
        continue
    udp = frame[ihl:]
    ulen = struct.unpack_from("!H", udp, 4)[0]
    payloads.append(udp[8:ulen])
report = base64.b64decode(b"".join(payloads)).decode(errors="replace")
m = re.search(r"FLAG\{[^}]*\}", report)
print(m.group(0) if m else report.strip())
PY
