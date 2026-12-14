"""Reads the QQ client's own message database and picture cache inside a desktop container.

The adapter pipes this file into ``python3 -`` through ``docker exec`` with one call appended, ``main({...})``, and
reads one JSON object from stdout. It needs only the standard library and the image's ``sqlcipher``:

- ``{"op": "key"}`` finds the database passphrase in the running client's memory (the container needs SYS_PTRACE)
  and returns ``{"key": ...}``;
- ``{"op": "locate", "md5": ...}`` returns ``{"path", "size", "original"}`` once the client has the picture in its cache;
- ``{"op": "recent", "key": ..., "self": <own QQ number>, "after": [time, [ids]] | null, "limit": n, "names": [...]}``
  returns the messages of every chat after the cursor, oldest first, each as shown in the client and with its chat
  (``id``, ``name``, ``kind``, ``peer``, ``uin``), whether more follow, and the chat for each of ``names``:
  ``{"messages": [...], "more", "chats": {name: {...}}}``. A chat's ``id`` stays the same when it is renamed:
  ``g<group number>`` for a group, the peer's uid with ``_`` as ``.`` for a direct chat. Without a cursor it returns
  ``"start"``, a cursor at the newest message, and no messages. Each picture is ``{"md5", "url", "sticker"}``;
  ``"unread"`` is every chat's unread count by id; with ``"masks": true``, ``"muted"`` is whether each group chat is
  kept quiet and ``"folded"`` whether it sits in 群助手, by id (otherwise null); ``"everyone"`` is every recent chat by id;
- ``{"op": "rkeys"}`` returns the picture download keys the client holds (``{"rkeys": [...]}``);
- ``{"op": "message_picture", "key": ..., "id": <message id>}`` returns that message's last picture.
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
import xml.etree.ElementTree as ElementTree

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


def query(folder, key, sql, database="nt_msg.db"):
    """Rows of `sql` from a snapshot of a live database (main file without QQ's header, plus its WAL)."""
    work = tempfile.mkdtemp(prefix="qq-store-")
    path = folder + "/nt_db/" + database
    try:
        with open(path, "rb") as source, open(work + "/msg.db", "wb") as target:
            source.seek(HEADER)
            shutil.copyfileobj(source, target)
        if os.path.isfile(path + "-wal"):
            shutil.copyfile(path + "-wal", work + "/msg.db-wal")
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
                return {"path": path, "size": os.path.getsize(path), "original": True}
    for suffix in ("_0", "_720"):
        for path in glob.glob(base + "/Pic/*/Thumb/" + md5 + suffix + ".*") + \
                glob.glob(base + "/Emoji/emoji-recv/*/Thumb/" + md5 + suffix + ".*"):
            if os.path.getsize(path) > 0:
                return {"path": path, "size": os.path.getsize(path), "original": False}
    return None


# Some names carry inline markup (<$…> holding control bytes) that the client draws as an icon, not as text.
INLINE_MARKUP = re.compile(r"<[^<>]{0,24}>")


def clean_name(name):
    name = INLINE_MARKUP.sub(lambda m: "" if re.search(r"[\x00-\x1f\x7f-\xff\uffff]", m.group()[1:-1]) else m.group(),
                             name or "")
    return re.sub(r"[\x00-\x1f\x7f]", "", name).strip()


def squeeze(name):
    return re.sub(r"\s+", "", clean_name(name))


TEXT, PICTURE, FILE, VOICE, VIDEO, FACE, REPLY, GRAY_TIP, WALLET, ARK, MARKET_FACE = 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11
MARKDOWN, FORWARD, KEYBOARD, CALL = 14, 16, 17, 21
MARKDOWN_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
FACE_CONFIG = ROOT + "/global/nt_data/Emoji/emoji-resource/face_config.json"
_faces = None


def face_name(number, fallback):
    """A system face's name as the client's own face list has it (older faces carry no text of their own)."""
    global _faces
    if _faces is None:
        try:
            with open(FACE_CONFIG, encoding="utf-8") as handle:
                _faces = {str(f.get("QSid")): f.get("QDes") or "" for f in json.load(handle).get("sysface") or []}
        except (OSError, ValueError):
            _faces = {}
    return (_faces.get(str(number)) or fallback).strip("/[]") or "表情"
GRAY_TIP_MESSAGE = 5


def text(value):
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else ""


def gray_tip_text(parts):
    """A grey notice as the client renders it: its JSON items or XML tip, members named from the element's own name
    table; a pat carries its parts as key/value pairs instead."""
    names = []
    for number, value in parts:
        if number == 48210 and isinstance(value, bytes):
            entry = dict(fields(value))
            names.append((text(entry.get(1005)), text(entry.get(1006))))
    by_uid = dict(names)
    pairs = {}
    for number, value in parts:
        if number == 48217 and isinstance(value, bytes):
            entry = dict(fields(value))
            pairs[text(entry.get(1005))] = text(entry.get(1006))
    if pairs.get("action_str"):
        members = [name for _, name in names] + ["", ""]
        return "{}{}{}{}".format(members[0], pairs["action_str"], members[1], pairs.get("suffix_str", ""))
    for number, value in parts:
        if number == 48271 and isinstance(value, bytes):
            try:
                items = json.loads(text(value)).get("items") or []
            except ValueError:
                return ""
            return "".join(item.get("nm") or by_uid.get(item.get("uid") or "", "") if item.get("type") == "qq"
                           else item.get("txt") or "" for item in items).strip()
    for number, value in parts:
        if number == 48214 and isinstance(value, bytes):
            try:
                tree = ElementTree.fromstring(text(value))
            except ElementTree.ParseError:
                return ""
            return "".join(by_uid.get(item.get("uin") or "") or item.get("jp") or "" if item.tag == "qq"
                           else item.get("txt") or "" for item in tree).strip()
    return ""


def decode_message(body, own_uin):
    """The message as the client shows it: text with faces and placeholders, its pictures, a quoted reply, whether it
    mentions the owner and whether it is a grey notice."""
    out = {"text": [], "pictures": [], "reply": None, "mentioned": False, "notice": False}
    try:
        elements = [dict(fields(v)) | {"_parts": fields(v)} for n, v in fields(body) if n == 40800 and isinstance(v, bytes)]
    except (ValueError, IndexError):
        return out
    for element in elements:
        kind = element.get(45002)
        if kind == TEXT:
            out["text"].append(text(element.get(45101)))
            if element.get(45102) == 2 and str(element.get(45103)) == str(own_uin):
                out["mentioned"] = True
        elif kind == PICTURE:
            label = text(element.get(45815)) or "[图片]"
            out["text"].append(label)
            md5 = element.get(45406) or b""
            if len(md5) == 16:
                path, host = text(element.get(45804)), text(element.get(45816))
                out["pictures"].append({"md5": md5.hex(), "sticker": bool(element.get(45003)),
                                        "url": "https://{}{}".format(host, path) if host and path.startswith("/") else ""})
        elif kind == FILE:
            out["text"].append("[文件] " + text(element.get(45402)))
        elif kind == VOICE:
            out["text"].append("[语音]")
        elif kind == VIDEO:
            out["text"].append("[视频]")
        elif kind == FACE:
            out["text"].append("[{}]".format(face_name(element.get(47601), text(element.get(47602)))))
        elif kind == MARKET_FACE:
            out["text"].append(text(element.get(80900)) or "[表情]")
        elif kind == ARK:
            try:
                out["text"].append(json.loads(text(element.get(47901))).get("prompt") or "[卡片]")
            except ValueError:
                out["text"].append("[卡片]")
        elif kind == REPLY:
            quoted = []
            for number, value in element["_parts"]:
                if number == 47423 and isinstance(value, bytes):
                    source = dict(fields(value))
                    quoted.append(text(source.get(45101)) or text(source.get(45815)))
            out["reply"] = "".join(quoted).strip()
        elif kind == GRAY_TIP:
            out["notice"] = True
            out["text"].append(gray_tip_text(element["_parts"]))
        elif kind == WALLET:
            out["text"].append("[红包]")
        elif kind == MARKDOWN:
            out["text"].append(MARKDOWN_LINK.sub(r"\1", text(element.get(48701))).strip())
        elif kind == FORWARD:
            out["text"].append("[聊天记录]")
        elif kind == CALL:
            out["text"].append(text(element.get(48153)) or "[通话]")
        elif kind == KEYBOARD:
            continue
        else:
            out["text"].append(text(element.get(45815)) or "[消息]")
    out["text"] = "".join(out["text"]).strip()
    return out


def chat_id(contact):
    """A chat's id that survives renames; the uid's "_" is outside the Worker's id alphabet and "." never occurs in it."""
    if contact["kind"] == GROUP:
        return "g" + str(contact["peer"])
    return str(contact["peer"]).replace("_", ".")


def group_settings(folder, key, contacts):
    """Per group chat id, whether QQ keeps it quiet and whether it sits in 群助手: the group's message setting
    (group_list column 60252) is 1 接收并提醒, 2 收进群助手, 3 屏蔽 or 4 接收不提醒."""
    masks = {str(row["code"]): row["mask"] for row in query(
        folder, key, 'SELECT "60001" AS code, "60252" AS mask FROM group_list;', "group_info.db")}
    muted, folded = {}, {}
    for contact in contacts:
        mask = masks.get(str(contact.get("peer"))) or masks.get(str(contact.get("uin")))
        if contact["kind"] == GROUP and isinstance(mask, int) and mask:
            muted[chat_id(contact)] = mask != 1
            folded[chat_id(contact)] = mask == 2
    return muted, folded


def recent(key, own_uin, after, names, limit, masks=False):
    """Messages of every chat after the cursor, oldest first and at most `limit`, each with its chat; and, per name in
    `names`, the chat with that name. Without a cursor it returns none and a cursor at the newest message."""
    folder = data_dir()
    contacts = [c for c in query(folder, key, 'SELECT "40010" AS kind, "40021" AS peer, "40030" AS uin, "40094" AS name, '
                                 '"40003" AS seq FROM recent_contact_v3_table WHERE "40010" IN ({}, {});'.format(DIRECT, GROUP))
                if isinstance(c.get("peer"), str) and c["peer"]]
    by_peer = {(c["kind"], c["peer"]): c for c in contacts}
    # A chat's unread count is its newest message's sequence number minus the last one read there.
    read_upto = {}
    for row in query(folder, key, 'SELECT "48901" AS k, hex("48902") AS b FROM msg_unread_info_table;'):
        try:
            record = dict(fields(dict(fields(bytes.fromhex(row["b"] or ""))).get(48902) or b""))
        except (ValueError, IndexError):
            continue
        if isinstance(record.get(41002), int):
            read_upto[row["k"]] = record[41002]
    unread = {}
    for contact in contacts:
        upto = read_upto.get("{}_{}".format(contact["kind"], contact.get("peer")))
        if upto is not None and isinstance(contact.get("seq"), int):
            unread[chat_id(contact)] = max(0, contact["seq"] - upto)
    muted, folded = group_settings(folder, key, contacts) if masks else (None, None)
    by_name = {}
    for contact in contacts:
        by_name.setdefault(squeeze(contact.get("name")), []).append(contact)

    def chat(contact):
        return {"id": chat_id(contact), "name": clean_name(contact.get("name")),
                "kind": "group" if contact["kind"] == GROUP else "direct", "peer": contact["peer"],
                "uin": str(contact.get("uin") or "")}
    named = {}
    everyone = {chat_id(c): chat(c) for c in contacts if clean_name(c.get("name"))}
    for name in names:
        matches = by_name.get(squeeze(name)) or []
        if len(matches) == 1:
            named[name] = chat(matches[0])
    tables = ((GROUP, "group_msg_table"), (DIRECT, "c2c_msg_table"))
    if not after:
        newest = max((int(row.get("t") or 0) for _, table in tables
                      for row in query(folder, key, 'SELECT max("40050") AS t FROM {};'.format(table))), default=0)
        return {"messages": [], "more": False, "start": [newest, []], "chats": named, "unread": unread,
                "muted": muted, "folded": folded, "everyone": everyone}
    seen = {str(i) for i in after[1]}
    columns = ('"40001" AS id, "40050" AS t, "40003" AS seq, "40011" AS mt, "40021" AS peer, "40033" AS uin, '
               '"40090" AS card, "40093" AS nick, hex("40800") AS body')
    rows = []
    for kind, table in tables:
        for row in query(folder, key, 'SELECT {} FROM {} WHERE "40050" >= {} ORDER BY "40050", "40003" LIMIT {};'.format(
                columns, table, int(after[0]), limit + len(seen) + 1)):
            if str(row["id"]) not in seen:
                rows.append((kind, row))
    rows.sort(key=lambda item: (int(item[1]["t"]), int(item[1].get("seq") or 0)))
    listed = []
    for kind, row in rows[:limit]:
        contact = by_peer.get((kind, row.get("peer")))
        decoded = decode_message(bytes.fromhex(row["body"]), own_uin) if row.get("body") else None
        listed.append({"id": str(row["id"]), "time": int(row["t"]), "chat": chat(contact) if contact else None,
                       "uin": str(row.get("uin") or ""), "own": str(row.get("uin") or "") == str(own_uin),
                       "name": clean_name(row.get("card") or row.get("nick")),
                       "notice": bool(decoded and decoded["notice"]) or row.get("mt") == GRAY_TIP_MESSAGE,
                       "text": decoded["text"] if decoded else "", "pictures": decoded["pictures"] if decoded else [],
                       "reply": decoded["reply"] if decoded else None,
                       "mentioned": bool(decoded and decoded["mentioned"])})
    return {"messages": listed, "more": len(rows) > limit, "chats": named, "unread": unread, "muted": muted,
            "folded": folded, "everyone": everyone}


RKEY = re.compile(rb"rkey=([A-Za-z0-9_\-]{20,400})")


def rkeys():
    """The download keys the running client holds for its pictures (they expire, so they are read when needed)."""
    pid, found = client_pid(), []
    with open("/proc/{}/maps".format(pid)) as maps, open("/proc/{}/mem".format(pid), "rb", 0) as memory:
        for line in maps:
            fields_ = line.split()
            start, end = (int(x, 16) for x in fields_[0].split("-"))
            if not fields_[1].startswith("rw") or end - start > 512 << 20:
                continue
            try:
                memory.seek(start)
                found.extend(RKEY.findall(memory.read(end - start)))
            except OSError:
                continue
    return {"rkeys": sorted({k.decode("ascii") for k in found})}


def message_picture(key, message_id, own_uin):
    """The last picture of one message, by its id."""
    folder = data_dir()
    for table in ("group_msg_table", "c2c_msg_table"):
        for row in query(folder, key, 'SELECT hex("40800") AS body FROM {} WHERE "40001" = {};'.format(table, int(message_id))):
            pictures = decode_message(bytes.fromhex(row["body"] or ""), own_uin)["pictures"]
            if pictures:
                return pictures[-1]
    return {}


def message_voice(key, message_id, name, limit):
    folder = data_dir()
    for kind, table in ((GROUP, "group_msg_table"), (DIRECT, "c2c_msg_table")):
        rows = query(folder, key, 'SELECT hex(m."40800") AS body, c."40094" AS name FROM {} m '
                                  'JOIN recent_contact_v3_table c ON c."40021" = m."40021" AND c."40010" = {} '
                                  'WHERE m."40001" = {};'.format(table, kind, int(message_id)))
        for row in rows:
            if clean_name(row.get("name")) != name:
                continue
            for number, element in fields(bytes.fromhex(row["body"] or "")):
                if number != 40800 or not isinstance(element, bytes):
                    continue
                parts = dict(fields(element))
                digest = parts.get(45406)
                if parts.get(45002) != VOICE or not isinstance(digest, bytes) or len(digest) != 16:
                    continue
                for path in glob.glob(folder + "/nt_data/Ptt/*/Ori/" + digest.hex() + ".amr"):
                    if 0 < os.path.getsize(path) <= limit:
                        with open(path, "rb") as handle:
                            data = handle.read()
                        if hashlib.md5(data).digest() == digest:
                            return {"audio": data.hex()}
    return {}


def main(request):
    try:
        if request.get("op") == "key":
            result = find_key()
        elif request.get("op") == "recent":
            result = recent(request["key"], request.get("self") or "", request.get("after"), request.get("names") or [],
                            max(1, min(int(request.get("limit") or 20), 100)), bool(request.get("masks")))
        elif request.get("op") == "rkeys":
            result = rkeys()
        elif request.get("op") == "message_picture":
            result = message_picture(request["key"], request["id"], request.get("self") or "")
        elif request.get("op") == "message_voice":
            result = message_voice(request["key"], request["id"], request["name"], int(request["limit"]))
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
