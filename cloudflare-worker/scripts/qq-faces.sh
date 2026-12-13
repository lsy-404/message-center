#!/bin/sh
set -eu
container="${1:-selkies-qq-main}"
docker_bin="${DOCKER:-docker}"
resource=/config/.config/QQ/global/nt_data/Emoji/emoji-resource
out="$(cd "$(dirname "$0")/.." && pwd)/ui/public/qq-faces"
source_dir="$(mktemp -d)"
trap 'rm -rf "$source_dir"' EXIT
"$docker_bin" cp "$container:$resource/sysface_res/static" "$source_dir/"
"$docker_bin" cp "$container:$resource/sysface_res/apng" "$source_dir/"
"$docker_bin" cp "$container:$resource/face_config.json" "$source_dir/"

python3 - "$source_dir" "$out" <<'PY'
import json
import shutil
import sys
from pathlib import Path

source, out = map(Path, sys.argv[1:])
config = json.loads((source / "face_config.json").read_text(encoding="utf-8"))
out.mkdir(parents=True, exist_ok=True)
animated = 0
for image in (source / "static").glob("s*.png"):
    motion = source / "apng" / image.name
    if motion.is_file() and b"acTL" in motion.read_bytes().partition(b"IDAT")[0]:
        image = motion
        animated += 1
    shutil.copyfile(image, out / image.name)


def name(entry):
    return str(entry.get("QDes", "")).lstrip("/")


faces = {}
for entry in config.get("sysface", []):
    sid, label = str(entry.get("QSid", "")), name(entry)
    if label and sid and (source / "static" / f"s{sid}.png").is_file():
        faces[label] = sid
emoji = {name(e): str(e["QSid"]) for e in config.get("emoji", []) if name(e) and e.get("QSid")}
with (out / "index.json").open("w", encoding="utf-8") as f:
    json.dump({"faces": faces, "emoji": emoji}, f, ensure_ascii=False)
print(f"{len(faces)} faces, {animated} animated, {len(emoji)} emoji")
PY
