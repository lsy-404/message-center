#!/usr/bin/env python3
"""Read new incoming texts from macOS Messages."""

import base64
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import uuid
from stat import S_ISREG
import sys
import time


MESSAGES_SERVICES = {"sms": "SMS", "imessage": "iMessage"}
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
APPLE_EPOCH_NS = 978_307_200_000_000_000
NS_PER_SECOND = 1_000_000_000
CHAT_LINK_GRACE_NS = 5 * NS_PER_SECOND
MAX_BODY_UNITS = 20_000
SHORT_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,199}")
PHONE = re.compile(r"\+?[0-9][0-9 ().-]{1,31}")
EMAIL = re.compile(r"[^\s@]+@[^\s@]+")

CANDIDATES = """
    SELECT ROWID AS rowid, date, destination_caller_id AS address
    FROM message
    WHERE ROWID > ? AND service = ? AND is_from_me = 0
      AND COALESCE(item_type, 0) = 0 AND COALESCE(associated_message_type, 0) = 0
    ORDER BY ROWID LIMIT ?
"""

MESSAGE = """
    SELECT m.guid, m.text, m.attributedBody AS attributed_body, m.cache_has_attachments AS has_attachments,
           h.id AS sender, c.guid AS chat_guid, c.chat_identifier, c.display_name, c.style,
           (SELECT COUNT(*) FROM chat_handle_join ch WHERE ch.chat_id = c.ROWID) AS member_count
    FROM message m
    LEFT JOIN handle h ON h.ROWID = m.handle_id
    JOIN chat c ON c.ROWID = (
        SELECT MIN(j.chat_id) FROM chat_message_join j WHERE j.message_id = m.ROWID
    )
    WHERE m.ROWID = ?
"""


class MessagesError(ValueError):
    pass


def normalize_address(address):
    if not isinstance(address, str):
        return None
    address = address.strip().casefold()
    if address.startswith(("tel:", "mailto:")):
        address = address.split(":", 1)[1].strip()
    if len(address) <= 254 and EMAIL.fullmatch(address):
        return address
    if PHONE.fullmatch(address):
        return re.sub(r"[^0-9]", "", address)
    return None


def canonical_phone(value):
    if not isinstance(value, str) or not re.fullmatch(r"[+0-9 ()-]+", value):
        return None
    number = re.sub(r"[ ()-]", "", value)
    return number if re.fullmatch(r"\+?[0-9]{3,15}", number) else None


def normalize_aliases(value):
    if not isinstance(value, list):
        raise MessagesError("messages_line_invalid")
    aliases = []
    for item in value:
        if not isinstance(item, str):
            raise MessagesError("messages_line_invalid")
        try:
            normalized = str(uuid.UUID(item))
        except ValueError:
            raise MessagesError("messages_line_invalid") from None
        if item.casefold() != normalized or normalized in aliases:
            raise MessagesError("messages_line_invalid")
        aliases.append(normalized)
    return aliases


def line_matches(value, address, aliases):
    if address is None:
        return normalize_address(value) is None
    return isinstance(value, str) and (normalize_address(value) == address or value.casefold() in aliases)


def attributed_text(blob):
    if not isinstance(blob, bytes) or not blob.startswith(b"\x04\x0bstreamtyped"):
        return None
    name = blob.find(b"NSString", 0, 256)
    if name < 0:
        return None
    marker = blob.find(b"\x01+", name + 8, name + 24)
    if marker < 0 or marker + 2 >= len(blob):
        return None
    offset = marker + 2
    length = blob[offset]
    offset += 1
    if length in (0x81, 0x82):
        width = 2 if length == 0x81 else 4
        if offset + width > len(blob):
            return None
        length = int.from_bytes(blob[offset:offset + width], "little")
        offset += width
    elif length > 0x7f:
        return None
    if offset + length > len(blob):
        return None
    try:
        return blob[offset:offset + length].decode("utf-8")
    except UnicodeDecodeError:
        return None


def apple_date_ns(value):
    if type(value) is not int or value <= 0:
        return 0
    return value * NS_PER_SECOND if value < 10**12 else value


def normalize_message(row, date_ns, service):
    guid = row["guid"]
    chat_guid = row["chat_guid"]
    if not guid or not SHORT_ID.fullmatch(guid) or not chat_guid:
        return None
    body = str(row["text"] or "")
    if not body.strip():
        decoded = attributed_text(row["attributed_body"])
        body = "[无法读取文本]" if decoded is None and row["attributed_body"] else decoded or ""
    body = body.replace("\ufffc", "").strip()
    if not body and row["has_attachments"]:
        body = "[附件]"
    if not body:
        return None
    body = body.encode("utf-16-le")[:MAX_BODY_UNITS * 2].decode("utf-16-le", errors="ignore")
    sender = str(row["sender"] or "").strip()
    name = str(row["display_name"] or "").strip()
    group = row["style"] == 43 or ";+;" in chat_guid
    title = name or ("群聊" if group else str(row["chat_identifier"] or sender).strip()) or "信息"
    occurred_at = APPLE_EPOCH + timedelta(microseconds=date_ns // 1000)
    number = canonical_phone(str(row["chat_identifier"] or ""))
    sender_number = canonical_phone(sender)
    external_id = ("sms:" + number if service == "SMS" and not group and row["member_count"] == 1 and number and sender_number == number
                   else chat_guid)
    event = {
        "externalId": guid,
        "conversationExternalId": external_id,
        "conversationTitle": title[:200],
        "conversationType": "group" if group else "direct",
        "trigger": "background" if group else "direct",
        "senderName": sender[:200] or "未知发件人",
        "occurredAt": occurred_at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "body": body,
    }
    if sender:
        encoded = base64.urlsafe_b64encode((normalize_address(sender) or sender).encode()).decode().rstrip("=")
        sender_id = "apple-" + encoded
        if SHORT_ID.fullmatch(sender_id):
            event["senderId"] = sender_id
    return event


def database_generation(path):
    info = path.stat()
    if not S_ISREG(info.st_mode):
        raise MessagesError("messages_db_unavailable")
    return "%s:%s:%s" % (info.st_dev, info.st_ino, getattr(info, "st_birthtime", 0))


def same_database(previous, current):
    if previous == current:
        return True
    if not isinstance(previous, str):
        return False
    # macOS can assign a different device number when remounting the same volume.
    old_device, _, old_file = previous.partition(":")
    _, inode, created = current.split(":")
    return (old_device.isdecimal() and int(inode) > 0 and float(created) > 0
            and old_file == f"{inode}:{created}")


def scan_page(db, request, source, service, address, aliases):
    position = db.execute("""
        SELECT MAX(COALESCE((SELECT MAX(ROWID) FROM message), 0),
                   COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'message'), 0))
    """).fetchone()[0]
    now = time.time_ns()
    line = {"service": service, "address": address}
    previous = request.get("cursor")
    if previous is None:
        db.execute(CANDIDATES, (position, service, 0))
        db.execute(MESSAGE, (None,))
        return {"source": source, "line": line, "rowid": position, "startNs": now - APPLE_EPOCH_NS}, [], False
    if not isinstance(previous, dict) or any(type(previous.get(key)) is not int or previous[key] < 0
                                             for key in ("rowid", "startNs")):
        raise MessagesError("messages_cursor_invalid")
    if not same_database(previous.get("source"), source) or position < previous["rowid"]:
        raise MessagesError("messages_db_changed")
    if previous.get("line") != line:
        raise MessagesError("messages_line_changed")

    limit = request["limit"]
    remaining = request["maxBytes"] - 2048
    cursor = {"source": source, "line": line, "rowid": previous["rowid"], "startNs": previous["startNs"]}
    rows = db.execute(CANDIDATES, (cursor["rowid"], service, limit + 1)).fetchall()
    messages = []
    for item in rows[:limit]:
        rowid = item["rowid"]
        date_ns = apple_date_ns(item["date"])
        if date_ns >= cursor["startNs"] and line_matches(item["address"], address, aliases):
            row = db.execute(MESSAGE, (rowid,)).fetchone()
            if row is None:
                # The chat association can become visible after the message row.
                first_seen = previous.get("unlinkedSince", now) if previous.get("unlinkedRow") == rowid else now
                if now - first_seen < CHAT_LINK_GRACE_NS:
                    cursor.update(unlinkedRow=rowid, unlinkedSince=first_seen)
                    return cursor, messages, False
            else:
                event = normalize_message(row, date_ns, service)
                if event is not None:
                    event_bytes = len(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1
                    if event_bytes > request["maxEventBytes"] - 512 or (not messages and event_bytes > remaining):
                        raise MessagesError("messages_event_too_large")
                    if event_bytes > remaining:
                        return cursor, messages, True
                    messages.append(event)
                    remaining -= event_bytes
        cursor["rowid"] = rowid

    more = len(rows) > limit
    if not more:
        cursor["rowid"] = position
    return cursor, messages, more


def scan(request, path):
    if (request.get("op") != "scan" or request.get("driver") not in MESSAGES_SERVICES
            or request.get("history") or "messagesAddress" not in request):
        raise MessagesError("messages_receive_only")
    service = MESSAGES_SERVICES[request["driver"]]
    raw_address = request["messagesAddress"]
    address = normalize_address(raw_address)
    aliases = normalize_aliases(request.get("messagesAddressAliases", []))
    if aliases and address is None:
        raise MessagesError("messages_line_invalid")
    if raw_address is not None and address is None:
        raise MessagesError("messages_line_invalid")

    try:
        with path.open("rb"):
            source = database_generation(path)
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            cursor, messages, more = scan_page(db, request, source, service, address, aliases)
            if source != database_generation(path):
                raise MessagesError("messages_db_changed")
    except PermissionError:
        raise MessagesError("messages_permission_denied") from None
    except OSError:
        raise MessagesError("messages_db_unavailable") from None
    except sqlite3.OperationalError as error:
        if str(error).startswith(("no such table", "no such column")):
            raise MessagesError("messages_db_incompatible") from None
        raise MessagesError("messages_db_unavailable") from None
    except sqlite3.DatabaseError:
        raise MessagesError("messages_db_incompatible") from None

    return {"ok": True, "sourceReadStatus": "complete", "health": "online", "active": True,
            "cursor": cursor, "messages": messages, "more": more}


APPLESCRIPT_SEND = r'''on run argv
    set targetId to read POSIX file (item 1 of argv) as «class utf8»
    set messageText to read POSIX file (item 2 of argv) as «class utf8»
    tell application "Messages" to send messageText to chat id targetId
end run'''


def open_database(path):
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)
    db.row_factory = sqlite3.Row
    return db


def send_target(db, number, address, aliases):
    chats = []
    for chat in db.execute("""
        SELECT ROWID AS rowid, guid, chat_identifier, style, last_addressed_handle, service_name
        FROM chat WHERE COALESCE(is_deleting_incoming_messages, 0) = 0
    """):
        if canonical_phone(chat["chat_identifier"]) != number:
            continue
        members = db.execute("""
            SELECT h.id FROM chat_handle_join j JOIN handle h ON h.ROWID = j.handle_id
            WHERE j.chat_id = ?
        """, (chat["rowid"],)).fetchall()
        if (chat["style"] == 43 or ";+;" in str(chat["guid"] or "") or len(members) != 1
                or canonical_phone(members[0]["id"]) != number):
            continue
        chats.append(chat)
    if len(chats) != 1:
        raise MessagesError("messages_target_ambiguous")
    chat = chats[0]
    if (chat["service_name"] != "SMS"
            or not line_matches(chat["last_addressed_handle"], address, aliases)):
        raise MessagesError("messages_line_unconfirmed")
    latest = db.execute("""
        SELECT m.ROWID AS rowid, m.service, m.destination_caller_id AS address,
               m.is_from_me, h.id AS sender
        FROM chat_message_join j JOIN message m ON m.ROWID = j.message_id
        LEFT JOIN handle h ON h.ROWID = m.handle_id
        WHERE j.chat_id = ? ORDER BY m.ROWID DESC LIMIT 1
    """, (chat["rowid"],)).fetchone()
    if (latest is None or latest["is_from_me"] not in (0, 1) or latest["service"] != "SMS" or not line_matches(latest["address"], address, aliases)
            or (not latest["is_from_me"] and canonical_phone(latest["sender"]) != number)):
        raise MessagesError("messages_line_unconfirmed")
    if not isinstance(chat["guid"], str) or not chat["guid"]:
        raise MessagesError("messages_target_ambiguous")
    return chat["rowid"], chat["guid"], latest["rowid"]


def send(request, path):
    external = request.get("conversationExternalId")
    number = external[4:] if isinstance(external, str) and external.startswith("sms:") else None
    body = request.get("body")
    if (request.get("driver") != "sms" or not number or canonical_phone(number) != number
            or not isinstance(body, str) or not body.strip() or len(body) > MAX_BODY_UNITS
            or request.get("attachments") or request.get("mentions")):
        return {"ok": False, "dispatched": False, "error": "messages_send_invalid"}
    address = normalize_address(request.get("messagesAddress"))
    if not canonical_phone(request.get("messagesAddress")) or address is None:
        return {"ok": False, "dispatched": False, "error": "messages_line_invalid"}
    aliases = normalize_aliases(request.get("messagesAddressAliases", []))
    try:
        source = database_generation(path)
        with closing(open_database(path)) as db:
            chat_id, chat_guid, latest_id = send_target(db, number, address, aliases)
            watermark = db.execute("SELECT COALESCE(MAX(ROWID), 0) FROM message").fetchone()[0]
        with closing(open_database(path)) as db:
            if source != database_generation(path) or send_target(db, number, address, aliases) != (chat_id, chat_guid, latest_id):
                raise MessagesError("messages_state_changed")
    except (MessagesError, OSError, sqlite3.Error):
        return {"ok": False, "dispatched": False, "error": "messages_target_unconfirmed"}
    try:
        with tempfile.TemporaryDirectory(prefix="messages-") as directory:
            target_path = Path(directory) / "target"
            body_path = Path(directory) / "body"
            for file_path, value in ((target_path, chat_guid), (body_path, body)):
                with file_path.open("w", encoding="utf-8") as handle:
                    handle.write(value)
            subprocess.run(["/usr/bin/osascript", "-e", APPLESCRIPT_SEND, str(target_path), str(body_path)],
                           check=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if source != database_generation(path):
                break
            with closing(open_database(path)) as db:
                rows = db.execute("""
                    SELECT m.guid, m.text, m.attributedBody AS attributed_body, m.destination_caller_id AS address,
                           m.is_sent, m.error
                    FROM chat_message_join j JOIN message m ON m.ROWID = j.message_id
                    WHERE j.chat_id = ? AND m.ROWID > ? AND m.service = 'SMS' AND m.is_from_me = 1
                """, (chat_id, watermark)).fetchall()
            matches = [row for row in rows if (row["text"] or attributed_text(row["attributed_body"]) or "") == body
                       and line_matches(row["address"], address, aliases)]
            if len(matches) == 1 and matches[0]["is_sent"] == 1 and matches[0]["error"] == 0 and matches[0]["guid"]:
                return {"ok": True, "receipt": str(matches[0]["guid"])}
            if len(matches) > 1 or any(row["error"] for row in matches):
                break
            time.sleep(0.5)
    except (OSError, sqlite3.Error, subprocess.SubprocessError):
        pass
    return {"uncertain": True, "error": "messages_send_unconfirmed"}


def main():
    try:
        request = json.load(sys.stdin)
        path = Path.home() / "Library" / "Messages" / "chat.db"
        result = send(request, path) if request.get("op") == "send" else scan(request, path)
    except MessagesError as error:
        result = {"ok": False, "sourceReadStatus": "failed", "error": str(error)}
    except (KeyError, OverflowError, TypeError, ValueError):
        result = {"ok": False, "sourceReadStatus": "failed", "error": "messages_scan_failed"}
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
