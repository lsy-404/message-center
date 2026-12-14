"""Reads the WeChat client's own databases inside a desktop container.

The adapter pipes this file into ``python3 -`` through ``docker exec`` with one call appended, ``main({...})``, and
reads one JSON object from stdout. It needs only the standard library (zstd included) and the image's ``sqlcipher``:

- ``{"op": "keys"}`` finds every database's key in the running client's memory (the container needs SYS_PTRACE) and
  returns ``{"keys": {path: hex}}``, each path relative to ``db_storage`` and each value the 32-byte key followed by
  the database's 16-byte salt;
- ``{"op": "recent", "keys": {...}, "after": [time, [ids]] | null, "limit": n, "names": [...]}`` returns the
  messages of every chat after the cursor, oldest first, each as shown in the client and with its chat (``id``,
  ``name``, ``kind``, ``peer``), whether more follow, and the chat for each of ``names`` that one chat bears:
  ``{"messages": [...], "more", "chats": {name: {...}}}``. A chat's ``id`` is its WeChat user name with ``_`` as
  ``.`` and ``@`` as ``:``, so it stays the same when the chat is renamed. Without a cursor it returns ``"start"``, a
  cursor at the newest message, and no messages. By chat id, ``"unread"`` is every chat's unread count, ``"muted"``
  whether each group chat is kept quiet, ``"folded"`` whether it sits in 折叠的群聊, and ``"everyone"`` every chat. A
  sticker message lists its picture as ``{"md5", "url", "sticker"}``;
- ``{"op": "avatars", "keys": {...}, "users": [...]}`` returns each user's (or group's) profile picture as
  ``{"avatars": {user: {"data": base64} | {"url": ...}}}``: the client's own copy from ``head_image.db`` when it has
  one, else the picture's address on WeChat's CDN from ``contact.db``;
- ``{"op": "message_picture", "keys": {...}, "id": <server id>}`` returns that picture message's image, decrypted
  into a file in the container, as ``{"path", "size", "md5"}``: the original or HD copy when the client downloaded
  one, else the thumbnail it keeps of every received picture.
"""

import base64
import compression.zstd
import glob
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ElementTree

ROOT = "/config/xwechat_files"
KVCOMM = "/config/.xwechat/net/kvcomm"
PICTURES = "/tmp/wechat-pictures"
IMAGE_V2 = b"\x07\x08V2\x08\x07"
IMAGE_HEADER = 15
PAGE = 4096
PRAGMAS = ("PRAGMA cipher_page_size=4096; PRAGMA kdf_iter=256000; PRAGMA cipher_hmac_algorithm=HMAC_SHA512; "
           "PRAGMA cipher_kdf_algorithm=PBKDF2_HMAC_SHA512;")
CIPHER_CONFIG = b"com.Tencent.WCDB.Config.Cipher"
# The cipher config keeps the raw key as x'<64 hex key><32 hex salt>', XOR-masked with a 32-byte mask.
BLOB_LENGTH = 99
MASK_LENGTH = 32
HEX = frozenset(b"0123456789abcdef")
PINNED, FOLDED = 0x800, 0x10000000
COMPRESSED = 4
TEXT, IMAGE, VOICE, CARD, VIDEO, STICKER, LOCATION, APP, CALL = 1, 3, 34, 42, 43, 47, 48, 49, 50
NOTICE, SYSTEM = 10000, 10002
PLACEHOLDERS = {IMAGE: "[图片]", VOICE: "[语音]", CARD: "[名片]", VIDEO: "[视频]", STICKER: "[动画表情]",
                LOCATION: "[位置]"}
APP_LABELS = {5: "链接", 6: "文件", 19: "聊天记录", 24: "笔记", 33: "小程序", 36: "小程序", 3: "音乐", 4: "视频",
              51: "视频号", 2000: "转账", 2001: "微信红包"}
APP_STICKER, APP_PAT = 8, 62
USER_NAME = re.compile(r"^[A-Za-z0-9_@.\-]{3,64}$")
MAX_AVATARS = 50
GROUP_SENDER = re.compile(r"^([A-Za-z0-9_@.\-]{3,64}):\n", re.S)


def storage():
    """The signed-in account's db_storage folder (the one whose message database changed last) and its user name."""
    folders = [d for d in glob.glob(ROOT + "/*/db_storage") if os.path.isfile(d + "/message/message_0.db")]
    if not folders:
        raise LookupError("store_missing")
    folder = max(folders, key=lambda d: os.path.getmtime(d + "/message/message_0.db"))
    account = os.path.basename(os.path.dirname(folder))
    # The folder is the user name with a short suffix.
    return folder, account.rsplit("_", 1)[0] if re.search(r"_[0-9a-f]{4}$", account) else account


def client_pid():
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open("/proc/{}/cmdline".format(entry), "rb") as handle:
                argv = handle.read().split(b"\x00")
        except OSError:
            continue
        if argv[0] in (b"/usr/bin/wechat", b"/opt/wechat/wechat") and not any(a.startswith(b"--type=") for a in argv):
            return int(entry)
    raise LookupError("client_not_running")


def page_matches(page, key):
    """Checks a raw key against a database's first page: its HMAC-SHA512 needs no cipher."""
    mac_key = hashlib.pbkdf2_hmac("sha512", key, bytes(b ^ 0x3a for b in page[:16]), 2, 32)
    mac = hmac.new(mac_key, page[16:PAGE - 64] + (1).to_bytes(4, "little"), hashlib.sha512).digest()
    return hmac.compare_digest(mac, page[PAGE - 64:PAGE])


def find_keys():
    folder, _ = storage()
    pages = {}
    for path in glob.glob(folder + "/**/*.db", recursive=True):
        with open(path, "rb") as handle:
            page = handle.read(PAGE)
        if len(page) == PAGE:
            pages[page[:16]] = (os.path.relpath(path, folder), page)
    pid = client_pid()
    blobs = set()
    with open("/proc/{}/maps".format(pid)) as maps, open("/proc/{}/mem".format(pid), "rb", 0) as memory:
        def read(address, size):
            try:
                memory.seek(address)
                return memory.read(size)
            except (OSError, OverflowError, ValueError):
                return b""
        chunks = []
        for line in maps:
            fields = line.split()
            start, end = (int(x, 16) for x in fields[0].split("-"))
            if not fields[1].startswith("r") or end - start > 1 << 30 or (len(fields) > 5 and fields[5].startswith("/dev")):
                continue
            data = read(start, end - start)
            if data:
                chunks.append((start, data))
        strings = [start + m.start() for start, data in chunks for m in re.finditer(re.escape(CIPHER_CONFIG), data)]
        # A map node refers to the config name as (pointer, length); the config it maps to holds (blob, length).
        for name in strings:
            pattern = re.escape(name.to_bytes(8, "little") + len(CIPHER_CONFIG).to_bytes(8, "little"))
            for start, data in chunks:
                for m in re.finditer(pattern, data):
                    node = read(start + m.start() - 0x10, 0x30)
                    if len(node) < 0x30:
                        continue
                    config = int.from_bytes(node[0x28:0x30], "little")
                    header = read(config + 0x98, 16)
                    if len(header) == 16 and int.from_bytes(header[8:], "little") == BLOB_LENGTH:
                        blob = read(int.from_bytes(header[:8], "little"), BLOB_LENGTH)
                        if len(blob) == BLOB_LENGTH:
                            blobs.add(blob)
    if not blobs:
        raise LookupError("key_not_found")
    # The mask is the one byte per position that turns every blob into x'<hex>'.
    mask = bytearray()
    for position in range(MASK_LENGTH):
        wanted = lambda i: {ord("x")} if i == 0 else {ord("'")} if i in (1, BLOB_LENGTH - 1) else HEX
        fits = [m for m in range(256) if all(blob[i] ^ m in wanted(i) for blob in blobs
                                             for i in range(position, BLOB_LENGTH, MASK_LENGTH))]
        if len(fits) != 1:
            raise LookupError("key_not_found")
        mask.append(fits[0])
    keys = {}
    for blob in blobs:
        plain = bytes(b ^ mask[i % MASK_LENGTH] for i, b in enumerate(blob))
        raw = bytes.fromhex(plain[2:-1].decode("ascii"))
        found = pages.get(raw[32:])
        if found and page_matches(found[1], raw[:32]):
            keys[found[0]] = raw.hex()
    if not keys:
        raise LookupError("key_not_found")
    return {"keys": keys}


def query(folder, keys, database, sql):
    """Rows of `sql` from a snapshot of a live database (main file plus its WAL)."""
    if database not in keys:
        raise LookupError("key_rejected")
    work = tempfile.mkdtemp(prefix="wechat-store-")
    path = folder + "/" + database
    try:
        shutil.copyfile(path, work + "/db")
        if os.path.isfile(path + "-wal"):
            shutil.copyfile(path + "-wal", work + "/db-wal")
        script = ".output /dev/null\nPRAGMA key=\"x'{}'\"; {}\n.output stdout\n.mode json\n{}\n".format(
            keys[database], PRAGMAS, sql)
        result = subprocess.run(["sqlcipher", work + "/db"], input=script.encode("utf-8"), capture_output=True, timeout=60)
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
        if not byte & 0x80:
            return value, at
        shift += 7


def fields(data):
    """The (number, value) pairs of a protobuf message; length-delimited values stay bytes."""
    out, at = [], 0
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


def member_names(buffer):
    """Each member's nickname in the group (群昵称), from the chat_room row's member list."""
    names = {}
    try:
        for number, value in fields(buffer):
            if number == 1 and isinstance(value, bytes):
                member = dict(fields(value))
                user, nick = member.get(1), member.get(2)
                if isinstance(user, bytes) and isinstance(nick, bytes) and nick:
                    names[user.decode("utf-8", "replace")] = nick.decode("utf-8", "replace")
    except (ValueError, IndexError):
        pass
    return names


def unpack(row, name):
    """A column that WCDB may have zstd-compressed: selected as hex when compressed, as text otherwise."""
    if row.get(name + "_z"):
        try:
            return compression.zstd.decompress(bytes.fromhex(row[name + "_z"])).decode("utf-8", "replace")
        except (ValueError, compression.zstd.ZstdError):
            return ""
    return row.get(name) or ""


def parse_xml(text):
    start = text.find("<")
    if start < 0:
        return None
    try:
        return ElementTree.fromstring(text[start:])
    except ElementTree.ParseError:
        return None


def node_text(root, path):
    node = root.find(path) if root is not None else None
    return (node.text or "").strip() if node is not None and node.text else ""


def sticker_pictures(kind, content):
    """The sticker of an emoji message as {"md5", "url", "sticker"} (the address is its original on WeChat's CDN), or
    none when the message carries no address."""
    if kind & 0xFFFFFFFF != STICKER:
        return []
    root = parse_xml(content)
    node = root.find(".//emoji") if root is not None else None
    md5, url = (node.get("md5") or "", node.get("cdnurl") or "") if node is not None else ("", "")
    return [{"md5": md5, "url": url, "sticker": True}] if re.fullmatch(r"[0-9a-f]{32}", md5) and url else []


def describe(kind, content, display):
    """The message as the client's chat list words it, a quoted reply, and whether it is a grey notice; None for
    messages the client does not show as chat (status changes, call signalling and the like)."""
    base = kind & 0xFFFFFFFF
    if base == TEXT:
        return content, None, False
    if base == VOICE:
        node = parse_xml(content)
        node = node.find(".//voicemsg") if node is not None else None
        length = int(node.get("voicelength") or 0) if node is not None and (node.get("voicelength") or "").isdigit() else 0
        return '[语音] {}"'.format(max(1, round(length / 1000))) if length else PLACEHOLDERS[VOICE], None, False
    if base == LOCATION:
        node = parse_xml(content)
        node = node.find(".//location") if node is not None else None
        place = ((node.get("poiname") or node.get("label") or "") if node is not None else "").strip()
        return "[位置] {}".format(place) if place else PLACEHOLDERS[LOCATION], None, False
    if base in PLACEHOLDERS:
        return PLACEHOLDERS[base], None, False
    if base == CALL:
        root = parse_xml(content)
        return ("[视频通话]" if root is not None and "video" in (node_text(root, ".//roomtype") + content[:200]).lower()
                else "[语音通话]"), None, False
    if base == APP:
        root = parse_xml(content)
        if root is None:
            return "[链接]", None, False
        app_type = int(node_text(root, ".//appmsg/type") or 0)
        title = node_text(root, ".//appmsg/title") or node_text(root, ".//appmsg/des")
        if app_type == APP_STICKER:
            return PLACEHOLDERS[STICKER], None, False
        if app_type == APP_PAT:
            # The title is the pat as the client words it for this account (我拍了拍 "name" 肩上的…).
            return node_text(root, ".//appmsg/title"), None, True
        if app_type == 57:
            refer = root.find(".//appmsg/refermsg")
            quoted = None
            if refer is not None:
                refer_type = int(node_text(refer, "type") or 0)
                refer_content = node_text(refer, "content")
                if refer_type == TEXT:
                    quoted = refer_content
                elif refer_type == APP:
                    quoted = "[{}] {}".format("链接", node_text(parse_xml(refer_content), ".//appmsg/title")).strip()
                else:
                    quoted = PLACEHOLDERS.get(refer_type, "[消息]")
                who = node_text(refer, "displayname")
                quoted = "{}: {}".format(who, quoted) if who and quoted else quoted
            return title, quoted, False
        if app_type == 51:
            nickname = node_text(root, ".//finderFeed/nickname")
            return "[视频号] {}".format("{}的动态".format(nickname) if nickname else title).strip(), None, False
        label = APP_LABELS.get(app_type, "链接")
        return "[{}] {}".format(label, title).strip() if title else "[{}]".format(label), None, False
    if base in (NOTICE, SYSTEM):
        root = parse_xml(content) if content.lstrip().startswith("<") else None
        if root is None:
            return (re.sub(r"<[^>]+>", "", content).strip(), None, True) if base == NOTICE else None
        if root.get("type") == "revokemsg":
            return node_text(root, ".//replacemsg") or node_text(root, ".//revokemsg/content"), None, True
        if root.get("type") == "pat":
            template = node_text(root, ".//template")
            return re.sub(r"\$\{([^}]+)\}", lambda m: display(m.group(1)), template), None, True
        return None
    return None


def recent(keys, after, names, limit):
    folder, own = storage()
    contacts = query(folder, keys, "contact/contact.db",
                     "SELECT c.username, c.remark, c.nick_name, c.flag, c.chat_room_notify, hex(r.ext_buffer) AS members "
                     "FROM contact c LEFT JOIN chat_room r ON r.username = c.username;")
    by_user = {c["username"]: c for c in contacts if c.get("username")}
    nicknames = {}
    for contact in contacts:
        if contact.get("members"):
            nicknames[contact["username"]] = member_names(bytes.fromhex(contact["members"]))
    sessions = query(folder, keys, "session/session.db",
                     "SELECT s.username, s.unread_count, s.is_hidden, n.session_title FROM SessionTable s "
                     "LEFT JOIN SessionNoContactInfoTable n ON n.username = s.username;")

    session_titles = {s.get("username"): s.get("session_title") for s in sessions}

    def title(user):
        contact = by_user.get(user) or {}
        return (contact.get("remark") or contact.get("nick_name") or session_titles.get(user) or "").strip()

    def chat(user, name):
        # "_" and "@" are outside the Worker's id alphabet; WeChat user names never hold "." or ":".
        return {"id": user.replace("_", ".").replace("@", ":"), "name": name,
                "kind": "group" if user.endswith("@chatroom") else "direct", "peer": user}

    everyone, unread, muted, folded, by_name = {}, {}, {}, {}, {}
    for session in sessions:
        user = session.get("username") or ""
        name = title(user)
        if not name or user.startswith("@") or session.get("is_hidden"):
            continue
        entry = chat(user, name)
        everyone[entry["id"]] = entry
        by_name.setdefault(name, []).append(entry)
        unread[entry["id"]] = int(session.get("unread_count") or 0)
        contact = by_user.get(user) or {}
        if user.endswith("@chatroom"):
            if contact.get("chat_room_notify") in (0, 1):
                muted[entry["id"]] = not contact["chat_room_notify"]
            folded[entry["id"]] = bool(int(contact.get("flag") or 0) & FOLDED)
    named = {}
    for name in names:
        if len(by_name.get(name) or []) == 1:
            named[name] = by_name[name][0]

    ids = {row["rowid"]: row["user_name"] for row in query(
        folder, keys, "message/message_0.db", "SELECT rowid, user_name FROM Name2Id;")}
    tables = {"Msg_" + hashlib.md5(user.encode("utf-8")).hexdigest(): user for user in ids.values() if user}
    present = [row["name"] for row in query(folder, keys, "message/message_0.db",
                                            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%';")]
    present = [table for table in present if table in tables]
    if not present:
        return {"messages": [], "more": False, "start": after or [0, []], "chats": named, "unread": unread,
                "muted": muted, "folded": folded, "everyone": everyone}
    if not after:
        newest = query(folder, keys, "message/message_0.db", "SELECT max(t) AS t FROM ({});".format(
            " UNION ALL ".join("SELECT max(create_time) AS t FROM {}".format(table) for table in present)))
        return {"messages": [], "more": False, "start": [int((newest[0] if newest else {}).get("t") or 0), []],
                "chats": named, "unread": unread, "muted": muted, "folded": folded, "everyone": everyone}
    seen = {str(i) for i in after[1]}
    columns = ("server_id AS id, local_type AS kind, real_sender_id AS sender, create_time AS t, sort_seq AS seq, "
               "CASE WHEN WCDB_CT_message_content = {c} THEN hex(message_content) END AS content_z, "
               "CASE WHEN WCDB_CT_message_content = {c} THEN NULL ELSE message_content END AS content, "
               "CASE WHEN WCDB_CT_source = {c} THEN hex(source) END AS source_z, "
               "CASE WHEN WCDB_CT_source = {c} THEN NULL ELSE source END AS source").format(c=COMPRESSED)
    sql = " UNION ALL ".join(
        "SELECT '{}' AS tbl, {} FROM {} WHERE create_time >= {} AND server_id != 0".format(table, columns, table, int(after[0]))
        for table in present)
    rows = [row for row in query(folder, keys, "message/message_0.db", "SELECT * FROM ({}) ORDER BY t, seq LIMIT {};".format(
        sql, limit + len(seen) + 1)) if str(row["id"]) not in seen]
    listed = []
    for row in rows[:limit]:
        user = tables[row["tbl"]]
        group = user.endswith("@chatroom")
        name = title(user)
        content = unpack(row, "content")
        sender = ids.get(row.get("sender")) or ""
        match = GROUP_SENDER.match(content) if group else None
        if match:
            sender, content = match.group(1), content[match.end():]
        own_message = sender == own

        def display(member):
            contact = by_user.get(member) or {}
            return (contact.get("remark") or (nicknames.get(user) or {}).get(member) or contact.get("nick_name")
                    or member).strip()
        described = describe(int(row.get("kind") or 0), content, display)
        entry = {"id": str(row["id"]), "time": int(row["t"]), "chat": chat(user, name) if name else None}
        if described is None or not described[0]:
            # A message the client does not show still moves the cursor past it.
            listed.append(dict(entry, chat=None, text="", pictures=[]))
            continue
        text, quoted, notice = described
        source = unpack(row, "source")
        at_list = node_text(parse_xml(source), ".//atuserlist") if "atuserlist" in source else ""
        listed.append(dict(entry, uin=sender, own=own_message, name=display(sender) if sender else "",
                           notice=notice, text=text, pictures=sticker_pictures(int(row.get("kind") or 0), content),
                           reply=quoted,
                           mentioned=own in at_list.split(",") or "notify@all" in at_list))
    return {"messages": listed, "more": len(rows) > limit, "chats": named, "unread": unread, "muted": muted,
            "folded": folded, "everyone": everyone}


def avatars(keys, users):
    folder, _ = storage()
    users = [user for user in dict.fromkeys(users) if isinstance(user, str) and USER_NAME.match(user)][:MAX_AVATARS]
    if not users:
        return {"avatars": {}}
    listed = ", ".join("'{}'".format(user) for user in users)
    images = {row["username"]: row["image"] for row in query(
        folder, keys, "head_image/head_image.db",
        "SELECT username, hex(image_buffer) AS image FROM head_image WHERE username IN ({});".format(listed))}
    urls = {row["username"]: row["url"] for row in query(
        folder, keys, "contact/contact.db",
        "SELECT username, small_head_url AS url FROM contact WHERE username IN ({});".format(listed))}
    found = {}
    for user in users:
        if images.get(user):
            found[user] = {"data": base64.b64encode(bytes.fromhex(images[user])).decode("ascii")}
        elif urls.get(user):
            found[user] = {"url": urls[user]}
    return {"avatars": found}


def image_key(account):
    """WeChat's V2 picture key: the first 16 hex digits of md5(<uin><user name>), and the low byte of the uin for the
    XOR-ed tail. The uin is the first number of the key statistics files the client writes."""
    for name in os.listdir(KVCOMM):
        match = re.match(r"^key_(\d+)_", name)
        if match:
            uin = int(match.group(1))
            return hashlib.md5("{}{}".format(uin, account).encode("ascii")).hexdigest()[:16].encode("ascii"), uin & 0xFF
    raise LookupError("picture_key_missing")


def decrypt_image(data, key, mask):
    """A V2 .dat picture: an AES-128-ECB head (PKCS7-padded), a plain middle and an XOR-ed tail."""
    if not data.startswith(IMAGE_V2) or len(data) < IMAGE_HEADER:
        raise LookupError("picture_format_unknown")
    aes_size = int.from_bytes(data[6:10], "little")
    xor_size = int.from_bytes(data[10:14], "little")
    body = data[IMAGE_HEADER:]
    padded = aes_size + 16 - aes_size % 16
    result = subprocess.run(["openssl", "enc", "-d", "-aes-128-ecb", "-K", key.hex(), "-nopad"],
                            input=body[:padded], capture_output=True, timeout=10)
    if result.returncode != 0:
        raise LookupError("picture_decrypt_failed")
    tail = body[len(body) - xor_size:] if xor_size else b""
    return result.stdout[:aes_size] + body[padded:len(body) - xor_size] + bytes(b ^ mask for b in tail)


def wxgf_to_jpeg(data, target):
    """WeChat's wxgf container wraps an HEVC frame; ffmpeg turns it into a JPEG."""
    start = data.find(b"\x00\x00\x00\x01")
    if start < 0:
        raise LookupError("picture_format_unknown")
    with tempfile.NamedTemporaryFile(suffix=".hevc", dir=PICTURES) as stream:
        stream.write(data[start:])
        stream.flush()
        result = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", stream.name, "-frames:v", "1", target],
                                capture_output=True, timeout=30)
    if result.returncode != 0 or not os.path.isfile(target):
        raise LookupError("picture_convert_failed")


def message_picture(keys, server_id):
    folder, account = storage()
    ids = {row["rowid"]: row["user_name"] for row in query(
        folder, keys, "message/message_0.db", "SELECT rowid, user_name FROM Name2Id;")}
    tables = {"Msg_" + hashlib.md5(user.encode("utf-8")).hexdigest(): user for user in ids.values() if user}
    present = [row["name"] for row in query(folder, keys, "message/message_0.db",
                                            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg_%';")]
    sql = " UNION ALL ".join("SELECT '{0}' AS tbl, hex(packed_info_data) AS packed FROM {0} WHERE server_id = {1}".format(
        table, int(server_id)) for table in present if table in tables)
    rows = query(folder, keys, "message/message_0.db", sql + ";") if sql else []
    if not rows:
        return {}
    md5 = None
    try:
        for number, value in fields(bytes.fromhex(rows[0]["packed"] or "")):
            if number == 3 and isinstance(value, bytes):
                inner = dict(fields(value)).get(4)
                if isinstance(inner, bytes) and re.match(rb"^[0-9a-f]{32}$", inner):
                    md5 = inner.decode("ascii")
    except (ValueError, IndexError):
        return {}
    if not md5:
        return {}
    chat = hashlib.md5(tables[rows[0]["tbl"]].encode("utf-8")).hexdigest()
    attach = os.path.join(os.path.dirname(folder), "msg", "attach", chat)
    found = None
    for suffix in ("_h.dat", ".dat", "_t.dat"):
        candidates = glob.glob(os.path.join(attach, "*", "Img", md5 + suffix))
        if candidates:
            found = candidates[0]
            break
    if not found:
        return {}
    key, mask = image_key(account)
    with open(found, "rb") as handle:
        data = decrypt_image(handle.read(), key, mask)
    os.makedirs(PICTURES, mode=0o700, exist_ok=True)
    target = os.path.join(PICTURES, md5 + (".jpg" if data[:4] == b"wxgf" else ".img"))
    if data[:4] == b"wxgf":
        wxgf_to_jpeg(data, target)
    else:
        with open(target, "wb") as handle:
            handle.write(data)
    return {"path": target, "size": os.path.getsize(target), "md5": md5}


def message_voice(keys, server_id, name, limit):
    folder, _ = storage()
    database = "message/media_0.db"
    rows = query(folder, keys, database,
                 "SELECT n.user_name AS user, hex(v.voice_data) AS audio FROM VoiceInfo v "
                 "JOIN Name2Id n ON n.rowid = v.chat_name_id WHERE v.svr_id = {} "
                 "AND length(v.voice_data) BETWEEN 1 AND {} LIMIT 2;".format(int(server_id), limit))
    if len(rows) != 1 or not rows[0].get("user"):
        return {}
    user = rows[0]["user"].replace("'", "''")
    contacts = query(folder, keys, "contact/contact.db",
                     "SELECT remark, nick_name FROM contact WHERE username = '{}';".format(user))
    contact = contacts[0] if contacts else {}
    title = contact.get("remark") or contact.get("nick_name")
    if not title:
        sessions = query(folder, keys, "session/session.db",
                         "SELECT session_title FROM SessionNoContactInfoTable WHERE username = '{}';".format(user))
        title = sessions[0].get("session_title") if sessions else ""
    if (title or "").strip() != name:
        return {}
    return {"audio": rows[0]["audio"]}


def main(request):
    try:
        if request.get("op") == "keys":
            result = find_keys()
        elif request.get("op") == "message_picture":
            result = message_picture(request.get("keys") or {}, int(request.get("id") or 0))
        elif request.get("op") == "message_voice":
            result = message_voice(request.get("keys") or {}, request["id"], request["name"], int(request["limit"]))
        elif request.get("op") == "avatars":
            result = avatars(request.get("keys") or {}, request.get("users") or [])
        elif request.get("op") == "recent":
            result = recent(request.get("keys") or {}, request.get("after"), request.get("names") or [],
                            max(1, min(int(request.get("limit") or 20), 100)))
        else:
            result = {"error": "op_unknown"}
    except LookupError as error:
        result = {"error": str(error)}
    print(json.dumps(result, ensure_ascii=False))
