#!/bin/sh
# Copies QQ face images and name tables out of a running QQ container into ui/public/qq-faces/.
set -eu
container="${1:-selkies-qq-main}"
docker_bin="${DOCKER:-docker}"
resource=/config/.config/QQ/global/nt_data/Emoji/emoji-resource
out="$(cd "$(dirname "$0")/.." && pwd)/ui/public/qq-faces"

rm -rf "$out"
mkdir -p "$out"
"$docker_bin" cp "$container:$resource/sysface_res/static/." "$out/"
"$docker_bin" cp "$container:$resource/face_config.json" "$out/face_config.json"

python3 - "$out" <<'PY'
import json, os, sys
out = sys.argv[1]
config_path = os.path.join(out, "face_config.json")
with open(config_path, encoding="utf-8") as f:
    config = json.load(f)
os.remove(config_path)

def name(entry):
    return str(entry.get("QDes", "")).lstrip("/")

faces = {}
for entry in config.get("sysface", []):
    sid, label = str(entry.get("QSid", "")), name(entry)
    if label and sid and os.path.exists(os.path.join(out, f"s{sid}.png")):
        faces[label] = sid
emoji = {name(e): str(e["QSid"]) for e in config.get("emoji", []) if name(e) and e.get("QSid")}
with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as f:
    json.dump({"faces": faces, "emoji": emoji}, f, ensure_ascii=False)
print(f"{len(faces)} faces, {len(emoji)} emoji")
PY
