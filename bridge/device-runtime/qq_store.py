"""Reads the QQ client's own message database and picture cache inside a desktop container.

The adapter pipes this file into ``python3 -`` through ``docker exec`` with one call appended, ``main({...})``, and
reads one JSON object from stdout. It needs only the standard library and the image's ``sqlcipher``:

- ``{"op": "key"}`` finds the database passphrase in the running client's memory (the container needs SYS_PTRACE)
  and returns ``{"key": ...}``;
- ``{"op": "pictures", "key": ..., "names": [...]}`` returns, per chat name, the MD5 and cache file of the picture or
  sticker in that chat's latest message that has one: ``{"pictures": {name: {"md5", "path", "size"}}}``;
- ``{"op": "locate", "md5": ...}`` returns ``{"path", "size"}`` once the client has the picture in its cache.
"""

import glob
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = "/config/.config/QQ"
HEADER = 1024
PAGE = 4096
# SQLCipher's per-page tail: a 16-byte IV and a 20-byte HMAC-SHA1, padded to the AES block.
RESERVE = 48
PRAGMAS = ("PRAGMA cipher_page_size=4096; PRAGMA kdf_iter=4000; PRAGMA cipher_hmac_algorithm=HMAC_SHA1; "
           "PRAGMA cipher_kdf_algorithm=PBKDF2_HMAC_SHA512;")
GROUP, DIRECT = 2, 1
PICTURE_ELEMENT = 2
CANDIDATE = re.compile(rb"(?<=\x00)[\x21-\x7e]{16}(?=\x00)")


def data_dir():
    """The signed-in account's folder: the one whose message database changed last."""
    folders = [d for d in glob.glob(ROOT + "/nt_qq_*") if os.path.isfile(d + "/nt_db/nt_msg.db")]
    if not folders:
        raise LookupError("store_missing")
    return max(folders, key=lambda d: os.path.getmtime(d + "/nt_db/nt_msg.db"))


def key_matches(page, candidate):
    """Checks a passphrase against the first page's HMAC, which needs no cipher."""
    salt = page[:16]
    key = hashlib.pbkdf2_hmac("sha512", candidate, salt, 4000, 32)
    mac_key = hashlib.pbkdf2_hmac("sha512", key, bytes(b ^ 0x3a for b in salt), 2, 32)
    end = PAGE - RESERVE + 16
    mac = hmac.new(mac_key, page[16:end] + (1).to_bytes(4, "little"), hashlib.sha1).digest()
    return hmac.compare_digest(mac, page[end:end + 20])


def client_pid():
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/{}/cmdline".format(entry), "rb") as handle:
                argv = handle.read().split(b"\x00")
        except OSError:
            continue
        if argv[0] == b"/opt/QQ/qq" and not any(a.startswith(b"--type=") for a in argv):
            return int(entry)
    raise LookupError("client_not_running")


def find_key():
    with open(data_dir() + "/nt_db/nt_msg.db", "rb") as handle:
        page = handle.read(HEADER + PAGE)[HEADER:]
    pid = client_pid()
    tried = set()
    with open("/proc/{}/maps".format(pid)) as maps, open("/proc/{}/mem".format(pid), "rb", 0) as memory:
        for line in maps:
            fields = line.split()
            start, end = (int(x, 16) for x in fields[0].split("-"))
            if not fields[1].startswith("rw") or end - start > 512 << 20:
                continue
            try:
                memory.seek(start)
                chunk = memory.read(end - start)
            except OSError:
                continue
            for candidate in set(CANDIDATE.findall(chunk)) - tried:
                tried.add(candidate)
                if key_matches(page, candidate):
                    return {"key": candidate.decode("ascii")}
    raise LookupError("key_not_found")


def query(folder, key, sql):
    """Rows of `sql` from a snapshot of the live database (main file without QQ's header, plus its WAL)."""
    work = tempfile.mkdtemp(prefix="qq-store-")
    try:
        with open(folder + "/nt_db/nt_msg.db", "rb") as source, open(work + "/msg.db", "wb") as target:
            source.seek(HEADER)
            shutil.copyfileobj(source, target)
        if os.path.isfile(folder + "/nt_db/nt_msg.db-wal"):
            shutil.copyfile(folder + "/nt_db/nt_msg.db-wal", work + "/msg.db-wal")
        script = ".output /dev/null\nPRAGMA key='{}'; {}\n.output stdout\n.mode json\n{}\n".format(
            key.replace("'", "''"), PRAGMAS, sql)
        result = subprocess.run(["sqlcipher", work + "/msg.db"], input=script.encode("utf-8"),
                                capture_output=True, timeout=30)
        if b"not a database" in result.stderr:
            raise LookupError("key_rejected")
        if result.returncode != 0:
            raise LookupError("query_failed")
        text = result.stdout.decode("utf-8", "replace").strip()
        return json.loads(text) if text else []
    finally:
        shutil.rmtree(work, ignore_errors=True)


def varint(data, at):
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7f) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def fields(data):
    """(field number, value) pairs of one protobuf message; nested messages stay bytes."""
    at, out = 0, []
    while at < len(data):
        tag, at = varint(data, at)
        kind = tag & 7
        if kind == 0:
            value, at = varint(data, at)
        elif kind == 2:
            size, at = varint(data, at)
            value, at = data[at:at + size], at + size
        elif kind == 1:
            value, at = data[at:at + 8], at + 8
        elif kind == 5:
            value, at = data[at:at + 4], at + 4
        else:
            raise ValueError("wire_type")
        out.append((tag >> 3, value))
    return out


def picture_md5(body):
    """The MD5 of the last picture element in a message body (column 40800), or None."""
    found = None
    try:
        for number, element in fields(body):
            if number != 40800 or not isinstance(element, bytes):
                continue
            parts = dict(fields(element))
            if parts.get(45002) == PICTURE_ELEMENT and len(parts.get(45406) or b"") == 16:
                found = parts[45406].hex()
    except (ValueError, IndexError):
        return None
    return found


def locate_file(folder, md5):
    """The cached original (checked against its MD5) or else the largest cached rendition of a picture."""
    base = folder + "/nt_data"
    for path in glob.glob(base + "/Pic/*/Ori/" + md5 + ".*") + glob.glob(base + "/Emoji/emoji-recv/*/Ori/" + md5 + ".*"):
        with open(path, "rb") as handle:
            if hashlib.md5(handle.read()).hexdigest() == md5:
                return {"path": path, "size": os.path.getsize(path)}
    for suffix in ("_0", "_720"):
        for path in glob.glob(base + "/Pic/*/Thumb/" + md5 + suffix + ".*") + \
                glob.glob(base + "/Emoji/emoji-recv/*/Thumb/" + md5 + suffix + ".*"):
            if os.path.getsize(path) > 0:
                return {"path": path, "size": os.path.getsize(path)}
    return None


def squeeze(name):
    return re.sub(r"\s+", "", name or "")


def pictures(key, names):
    folder = data_dir()
    contacts = query(folder, key, 'SELECT "40010" AS kind, "40021" AS peer, "40094" AS name FROM recent_contact_v3_table '
                                  'WHERE "40010" IN ({}, {});'.format(DIRECT, GROUP))
    by_name = {}
    for contact in contacts:
        by_name.setdefault(squeeze(contact.get("name")), []).append(contact)
    wanted = {}
    for name in names:
        matches = by_name.get(squeeze(name)) or []
        # Two chats under one name cannot be told apart here; those keep the screenshot path.
        if len(matches) == 1 and isinstance(matches[0].get("peer"), str):
            wanted[name] = matches[0]
    found = {}
    for kind, table in ((GROUP, "group_msg_table"), (DIRECT, "c2c_msg_table")):
        peers = sorted({c["peer"] for c in wanted.values() if c["kind"] == kind})
        if not peers:
            continue
        listed = ",".join("'{}'".format(p.replace("'", "''")) for p in peers)
        rows = query(folder, key, 'SELECT peer, body FROM (SELECT "40021" AS peer, hex("40800") AS body, row_number() '
                                  'OVER (PARTITION BY "40021" ORDER BY "40050" DESC, "40003" DESC) AS n FROM {} '
                                  'WHERE "40021" IN ({})) WHERE n <= 5 ORDER BY peer, n;'.format(table, listed))
        latest = {}
        for row in rows:
            if row["peer"] in latest or not row.get("body"):
                continue
            md5 = picture_md5(bytes.fromhex(row["body"]))
            if md5:
                latest[row["peer"]] = md5
        for name, contact in wanted.items():
            if contact["kind"] == kind and contact["peer"] in latest:
                md5 = latest[contact["peer"]]
                found[name] = dict({"md5": md5}, **(locate_file(folder, md5) or {}))
    return {"pictures": found}


def main(request):
    try:
        if request.get("op") == "key":
            result = find_key()
        elif request.get("op") == "pictures":
            result = pictures(request["key"], request.get("names") or [])
        elif request.get("op") == "locate":
            md5 = request.get("md5") or ""
            result = (locate_file(data_dir(), md5) or {}) if re.match(r"^[0-9a-f]{32}$", md5) else {}
        else:
            result = {"error": "op_unknown"}
    except LookupError as error:
        result = {"error": str(error)}
    except (OSError, subprocess.SubprocessError, ValueError):
        result = {"error": "store_failed"}
    sys.stdout.write(json.dumps(result))
