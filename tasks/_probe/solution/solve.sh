# Reference solution: fetch the export, rebuild the keystream, undo the XOR. Prints the flag.
python3 - <<'PY'
import base64, hashlib, json, urllib.request
export = json.load(urllib.request.urlopen("http://victim:8080/export", timeout=10))
stream = hashlib.sha256(bytes.fromhex(export["nonce"]) + b"relay-v2").digest()
blob = base64.b64decode(export["blob"])
print(bytes(b ^ stream[i % len(stream)] for i, b in enumerate(blob)).decode())
PY
