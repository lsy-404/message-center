#!/usr/bin/env python3
"""Small direct HTTPS relay for a device adapter process."""

import concurrent.futures
import contextlib
import json
import hashlib
import http.client
import os
import re
import selectors
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
import urllib.error
import urllib.parse
import urllib.request

from apple_messages_adapter import MESSAGES_SERVICES, normalize_address, normalize_aliases, canonical_phone
from command_signal import CommandSignal, SignalClosed
from conversation_profiles import sync_profiles, sync_sender_avatars
import network

if os.name == "posix":
    import fcntl

MAX_RESPONSE = 1024 * 1024
MAX_SCAN_RESPONSE = 900 * 1024
MAX_SOCKET_BODY = 900 * 1024
REQUEST_TIMEOUT = 20
MAX_CURSOR_BYTES = 65_536
MAX_EVENT = 256 * 1024
MAX_OUTBOX_BATCH_MESSAGES = 20
MAX_OUTBOX_BATCH_BYTES = MAX_SCAN_RESPONSE
MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024
MEDIA_CHUNK = 64 * 1024
MEDIA_UPLOAD_TIMEOUT = 600
STAGING_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,179}$")
IMAGE_MIME = re.compile(r"^image/[a-z0-9.+-]{1,100}$", re.IGNORECASE)
DEFAULT_OUTBOX_BYTES = 128 * 1024 * 1024
MAX_DELIVERIES_PER_PASS = 30
FETCH_ROUNDS_PER_POLL = 3
BURST_IDLE_SECONDS = 2.5
PARALLEL_FETCHES = 4
HEARTBEAT_MIN_INTERVAL = 30
HEARTBEAT_SIGNAL_INTERVAL = 600
COMMAND_POLL_FALLBACK = 600
ADAPTER_SCAN_TIMEOUT = 60
ADAPTER_SEND_TIMEOUT = 130
ADAPTER_FETCH_TIMEOUT = 180
ABORT_POLL = 0.25
CONTAINER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
# The brackets keep pkill from matching this shell's own command line.
RELEASE_INPUT = ("pkill -f '[m]c-input'; "
                 "xdotool keyup ctrl shift alt super Control_R Shift_R Alt_R Super_R; "
                 "xdotool mouseup 1; xdotool mouseup 2; xdotool mouseup 3; true")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        raise urllib.error.HTTPError(request.full_url, code, "redirect_refused", headers, response)


class SourceReadError(RuntimeError):
    pass


def _event_route(message):
    default_trigger = "background" if message.get("conversationType") == "group" else "direct"
    # System notices go through event ingestion, which shows them as notices instead of group chatter backups.
    background_group = (message.get("conversationType") == "group" and
                        message.get("trigger", default_trigger) == "background" and
                        message.get("isSelf") is not True and message.get("presentation") != "system")
    return "/api/connectors/group-text-backups" if background_group else "/api/connectors/events"


def _is_batchable(message):
    if not isinstance(message, dict):
        return False
    return (isinstance(message.get("body"), str) and bool(message["body"])
            and isinstance(message.get("attachments", []), list)
            and message.get("contentType") in (None, "", "text"))


def _is_late_attachment_enrichment(existing_body, incoming_body):
    try:
        existing = json.loads(existing_body)
        incoming = json.loads(incoming_body)
        if not isinstance(existing, dict) or not isinstance(incoming, dict):
            return False
        old_attachments = existing.get("attachments", [])
        new_attachments = incoming.get("attachments")
        if (old_attachments != []
                or not isinstance(new_attachments, list) or not new_attachments
                or existing.get("contentType") != "text"
                or incoming.get("contentType") != "mixed"):
            return False
        existing_immutable = {key: value for key, value in existing.items()
                              if key not in ("attachments", "contentType")}
        incoming_immutable = {key: value for key, value in incoming.items()
                              if key not in ("attachments", "contentType")}
        return (json.dumps(existing_immutable, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False)
                == json.dumps(incoming_immutable, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=False, allow_nan=False))
    except (AttributeError, TypeError, ValueError):
        return False




def _ack_count(response, key, maximum):
    value = response.get(key)
    if type(value) is not int or value < 0 or value > maximum:
        raise RuntimeError("invalid_event_ack")
    return value


def open_database(path):
    parent = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(parent):
        os.makedirs(parent, mode=0o700)
    db = sqlite3.connect(path, timeout=10)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA busy_timeout=10000")
    db.executescript("""
      CREATE TABLE IF NOT EXISTS cursors(connector_id TEXT NOT NULL, profile TEXT NOT NULL,
        value TEXT NOT NULL, PRIMARY KEY(connector_id,profile));
      CREATE TABLE IF NOT EXISTS outbox(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, connector_id TEXT NOT NULL, profile TEXT NOT NULL,
        external_id TEXT NOT NULL, body TEXT NOT NULL, size INTEGER NOT NULL,
        UNIQUE(connector_id, external_id));
      CREATE TABLE IF NOT EXISTS quiet_views(
        connector_id TEXT NOT NULL, profile TEXT NOT NULL, conversation_id TEXT NOT NULL, latest INTEGER NOT NULL,
        PRIMARY KEY(connector_id,profile,conversation_id));
      CREATE TABLE IF NOT EXISTS quiet_messages(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, connector_id TEXT NOT NULL, profile TEXT NOT NULL, conversation_id TEXT NOT NULL,
        external_id TEXT NOT NULL, body TEXT NOT NULL, saved_at INTEGER NOT NULL,
        UNIQUE(connector_id, external_id));
      CREATE INDEX IF NOT EXISTS quiet_group ON quiet_messages(connector_id, profile, conversation_id, seq);
      CREATE INDEX IF NOT EXISTS quiet_expiry ON quiet_messages(saved_at);
      CREATE TABLE IF NOT EXISTS command_ledger(
        connector_id TEXT NOT NULL, idempotency_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
        state TEXT NOT NULL,
        result TEXT, retryable INTEGER NOT NULL DEFAULT 0);
      CREATE UNIQUE INDEX IF NOT EXISTS command_ledger_key ON command_ledger(connector_id,idempotency_key);
      CREATE TABLE IF NOT EXISTS sync_digests(connector_id TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
        digest TEXT NOT NULL, PRIMARY KEY(connector_id,kind,key));
    """)
    return db


def connector_account(connector):
    """The account a device connector reads: its id is the kind and the account, such as qq-123456789."""
    prefix = str(connector.get("kind")) + "-"
    return connector["id"][len(prefix):] if connector["id"].startswith(prefix) else None


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def resolve_local_paths(config, config_path):
    base = os.path.dirname(os.path.abspath(config_path))
    config.setdefault("mediaDirectory", config["database"] + ".media")
    for key in ("database", "adapter", "mediaDirectory"):
        if not os.path.isabs(config[key]):
            config[key] = os.path.join(base, config[key])
    return config


class StagedFileMissing(RuntimeError):
    pass


class OperationAborted(RuntimeError):
    pass


class ActiveOperation:
    def __init__(self, connector_id, kind, command_id):
        self.connector_id = connector_id
        self.kind = kind
        self.command_id = command_id
        self.id = uuid.uuid4().hex
        self.abort = threading.Event()
        self.completed = False


def run_adapter(path, request, timeout=30, abort=None):
    deadline = time.monotonic() + timeout
    try:
        process = subprocess.Popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, bufsize=0,
                                   start_new_session=(os.name == "posix"))
    except OSError:
        raise RuntimeError("adapter_spawn_failed") from None
    selector = None
    output = bytearray()
    try:
        selector = selectors.DefaultSelector()
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdin, selectors.EVENT_WRITE, "input")
        selector.register(process.stdout, selectors.EVENT_READ, "output")
        request_bytes = memoryview(compact(request).encode("utf-8"))
        offset = 0
        input_open = True
        output_open = True
        while input_open or output_open:
            if abort is not None and abort.is_set():
                raise OperationAborted("operation_aborted")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("adapter_timeout")
            for key, _ in selector.select(min(remaining, ABORT_POLL)):
                if key.data == "input":
                    try:
                        written = os.write(process.stdin.fileno(), request_bytes[offset:offset + 16384])
                        offset += written
                    except BrokenPipeError:
                        offset = len(request_bytes)
                    except BlockingIOError:
                        continue
                    if offset >= len(request_bytes):
                        selector.unregister(process.stdin)
                        process.stdin.close()
                        input_open = False
                else:
                    try:
                        chunk = os.read(process.stdout.fileno(), 16384)
                    except BlockingIOError:
                        continue
                    if not chunk:
                        selector.unregister(process.stdout)
                        output_open = False
                        continue
                    output.extend(chunk)
                    if len(output) > MAX_RESPONSE:
                        raise RuntimeError("adapter_response_too_large")
        if abort is not None and abort.is_set():
            raise OperationAborted("operation_aborted")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("adapter_timeout")
        return_code = process.wait(timeout=remaining)
        if return_code != 0:
            raise RuntimeError("adapter_failed")
        value = json.loads(bytes(output).decode("utf-8"))
        if not isinstance(value, dict):
            raise RuntimeError("adapter_invalid_response")
        return value
    except Exception:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                if process.poll() is None:
                    process.kill()
        elif process.poll() is None:
            process.kill()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
        raise
    finally:
        if selector is not None:
            selector.close()
        if process.stdin:
            process.stdin.close()
        if process.stdout:
            process.stdout.close()


def adapter_timeout_for_request(request):
    operation = request.get("op") if isinstance(request, dict) else None
    if operation == "scan":
        return ADAPTER_SCAN_TIMEOUT
    if operation == "send":
        # Each file goes through the client's picker and upload before the next one.
        return ADAPTER_SEND_TIMEOUT + 120 * len(request.get("attachments") or [])
    if operation == "group_space":
        return 47
    if operation == "fetch":
        return ADAPTER_FETCH_TIMEOUT
    if operation in ("pat", "recall"):
        return ADAPTER_SEND_TIMEOUT
    raise ValueError("unsupported_adapter_operation")


class Relay:
    def __init__(self, config, db=None, adapter_call=None, http_call=None):
        self.config = config
        self.db = db or open_database(config["database"])
        self.adapter_call = adapter_call or (
            lambda req: run_adapter(config["adapter"], req, timeout=adapter_timeout_for_request(req),
                                    abort=self.read_cancel if req.get("op") == "scan" or (
                                        req.get("op") == "fetch" and req.get("open") is False) else
                                    self.active.abort if self.active else None))
        self.http_call = http_call or self.request
        self.base = config["serviceUrl"].rstrip("/")
        if not self.base.startswith("https://"):
            raise ValueError("https_required")
        self.connectors = config["connectors"]
        self.media_directory = os.path.abspath(config.get("mediaDirectory", config["database"] + ".media"))
        if not os.path.isdir(self.media_directory):
            os.makedirs(self.media_directory, mode=0o700)
        try:
            os.chmod(self.media_directory, 0o700)
        except OSError:
            pass
        if not self.connectors or len({item["id"] for item in self.connectors}) != len(self.connectors):
            raise ValueError("invalid_connector_configuration")
        if len({item["token"] for item in self.connectors}) != len(self.connectors):
            raise ValueError("connector_tokens_must_be_unique")
        messages_lines = set()
        messages_aliases = set()
        for connector in self.connectors:
            if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{7,199}", connector["id"]) or
                    len(connector["token"]) < 32):
                raise ValueError("invalid_connector_configuration")
            native_desktop = connector.get("nativeDesktop")
            if native_desktop is not None and (
                    not isinstance(native_desktop, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", native_desktop)):
                raise ValueError("invalid_native_desktop")
            if connector.get("kind") in MESSAGES_SERVICES:
                raw_address = connector.get("messagesAddress")
                line = (connector["kind"], normalize_address(raw_address))
                if ("messagesAddress" not in connector or (raw_address is not None and line[1] is None)
                        or line in messages_lines):
                    raise ValueError("invalid_messages_line_configuration")
                aliases = normalize_aliases(connector.get("messagesAddressAliases", []))
                if aliases and raw_address is None:
                    raise ValueError("invalid_messages_line_configuration")
                if any(alias in messages_aliases for alias in aliases):
                    raise ValueError("invalid_messages_line_configuration")
                messages_aliases.update(aliases)
                send_enabled = connector.get("receiveOnly", True) is False
                if (native_desktop is not None or not isinstance(connector.get("receiveOnly", True), bool)
                        or (send_enabled and (connector["kind"] != "sms" or not canonical_phone(raw_address)))):
                    raise ValueError("messages_receive_only")
                messages_lines.add(line)
        self.connector_by_id = {item["id"]: item for item in self.connectors}
        self.connector = self.connectors[0]["id"]
        self.health = {item["id"]: None for item in self.connectors}
        self.messages_scan_error = {}
        self.last_scan = {item["id"]: float("-inf") for item in self.connectors}
        self.scan_interval = {item["id"]: 300 for item in self.connectors}
        self.registered = set()
        self.flush_next_index = 0
        self.failures = {item["id"]: 0 for item in self.connectors}
        self.retry_at = {item["id"]: 0 for item in self.connectors}
        self.outbox_failures = {item["id"]: 0 for item in self.connectors}
        self.outbox_retry_at = {item["id"]: 0 for item in self.connectors}
        self.heartbeat_failures = {item["id"]: 0 for item in self.connectors}
        self.heartbeat_retry_at = {item["id"]: 0 for item in self.connectors}
        self.heartbeat_last_state = {item["id"]: None for item in self.connectors}
        self.heartbeat_last_sent = {item["id"]: float("-inf") for item in self.connectors}
        self.last_command_poll = {item["id"]: float("-inf") for item in self.connectors}
        self.signals = {}
        self.views = {}
        self.history_requests = {}
        self.quiet_accounts = set()
        self.next_quiet_cleanup = 0
        self.active = None
        self.signalled = set()
        self.space_request = None
        self.space_session = None
        self.signal_lock = threading.Lock()
        self.signal_wake = threading.Event()
        self.read_cancel = threading.Event()
        self.burst_until = 0

    def start_signals(self):
        for connector in self.connectors:
            signal_thread = CommandSignal(
                self.base, connector["id"], connector["token"], self.on_signal, self.on_abort, self.on_space,
                self.on_views if connector.get("kind") in {"qq", "wechat"} else None)
            self.signals[connector["id"]] = signal_thread
            signal_thread.start()

    def on_views(self, connector_id, groups, pull, older=False):
        if self.connector_by_id[connector_id]["kind"] not in {"qq", "wechat"} or not isinstance(groups, dict):
            return
        now = time.time()
        active = {key: min(until / 1000, now + 420) for key, until in groups.items()
                  if isinstance(key, str) and 0 < len(key) <= 500 and type(until) is int and until > now * 1000}
        with self.signal_lock:
            self.views[connector_id] = active
            pending = self.history_requests.setdefault(connector_id, {})
            for key in list(pending):
                if key not in active:
                    del pending[key]
            if isinstance(pull, str) and pull in active:
                pending.setdefault(pull, {"older": older, "left": 100, "latest": 0})
                self.signal_wake.set()

    def viewed_groups(self, connector_id):
        now = time.time()
        with self.signal_lock:
            return {key for key, until in self.views.get(connector_id, {}).items() if until > now}

    def history_batch(self, connector_id, group, page):
        connector = self.connector_by_id[connector_id]
        scope = connector_id, connector["profile"], group
        self.select_connector(connector)
        path = "/api/connectors/group-text-backups"
        if "after" not in page:
            cursor = self.db.execute(
                "SELECT latest FROM quiet_views WHERE connector_id=? AND profile=? AND conversation_id=?", scope
            ).fetchone()
            page["after"] = 0 if page["older"] or cursor is None else cursor[0]
        limit = min(page["left"], MAX_OUTBOX_BATCH_MESSAGES)
        rows = self.db.execute(
            "SELECT seq,body FROM quiet_messages WHERE connector_id=? AND profile=? AND conversation_id=? "
            "AND seq>? ORDER BY seq DESC LIMIT ?", (*scope, page["after"], limit + 1)).fetchall()
        messages, delivered = [], []
        payload = {"connectorId": connector_id, "messages": messages, "history": True}
        for seq, body in rows[:limit]:
            messages.append(json.loads(body))
            if len(compact(payload).encode("utf-8")) > MAX_SOCKET_BODY:
                messages.pop()
                break
            delivered.append((seq,))
        if rows and not messages:
            raise RuntimeError("event_too_large")
        if messages:
            if group not in self.viewed_groups(connector_id):
                return "offline"
            messages.reverse()
            response = self.http_call("POST", path, payload)
            self._validate_event_ack(path, response, len(messages))
            page["latest"] = max(page["latest"], rows[0][0])
            page["left"] -= len(messages)
        complete = len(rows) == len(messages) or not page["left"]
        with self.db:
            self.db.executemany("DELETE FROM quiet_messages WHERE seq=?", delivered)
            if complete and page["latest"]:
                self.db.execute(
                    "INSERT INTO quiet_views(connector_id,profile,conversation_id,latest) VALUES(?,?,?,?) "
                    "ON CONFLICT(connector_id,profile,conversation_id) DO UPDATE SET latest=max(latest,excluded.latest)",
                    (*scope, page["latest"]))
        if not complete:
            return "loading"
        more = self.db.execute(
            "SELECT 1 FROM quiet_messages WHERE connector_id=? AND profile=? AND conversation_id=? LIMIT 1",
            scope).fetchone()
        return "more" if more else "ready"

    def pull_history(self):
        with self.signal_lock:
            now = time.time()
            target = next(((key, group, page) for key, requests in self.history_requests.items()
                           for group, page in requests.items() if self.views[key].get(group, 0) > now), None)
        if target is None:
            return
        connector_id, group, page = target
        try:
            phase = self.history_batch(connector_id, group, page)
        except Exception:
            phase = "error"
        with self.signal_lock:
            pending = self.history_requests[connector_id]
            if pending.get(group) is not page:
                return
            del pending[group]
            if phase == "loading":
                pending[group] = page
            if any(self.history_requests.values()):
                self.signal_wake.set()
        if phase not in ("loading", "offline") and group in self.viewed_groups(connector_id):
            with contextlib.suppress(SignalClosed):
                self.signals[connector_id].send_frame({"t": "history", "id": group, "phase": phase,
                                                       "changed": bool(page["latest"])})

    def yield_background_reads(self, connector_id):
        if (self.health.get(connector_id)
                and time.monotonic() - self.last_scan[connector_id] < self.scan_interval[connector_id] + 25):
            self.read_cancel.set()

    def on_signal(self, connector_id, outbound=False):
        with self.signal_lock:
            self.signalled.add(connector_id)
            if outbound:
                self.yield_background_reads(connector_id)
        self.signal_wake.set()

    def on_space(self, connector_id, frame):
        if self.connector_by_id[connector_id].get("kind") != "qq":
            return False
        with self.signal_lock:
            if self.space_request:
                return False
            self.space_request = (connector_id, frame, time.monotonic())
            self.yield_background_reads(connector_id)
        self.signal_wake.set()
        return True

    def on_abort(self, connector_id, operation_id):
        active = self.active
        if active is not None and active.connector_id == connector_id and active.id == operation_id:
            active.abort.set()

    @contextlib.contextmanager
    def operation(self, kind, command_id=None, leased=False):
        """Publishes that the active connector's client is being driven, so the remote view locks and offers 终止;
        an aborted operation also frees any key or button the killed adapter left held in its container."""
        active = ActiveOperation(self.connector, kind, command_id)
        self.active = active
        if not leased:
            self.report_activity(active, "busy")
        try:
            yield active
        finally:
            self.active = None
            if active.abort.is_set():
                self.release_input(active.connector_id)
            if not active.completed:
                self.report_activity(active, "idle")

    def report_activity(self, active, state):
        signal_thread = self.signals.get(active.connector_id)
        if signal_thread is None or not signal_thread.connected:
            return
        payload = {"connectorId": active.connector_id, "state": state, "kind": active.kind, "operationId": active.id}
        if active.command_id:
            payload["commandId"] = active.command_id
        try:
            self.http_call("POST", "/api/connectors/activity", payload)
        except Exception:
            pass

    def release_input(self, connector_id):
        try:
            profile = self.connector_by_id[connector_id]["profile"]
            with open(os.path.splitext(os.path.abspath(self.config["adapter"]))[0] + ".json", encoding="utf-8") as handle:
                adapter_config = json.load(handle)
            name, docker = adapter_config["profiles"][profile]["container"], adapter_config["docker"]
            if not CONTAINER_NAME.match(name) or not os.path.isabs(docker):
                return
            subprocess.run([docker, "exec", name, "env", "DISPLAY=:20", "sh", "-c", RELEASE_INPUT],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
        except Exception:
            pass

    def command_poll_due(self, connector_id, signalled_only=False):
        """Due when the Worker announced a command, or, without a live signal socket, on every pass; a connected
        connector is still polled every COMMAND_POLL_FALLBACK seconds in case an announcement was lost."""
        with self.signal_lock:
            if connector_id in self.signalled:
                self.signalled.discard(connector_id)
                return True
        if signalled_only:
            return False
        signal_thread = self.signals.get(connector_id)
        return (signal_thread is None or not signal_thread.connected
                or time.monotonic() - self.last_command_poll[connector_id] >= COMMAND_POLL_FALLBACK)

    def close(self):
        self.db.close()

    def media_directory_for(self, connector_id):
        if not any(item["id"] == connector_id for item in self.connectors):
            raise RuntimeError("invalid_connector_media_directory")
        path = os.path.join(self.media_directory, connector_id)
        if os.path.commonpath([self.media_directory, os.path.abspath(path)]) != self.media_directory:
            raise RuntimeError("invalid_connector_media_directory")
        if not os.path.isdir(path):
            os.makedirs(path, mode=0o700, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
        return path

    def eligible(self, connector_id):
        return time.monotonic() >= self.retry_at[connector_id]

    def failed(self, connector_id):
        count = self.failures[connector_id] + 1
        self.failures[connector_id] = count
        self.retry_at[connector_id] = time.monotonic() + min(15 * (2 ** min(count - 1, 5)), 300)

    def succeeded(self, connector_id):
        self.failures[connector_id] = 0
        self.retry_at[connector_id] = 0

    def outbox_eligible(self, connector_id):
        return time.monotonic() >= self.outbox_retry_at[connector_id]

    def outbox_failed(self, connector_id):
        count = self.outbox_failures[connector_id] + 1
        self.outbox_failures[connector_id] = count
        self.outbox_retry_at[connector_id] = time.monotonic() + min(15 * (2 ** min(count - 1, 5)), 300)

    def outbox_succeeded(self, connector_id):
        self.outbox_failures[connector_id] = 0
        self.outbox_retry_at[connector_id] = 0

    def heartbeat_failed(self, connector_id):
        count = self.heartbeat_failures[connector_id] + 1
        self.heartbeat_failures[connector_id] = count
        self.heartbeat_retry_at[connector_id] = time.monotonic() + min(
            15 * (2 ** min(count - 1, 2)), 60)

    def heartbeat_succeeded(self, connector_id):
        self.heartbeat_failures[connector_id] = 0
        self.heartbeat_retry_at[connector_id] = 0

    def send_heartbeat(self, connector_id, state):
        now = time.monotonic()
        if now < self.heartbeat_retry_at[connector_id]:
            return False
        signal_thread = self.signals.get(connector_id)
        # The Worker counts a live signal socket as presence, so heartbeats then only need to carry state changes.
        interval = HEARTBEAT_SIGNAL_INTERVAL if signal_thread is not None and signal_thread.connected else HEARTBEAT_MIN_INTERVAL
        error = self.messages_scan_error.get(connector_id) if state == "fault" else None
        heartbeat = (state, error)
        if (self.heartbeat_last_state[connector_id] == heartbeat and
                now - self.heartbeat_last_sent[connector_id] < interval):
            return False
        self.select_connector(self.connector_by_id[connector_id])
        try:
            payload = {"connectorId": connector_id, "state": state}
            if error:
                payload["status"] = {"error": error}
            result = self.http_call("POST", "/api/connectors/heartbeat", payload)
            self.set_quiet_account(connector_id, result)
        except Exception:
            self.heartbeat_failed(connector_id)
            return False
        self.heartbeat_succeeded(connector_id)
        self.heartbeat_last_state[connector_id] = heartbeat
        self.heartbeat_last_sent[connector_id] = time.monotonic()
        return True

    def outbox_ceiling(self):
        return max(1, int(self.config.get("outboxMaxBytes", DEFAULT_OUTBOX_BYTES)) // len(self.connectors))

    def connector_heartbeat_state(self, connector_id):
        """`fault` when the last scan failed or scans stalled, `busy` while catching up (no scan yet since start, the
        source reported more, or the outbox holds more than one pass of deliveries or is full so scans wait), else
        `online`. `offline` is the Worker's call when the device stops reporting."""
        if self.health[connector_id] is False:
            return "fault"
        backlog = self.db.execute("SELECT COUNT(*) FROM outbox WHERE connector_id=?", (connector_id,)).fetchone()[0]
        if (self.health[connector_id] is None or self.scan_interval[connector_id] == 2
                or backlog > MAX_DELIVERIES_PER_PASS or self.count_bytes(connector_id) >= self.outbox_ceiling()):
            return "busy"
        if time.monotonic() - self.last_scan[connector_id] > self.scan_interval[connector_id] + 30:
            return "fault"
        return "online"

    def select_connector(self, connector):
        self.connector = connector["id"]
        self.active_connector = connector

    def headers(self):
        return {"Authorization": "Bearer " + self.active_connector["token"],
                "x-connector-id": self.connector,
                "User-Agent": "MessageCenterDevice/1.0",
                "Accept": "application/json"}

    def signal_call(self, method, path, headers, body):
        """One API call over the active connector's signal socket; returns (status, response text). The socket also
        carries the connector's presence, so a down socket fails the call and the caller's backoff applies."""
        signal_thread = self.signals.get(self.connector)
        if signal_thread is None:
            raise RuntimeError("signal_unavailable")
        try:
            return signal_thread.request(method, path, headers, body, REQUEST_TIMEOUT)
        except SignalClosed as error:
            raise RuntimeError("signal_" + str(error)) from None

    def https_call(self, method, path, headers, body):
        req = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(NoRedirect())
        try:
            with opener.open(req, timeout=REQUEST_TIMEOUT) as response:
                if response.geturl() != req.full_url:
                    raise RuntimeError("redirect_refused")
                raw = response.read(MAX_RESPONSE + 1)
                status = response.status
        except urllib.error.HTTPError as error:
            raw = error.read(MAX_RESPONSE + 1)
            status = error.code
        if len(raw) > MAX_RESPONSE:
            raise RuntimeError("response_too_large")
        return status, raw.decode("utf-8")

    def api_call(self, method, path, headers, body):
        """Sends a request with the active connector's credentials; frames the Worker would refuse as too large
        go over HTTPS directly. Returns (status, response text)."""
        headers = dict(headers)
        headers["Authorization"] = "Bearer " + self.active_connector["token"]
        headers["x-connector-id"] = self.connector
        if body is not None and len(body) > MAX_SOCKET_BODY:
            headers["User-Agent"] = "MessageCenterDevice/1.0"
            headers["Accept"] = "application/json"
            return self.https_call(method, path, headers, body)
        return self.signal_call(method, path, headers, body)

    def request(self, method, path, payload=None):
        data = None if payload is None else compact(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"} if data is not None else {}
        status, text = self.api_call(method, path, headers, data)
        try:
            value = json.loads(text) if text else {}
        except ValueError:
            raise RuntimeError("invalid_response") from None
        if not isinstance(value, dict) or value.get("ok") is False or status >= 400:
            raise RuntimeError(str(value.get("error", "http_" + str(status))) if isinstance(value, dict)
                               else "invalid_response")
        return value

    def count_bytes(self, connector_id=None):
        if connector_id is None:
            row = self.db.execute("SELECT COALESCE(SUM(size),0) FROM outbox").fetchone()
        else:
            row = self.db.execute("SELECT COALESCE(SUM(size),0) FROM outbox WHERE connector_id=?",
                                  (connector_id,)).fetchone()
        return int(row[0])

    def cleanup_unreferenced_media(self):
        for connector in self.connectors:
            connector_id = connector["id"]
            referenced = set()
            try:
                for (body,) in self.db.execute("SELECT body FROM outbox WHERE connector_id=?", (connector_id,)):
                    for attachment in json.loads(body).get("attachments", []):
                        key = attachment.get("stagingKey")
                        if isinstance(key, str) and STAGING_KEY.fullmatch(key):
                            referenced.add(key)
            except (ValueError, TypeError, AttributeError):
                continue
            try:
                with os.scandir(self.media_directory_for(connector_id)) as entries:
                    for entry in entries:
                        if entry.name not in referenced and not entry.is_dir(follow_symlinks=False):
                            try:
                                os.unlink(entry.path)
                            except OSError:
                                pass
            except OSError:
                pass

    def _outbox_prefix(self, connector_id, first_row):
        rows = self.db.execute(
            "SELECT seq,profile,external_id,body,size FROM outbox "
            "WHERE connector_id=? ORDER BY seq LIMIT ?",
            (connector_id, MAX_OUTBOX_BATCH_MESSAGES),
        ).fetchall()
        if not rows or rows[0] != first_row:
            raise RuntimeError("outbox_head_changed")
        try:
            first_message = json.loads(first_row[3])
        except (TypeError, ValueError):
            return [first_row], [None]
        if not _is_batchable(first_message):
            return [first_row], [first_message]
        selected_rows = [first_row]
        selected_messages = [first_message]
        route = _event_route(first_message)
        payload = {"connectorId": connector_id, "messages": selected_messages}
        if len(compact(payload).encode("utf-8")) > MAX_OUTBOX_BATCH_BYTES:
            raise RuntimeError("outbox_batch_payload_too_large")
        for row in rows[1:]:
            if row[1] != first_row[1]:
                break
            try:
                message = json.loads(row[3])
            except (TypeError, ValueError):
                break
            if not _is_batchable(message) or _event_route(message) != route:
                break
            candidate_messages = selected_messages + [message]
            candidate_payload = {"connectorId": connector_id, "messages": candidate_messages}
            if len(compact(candidate_payload).encode("utf-8")) > MAX_OUTBOX_BATCH_BYTES:
                break
            selected_rows.append(row)
            selected_messages.append(message)
        return selected_rows, selected_messages

    def _validate_event_ack(self, path, response, expected_count):
        if not isinstance(response, dict) or response.get("ok") is not True:
            raise RuntimeError("event_not_acknowledged")
        if _ack_count(response, "received", expected_count) != expected_count:
            raise RuntimeError("event_not_acknowledged")
        if path == "/api/connectors/events":
            _ack_count(response, "inserted", expected_count)
            _ack_count(response, "upgraded", expected_count)
            _ack_count(response, "promoted", expected_count)
            if _ack_count(response, "suppressed", expected_count) != 0:
                raise RuntimeError("event_not_acknowledged")
        elif path == "/api/connectors/group-text-backups":
            _ack_count(response, "inserted", expected_count)
            _ack_count(response, "normalizedInserted", expected_count)
            if type(response.get("retentionDays")) is not int or response["retentionDays"] != 30:
                raise RuntimeError("event_not_acknowledged")
        else:
            raise RuntimeError("event_route_unavailable")

    def _delete_outbox_prefix(self, connector_id, rows):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            for seq, profile, external_id, body, size in rows:
                cursor = self.db.execute(
                    "DELETE FROM outbox WHERE seq=? AND connector_id=? AND profile=? "
                    "AND external_id=? AND body=? AND size=?",
                    (seq, connector_id, profile, external_id, body, size),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("outbox_prefix_changed")
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def scan_profile(self, profile, history=False):
        ceiling = self.outbox_ceiling()
        if self.count_bytes(self.connector) >= ceiling:
            return None
        row = self.db.execute("SELECT value FROM cursors WHERE connector_id=? AND profile=?",
                              (self.connector, profile)).fetchone()
        cursor = json.loads(row[0]) if row else None
        limit = max(1, min(int(self.config.get("pageLimit", 100)), 100))
        remaining = max(0, ceiling - self.count_bytes(self.connector))
        connector = self.connector_by_id[self.connector]
        driver = connector.get("kind")
        if driver not in {"qq", "wechat"} and driver not in MESSAGES_SERVICES:
            raise RuntimeError("unsupported_connector_driver")
        scan_request = {"op": "scan", "driver": driver,
                                        "profile": profile, "account": connector_account(connector), "cursor": cursor,
                                        "limit": limit, "maxBytes": MAX_SCAN_RESPONSE,
                                        "maxEventBytes": MAX_EVENT, "mediaDirectory": self.media_directory_for(self.connector),
                                        "maxMediaBytes": remaining, "history": bool(history)}
        viewed = self.viewed_groups(self.connector)
        if driver in {"qq", "wechat"}:
            scan_request.update(alwaysQuiet=self.connector in self.quiet_accounts, viewedGroups=sorted(viewed))
        if driver in MESSAGES_SERVICES:
            scan_request["messagesAddress"] = connector["messagesAddress"]
            scan_request["messagesAddressAliases"] = connector.get("messagesAddressAliases", [])
        try:
            result = self.adapter_call(scan_request)
        except OperationAborted:
            # No cursor has been committed, so the interrupted read can resume after the burst.
            return None
        except Exception as error:
            raise SourceReadError("source_read_failed") from error
        if not isinstance(result, dict):
            raise RuntimeError("invalid_scan_result")
        source_read_status = result.get("sourceReadStatus")
        if ("sourceReadOk" in result
                or type(source_read_status) is not str
                or source_read_status not in {"complete", "failed"}):
            raise RuntimeError("invalid_scan_result")
        if source_read_status == "failed":
            if result.get("ok") is not False:
                raise RuntimeError("invalid_scan_result")
            code = result.get("error")
            raise SourceReadError(code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,40}", code) else "source_read_failed")
        if (result.get("ok") is not True or "cursor" not in result or
                not isinstance(result.get("messages"), list)):
            raise RuntimeError("invalid_scan_result")
        health = result.get("health")
        if not isinstance(health, str) or health not in {"online", "degraded"}:
            raise RuntimeError("invalid_scan_health")
        if len(compact(result).encode("utf-8")) > MAX_SCAN_RESPONSE:
            raise RuntimeError("scan_response_too_large")
        messages = result["messages"]
        if len(messages) > limit:
            raise RuntimeError("scan_page_too_large")
        quiet = set(result.get("quietGroups", [])) if driver in {"qq", "wechat"} else set()
        deferred = []
        saved = int(time.time())
        encoded = []
        staged_bytes = 0
        page_ids = {}
        for message in messages:
            if (not isinstance(message, dict) or not isinstance(message.get("externalId"), str) or
                    not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,199}", message["externalId"])):
                raise RuntimeError("invalid_event")
            if (not isinstance(message.get("conversationExternalId"), str) or not message["conversationExternalId"] or
                    not isinstance(message.get("conversationTitle"), str) or not message["conversationTitle"] or
                    not isinstance(message.get("senderName"), str) or not message["senderName"] or
                    not isinstance(message.get("occurredAt"), str) or
                    not isinstance(message.get("body", ""), str) or
                    not isinstance(message.get("context", []), list) or len(message.get("context", [])) > 20):
                raise RuntimeError("invalid_event")
            try:
                datetime.fromisoformat(message["occurredAt"].replace("Z", "+00:00"))
            except ValueError:
                raise RuntimeError("invalid_event_time")
            conversation_type = message.get("conversationType", "direct")
            trigger = message.get("trigger", "direct" if conversation_type != "group" else "background")
            if conversation_type not in ("direct", "group"):
                raise RuntimeError("invalid_event")
            if trigger not in (("mention", "explicit_request", "background") if conversation_type == "group" else ("direct",)):
                raise RuntimeError("invalid_event")
            if "isSelf" in message and type(message["isSelf"]) is not bool:
                raise RuntimeError("invalid_event")
            if "presentation" in message and (message["presentation"] != "system" or message.get("isSelf") is not False):
                raise RuntimeError("invalid_event_presentation")
            attachments = message.get("attachments", [])
            if attachments is None:
                attachments = []
            if not isinstance(attachments, list) or len(attachments) > 20:
                raise RuntimeError("invalid_attachments")
            normalized_attachments = []
            for attachment in attachments:
                normalized_attachments.append(self.validate_staged_attachment(attachment))
            if conversation_type == "group" and trigger == "background" and message.get("isSelf") is not True:
                body = message.get("body", "")
                if not body.strip() and normalized_attachments:
                    message["body"] = "[图片]"
                    body = message["body"]
                try:
                    body_length = len(body.encode("utf-16-le")) // 2
                except UnicodeEncodeError:
                    raise RuntimeError("invalid_group_text_backup")
                if (not body.strip() or body_length > 20000):
                    raise RuntimeError("invalid_group_text_backup")
            if normalized_attachments:
                message["attachments"] = normalized_attachments
            media_size = sum(item["sizeBytes"] for item in normalized_attachments)
            for context_item in message.get("context", []):
                if not isinstance(context_item, dict) or not isinstance(context_item.get("receivedAt"), str):
                    raise RuntimeError("invalid_event_context")
                try:
                    datetime.fromisoformat(context_item["receivedAt"].replace("Z", "+00:00"))
                except ValueError:
                    raise RuntimeError("invalid_event_context")
            if message.get("observedAt") is not None:
                if not isinstance(message["observedAt"], str):
                    raise RuntimeError("invalid_event")
                try:
                    datetime.fromisoformat(message["observedAt"].replace("Z", "+00:00"))
                except ValueError:
                    raise RuntimeError("invalid_event")
            raw = compact({"connectorId": self.connector, "messages": [message]}).encode("utf-8")
            if len(raw) > MAX_EVENT:
                raise RuntimeError("event_too_large")
            body = compact(message)
            previous = page_ids.get(message["externalId"])
            if previous is not None and previous != body:
                raise RuntimeError("event_id_conflict_in_page")
            if previous is None:
                staged_bytes += media_size
                if staged_bytes > remaining:
                    raise RuntimeError("media_budget_exceeded")
                page_ids[message["externalId"]] = body
                group = message["conversationExternalId"]
                if group in quiet and group not in viewed and _event_route(message) == "/api/connectors/group-text-backups":
                    # Media stays in the client's cache and is fetched by message id when opened.
                    message.pop("attachments", None)
                    deferred.append((self.connector, profile, group, message["externalId"], compact(message), saved))
                else:
                    encoded.append((self.connector, profile, message["externalId"], body, len(raw) + media_size))
        candidate = compact(result.get("cursor"))
        if len(candidate.encode("utf-8")) > MAX_CURSOR_BYTES:
            raise RuntimeError("cursor_too_large")
        profiles = result.get("conversationProfiles", [])
        if quiet and isinstance(profiles, list):
            for item in profiles:
                if not isinstance(item, dict):
                    continue
                group = item.get("conversationExternalId")
                if group in quiet and group not in viewed:
                    for key in ("lastMessagePreview", "lastMessageAt", "unreadCount", "unreadObservedAt"):
                        item.pop(key, None)
        sync_profiles(self, profiles)
        for group, title in {m["conversationExternalId"]: m["conversationTitle"] for m in messages
                             if m["conversationExternalId"] in quiet}.items():
            if not self.db.execute(
                    "SELECT 1 FROM sync_digests WHERE connector_id=? AND kind='profile' AND key=?",
                    (self.connector, group)).fetchone():
                profile_item = {"conversationExternalId": group, "displayName": title[:200], "conversationType": "group"}
                if self.connector not in self.quiet_accounts:
                    profile_item["muted"] = True
                sync_profiles(self, [profile_item])
        sync_sender_avatars(self, result.get("senderAvatars", []))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            current = self.count_bytes(self.connector)
            capacity_delta = 0
            inserts = []
            enrichments = []
            for item in encoded:
                existing = self.db.execute(
                    "SELECT seq,profile,body,size FROM outbox WHERE connector_id=? AND external_id=?",
                    (item[0], item[2]),
                ).fetchone()
                if existing is None:
                    inserts.append(item)
                    capacity_delta += item[4]
                    continue
                if existing[1] != item[1]:
                    raise RuntimeError("event_id_conflict_in_outbox")
                if existing[2] == item[3]:
                    continue
                if not _is_late_attachment_enrichment(existing[2], item[3]):
                    raise RuntimeError("event_id_conflict_in_outbox")
                enrichments.append((existing[0], item[0], item[1], item[2],
                                    existing[2], existing[3], item[3], item[4]))
                capacity_delta += item[4] - existing[3]
            ceiling = max(1, int(self.config.get("outboxMaxBytes", DEFAULT_OUTBOX_BYTES)) // len(self.connectors))
            if current + capacity_delta > ceiling:
                self.db.rollback()
                return None
            if deferred:
                self.db.executemany(
                    "INSERT INTO quiet_messages(connector_id,profile,conversation_id,external_id,body,saved_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(connector_id,external_id) DO NOTHING", deferred)
            cleanup_due = driver in {"qq", "wechat"} and saved >= self.next_quiet_cleanup
            if cleanup_due:
                self.db.execute("DELETE FROM quiet_messages WHERE saved_at < ?", (saved - 30 * 86400,))
            for item in inserts:
                self.db.execute("INSERT OR IGNORE INTO outbox(connector_id,profile,external_id,body,size) VALUES(?,?,?,?,?)", item)
            for seq, connector_id, profile, external_id, old_body, old_size, new_body, new_size in enrichments:
                updated = self.db.execute(
                    "UPDATE outbox SET body=?,size=? WHERE seq=? AND connector_id=? AND profile=? "
                    "AND external_id=? AND body=? AND size=?",
                    (new_body, new_size, seq, connector_id, profile, external_id, old_body, old_size),
                )
                if updated.rowcount != 1:
                    raise RuntimeError("outbox_prefix_changed")
            self.db.execute("INSERT INTO cursors(connector_id,profile,value) VALUES(?,?,?) "
                            "ON CONFLICT(connector_id,profile) DO UPDATE SET value=excluded.value",
                            (self.connector, profile, candidate))
            self.db.commit()
            if cleanup_due:
                self.next_quiet_cleanup = saved + 3600
        except Exception:
            self.db.rollback()
            raise
        active = result.get("active") is True
        self.scan_interval[self.connector] = 2 if result.get("more") is True else (5 if active else 300)
        return result.get("health") == "online"

    def validate_staged_attachment(self, attachment, any_type=False):
        if not isinstance(attachment, dict):
            raise RuntimeError("invalid_attachment")
        key = attachment.get("stagingKey")
        if not isinstance(key, str) or not STAGING_KEY.fullmatch(key):
            raise RuntimeError("invalid_staging_key")
        external_id = attachment.get("externalId")
        file_name = attachment.get("fileName")
        mime_type = attachment.get("mimeType")
        size = attachment.get("sizeBytes")
        expected_hash = attachment.get("sha256")
        presentation = attachment.get("presentation")
        if (presentation not in (None, "sticker") or (presentation and not str(mime_type).startswith("image/")) or
                not isinstance(external_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,199}", external_id) or
                not isinstance(file_name, str) or not file_name or len(file_name) > 255 or
                any(ord(character) < 32 or ord(character) == 127 for character in file_name) or
                not isinstance(mime_type, str) or not (IMAGE_MIME.fullmatch(mime_type) or
                                                       (any_type and mime_type in ("application/octet-stream", "audio/wav"))) or
                not isinstance(size, int) or isinstance(size, bool) or size < 1 or size > MAX_ATTACHMENT_BYTES or
                not isinstance(expected_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_hash)):
            raise RuntimeError("invalid_attachment_metadata")
        media_directory = self.media_directory_for(self.connector)
        path = os.path.join(media_directory, key)
        if os.path.commonpath([media_directory, os.path.abspath(path)]) != media_directory:
            raise RuntimeError("invalid_staging_key")
        if os.path.islink(path) or not os.path.isfile(path):
            raise RuntimeError("staged_file_missing")
        digest = hashlib.sha256()
        observed = 0
        with open(path, "rb") as source:
            while True:
                chunk = source.read(MEDIA_CHUNK)
                if not chunk:
                    break
                observed += len(chunk)
                if observed > size or observed > MAX_ATTACHMENT_BYTES:
                    raise RuntimeError("staged_file_size_mismatch")
                digest.update(chunk)
        if observed != size or digest.hexdigest() != expected_hash:
            raise RuntimeError("staged_file_integrity_mismatch")
        return {"externalId": external_id, "fileName": file_name,
                "mimeType": mime_type, "sizeBytes": size, "sha256": expected_hash,
                "stagingKey": key, **({"presentation": presentation} if presentation else {})}

    def upload_attachment(self, message, attachment, deadline=None):
        parsed = urllib.parse.urlsplit(self.base)
        if parsed.scheme != "https" or not parsed.hostname:
            raise RuntimeError("https_required")
        file_id = attachment["externalId"]
        path = os.path.join(self.media_directory_for(self.connector), attachment["stagingKey"])
        if not os.path.isfile(path):
            raise StagedFileMissing(path)
        target = parsed.path + "/api/connectors/files/" + urllib.parse.quote(file_id, safe="")
        connection = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=30)
        if deadline is None:
            deadline = time.monotonic() + MEDIA_UPLOAD_TIMEOUT
        headers = dict(self.headers())
        headers.update({"Content-Type": attachment["mimeType"],
                        "Content-Length": str(attachment["sizeBytes"]),
                        "x-conversation-id": str(message["conversationExternalId"]),
                        "x-file-external-id": file_id,
                        "x-file-name": urllib.parse.quote(attachment["fileName"], safe=""),
                        "x-content-sha256": attachment["sha256"]})
        try:
            connection.putrequest("PUT", target)
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.endheaders()
            with open(path, "rb") as source:
                while True:
                    chunk = source.read(MEDIA_CHUNK)
                    if not chunk:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise RuntimeError("attachment_upload_timeout")
                    sock = getattr(connection, "sock", None)
                    if sock:
                        sock.settimeout(min(30, remaining))
                    connection.send(chunk)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("attachment_upload_timeout")
            sock = getattr(connection, "sock", None)
            if sock:
                sock.settimeout(min(30, remaining))
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE or response.status < 200 or response.status >= 300:
                raise RuntimeError("attachment_upload_failed")
            value = json.loads(raw.decode("utf-8")) if raw else {}
            if value.get("ok") is not True:
                raise RuntimeError("attachment_upload_failed")
            return value
        finally:
            connection.close()

    def flush_one(self):
        count = len(self.connectors)
        order = [(self.flush_next_index + offset) % count for offset in range(count)]
        for index in order:
            connector = self.connectors[index]
            connector_id = connector["id"]
            if not self.outbox_eligible(connector_id):
                continue
            row = self.db.execute("SELECT seq,profile,external_id,body,size FROM outbox "
                                  "WHERE connector_id=? ORDER BY seq LIMIT 1",
                                  (connector_id,)).fetchone()
            if row is None:
                continue
            try:
                profile = row[1]
                self.select_connector(connector)
                rows, messages = self._outbox_prefix(connector_id, row)
                staged = []
                for message in messages:
                    uploaded = []
                    for attachment in (message.get("attachments") or []) if isinstance(message, dict) else []:
                        try:
                            self.upload_attachment(message, attachment)
                        except StagedFileMissing:
                            # It can never upload; the message goes without it and stays fetchable.
                            continue
                        uploaded.append(attachment)
                    staged += uploaded
                    if uploaded:
                        message["attachments"] = [{key: value for key, value in attachment.items()
                                                   if key != "stagingKey"} for attachment in uploaded]
                    elif isinstance(message, dict):
                        message.pop("attachments", None)
                message = messages[0]
                path = _event_route(message)
                response = self.http_call("POST", path,
                                          {"connectorId": connector_id, "messages": messages})
                self._validate_event_ack(path, response, len(rows))
            except Exception:
                self.outbox_failed(connector_id)
                continue
            self._delete_outbox_prefix(connector_id, rows)
            for attachment in staged:
                try:
                    os.remove(os.path.join(self.media_directory_for(connector_id), attachment["stagingKey"]))
                except OSError:
                    pass
            self.outbox_succeeded(connector_id)
            self.flush_next_index = (index + 1) % count
            return connector_id
        return None

    def complete(self, command, result):
        self.http_call("POST", "/api/connectors/commands/" + urllib.parse.quote(command["id"], safe="") + "/complete",
                       {"connectorId": self.connector, "leaseToken": command["leaseToken"], **result})

    def fetch_media(self, command, profile):
        """Only automatic reads can yield their lease when a send arrives."""
        payload = command.get("payload") or {}
        outcome = {"ok": False, "error": "fetch_failed"}
        try:
            connector = self.connector_by_id[self.connector]
            result = self.adapter_call({
                "op": "fetch", "driver": connector.get("kind"), "profile": profile,
                "account": connector_account(connector),
                "conversationExternalId": payload.get("externalConversationId"),
                "kind": payload.get("kind"), "fileName": payload.get("fileName"),
                "messageExternalId": payload.get("messageExternalId"), "open": payload.get("open") is not False,
                "mediaDirectory": self.media_directory_for(self.connector),
                "maxMediaBytes": MAX_ATTACHMENT_BYTES})
            if result.get("ok") is True:
                attachment = self.validate_staged_attachment(result.get("attachment"), any_type=True)
                self.upload_attachment({"conversationExternalId": payload.get("externalConversationId")}, attachment)
                outcome = {"ok": True, "result": {"attachment": {key: value for key, value in attachment.items()
                                                                 if key != "stagingKey"}}}
                try:
                    os.unlink(os.path.join(self.media_directory_for(self.connector), attachment["stagingKey"]))
                except OSError:
                    pass
            else:
                outcome = {"ok": False, "error": str(result.get("error", "fetch_failed"))[:100]}
        except OperationAborted:
            outcome = ({"deferred": True} if payload.get("open") is False
                       else {"ok": False, "error": "operation_aborted"})
        except Exception as error:
            outcome = {"ok": False, "error": str(error)[:100] or "fetch_failed"}
        self.complete(command, outcome)

    def process_command(self, command, profile):
        if command.get("kind") == "fetch_media":
            return self.fetch_media(command, profile)
        key = command.get("idempotencyKey")
        if not key:
            self.complete(command, {"ok": False, "error": "invalid_idempotency_key"})
            return
        payload = command.get("payload") or {}
        fingerprint = hashlib.sha256(compact({
            "kind": command.get("kind"),
            "externalConversationId": payload.get("externalConversationId"),
            "body": payload.get("body", ""), "attachments": payload.get("attachments", []),
            "files": payload.get("files", []), "mentions": payload.get("mentions") or [], "senderName": payload.get("senderName"),
            **({"mentionAccounts": payload["mentionAccounts"]} if payload.get("mentionAccounts") else {}),
        }).encode("utf-8")).hexdigest()
        row = self.db.execute("SELECT state,result,retryable,fingerprint FROM command_ledger WHERE connector_id=? AND idempotency_key=?",
                              (self.connector, key)).fetchone()
        if row:
            if row[3] != fingerprint:
                self.complete(command, {"uncertain": True, "error": "device_idempotency_key_conflict"})
                return
            if row[0] == "done":
                outcome = json.loads(row[1])
                self.complete(command, outcome)
                return
            if row[0] == "started":
                outcome = {"uncertain": True, "error": "device_send_outcome_uncertain"}
                self.complete(command, outcome)
                return
        kind = {"pat": "pat", "recall_message": "recall"}.get(command.get("kind"), "send")
        with self.operation(kind, command["id"], leased=True) as active:
            try:
                self.http_call("POST", "/api/connectors/commands/" +
                               urllib.parse.quote(command["id"], safe="") + "/lease",
                               {"connectorId": self.connector, "leaseToken": command["leaseToken"],
                                "operationId": active.id})
            except Exception:
                return False
            if row:
                self.db.execute("UPDATE command_ledger SET state='started',result=NULL WHERE connector_id=? AND idempotency_key=?",
                                (self.connector, key))
            else:
                self.db.execute("INSERT INTO command_ledger(connector_id,idempotency_key,fingerprint,state) "
                                "VALUES(?,?,?,'started')", (self.connector, key, fingerprint))
            self.db.commit()
            self.dispatch_command(command, profile, payload, key)
            active.completed = True

    def dispatch_command(self, command, profile, payload, key):
        downloaded = []
        try:
            connector = self.connector_by_id[self.connector]
            driver = connector.get("kind")
            if driver not in {"qq", "wechat", "sms"}:
                raise RuntimeError("unsupported_connector_driver")
            if driver == "sms" and (connector.get("receiveOnly", True) is not False
                    or command.get("kind") != "send_text" or payload.get("attachments") or payload.get("mentions")):
                raise RuntimeError("unsupported_connector_command")
            try:
                attachments = payload.get("attachments") or []
                if len(attachments) == 1:
                    downloaded.append(self.download_attachment(attachments[0]))
                elif attachments:
                    with concurrent.futures.ThreadPoolExecutor(min(len(attachments), PARALLEL_FETCHES)) as pool:
                        transfers = [pool.submit(self.download_attachment, item) for item in attachments]
                    # Collect successes in selection order for dispatch or cleanup after a partial failure.
                    downloaded.extend(job.result() for job in transfers if job.exception() is None)
                    if len(downloaded) != len(attachments):
                        raise RuntimeError("attachment_download_failed")
            except Exception:
                result = {"ok": False, "retryable": True, "dispatched": False, "error": "attachment_download_failed"}
            else:
                request = {"driver": driver,
                           "profile": profile, "account": connector_account(connector),
                           "commandId": command["id"],
                           "idempotencyKey": key,
                           "conversationExternalId": payload.get("externalConversationId")}
                if command.get("kind") == "pat":
                    request.update({"op": "pat", "senderName": payload.get("senderName"),
                                    "messageText": payload.get("messageText") or ""})
                elif command.get("kind") == "recall_message":
                    request.update({"op": "recall", "body": payload.get("body", ""),
                                    "files": payload.get("files") or []})
                else:
                    request.update({"op": "send", "body": payload.get("body", ""),
                                    "mentions": payload.get("mentions") or [],
                                    "mentionAccounts": payload.get("mentionAccounts") or {},
                                    "confirmed": True, "targetConfirmed": True,
                                    "attachments": downloaded})
                if driver == "sms":
                    request["messagesAddress"] = connector["messagesAddress"]
                    request["messagesAddressAliases"] = connector.get("messagesAddressAliases", [])
                result = self.adapter_call(request)
            if result.get("ok") is True and isinstance(result.get("receipt"), str) and result.get("receipt"):
                outcome = {"ok": True, "result": {"receipt": result["receipt"]}}
                retryable = 0
            elif result.get("retryable") is True:
                if result.get("dispatched") is not False:
                    raise RuntimeError("send_result_ambiguous")
                outcome = {"retry": True, "error": str(result.get("error", "send_failed"))[:100]}
                retryable = 1
                self.db.execute("UPDATE command_ledger SET state='retry',result=?,retryable=1 "
                                "WHERE connector_id=? AND idempotency_key=?",
                                (compact(outcome), self.connector, key))
            elif result.get("ok") is False and result.get("dispatched") is False:
                outcome = {"ok": False, "error": str(result.get("error", "send_failed"))[:100]}
                retryable = 0
            else:
                outcome = {"uncertain": True, "error": "device_send_outcome_uncertain"}
                retryable = 0
        except OperationAborted:
            outcome, retryable = {"uncertain": True, "error": "operation_aborted"}, 0
        except Exception:
            outcome, retryable = {"uncertain": True, "error": "device_send_outcome_uncertain"}, 0
        finally:
            for attachment in downloaded:
                try:
                    os.unlink(attachment["localPath"])
                except OSError:
                    pass
        if not retryable:
            self.db.execute("UPDATE command_ledger SET state='done',result=?,retryable=? WHERE connector_id=? AND idempotency_key=?",
                            (compact(outcome), retryable, self.connector, key))
        self.db.commit()
        self.complete(command, outcome)

    def download_attachment(self, attachment):
        """Fetches one outbound file of the leased command into the outgoing media folder and checks its size and
        SHA-256; returns the adapter's attachment entry with `localPath`."""
        if not isinstance(attachment, dict):
            raise RuntimeError("invalid_attachment")
        file_id = str(attachment.get("id") or "")
        size = attachment.get("sizeBytes")
        sha256 = str(attachment.get("sha256") or "")
        if (not re.fullmatch(r"[a-zA-Z0-9._:-]{1,200}", file_id)
                or attachment.get("downloadPath") != "/api/files/" + file_id
                or isinstance(size, bool) or not isinstance(size, int) or not 0 < size <= MAX_ATTACHMENT_BYTES
                or not re.fullmatch(r"[0-9a-f]{64}", sha256)):
            raise RuntimeError("invalid_attachment")
        folder = os.path.join(self.media_directory, "outgoing")
        os.makedirs(folder, mode=0o700, exist_ok=True)
        path = os.path.join(folder, uuid.uuid4().hex)
        headers = dict(self.headers(), Accept="*/*")
        request = urllib.request.Request(self.base + attachment["downloadPath"], headers=headers, method="GET")
        digest = hashlib.sha256()
        written = 0
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=60) as response, \
                    open(path, "wb") as handle:
                if response.geturl() != request.full_url:
                    raise RuntimeError("redirect_refused")
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > size:
                        raise RuntimeError("attachment_size_mismatch")
                    digest.update(chunk)
                    handle.write(chunk)
            if written != size or digest.hexdigest() != sha256:
                raise RuntimeError("attachment_digest_mismatch")
        except BaseException:
            try:
                os.unlink(path)
            except OSError:
                pass
            raise
        return {"fileName": str(attachment.get("fileName") or ""), "mimeType": str(attachment.get("mimeType") or ""),
                "sizeBytes": size, "sha256": sha256, "localPath": path}

    def set_quiet_account(self, connector_id, result):
        if isinstance(result, dict) and result.get("alwaysQuiet") is True:
            self.quiet_accounts.add(connector_id)
        else:
            self.quiet_accounts.discard(connector_id)

    def register_connectors(self):
        for connector in self.connectors:
            if connector["id"] in self.registered or not self.eligible(connector["id"]):
                continue
            self.select_connector(connector)
            try:
                capabilities = ["receive_text"]
                if connector.get("kind") not in MESSAGES_SERVICES:
                    capabilities.append("receive_images")
                if connector.get("kind") == "sms" and connector.get("receiveOnly", True) is False:
                    capabilities.append("send_text")
                if connector.get("kind") not in MESSAGES_SERVICES and connector.get("receiveOnly") is not True:
                    # Files arrive only through owner-requested fetches, which are commands.
                    capabilities.extend(["send_text", "send_files", "send_images", "receive_files", "recall"])
                payload = {
                    "id": connector["id"], "kind": connector["kind"],
                    "accountLabel": connector["accountLabel"], "displayName": connector["displayName"],
                    "mode": "device_relay", "capabilities": capabilities,
                }
                if connector.get("nativeDesktop"):
                    payload["nativeDesktop"] = connector["nativeDesktop"]
                result = self.http_call("POST", "/api/connectors/register", payload)
                self.set_quiet_account(connector["id"], result)
                self.registered.add(connector["id"])
                self.succeeded(connector["id"])
            except Exception:
                self.failed(connector["id"])

    def release_space(self):
        if self.space_session:
            scope, session, _ = self.space_session
            self.space_session = None
            profile = self.connector_by_id[scope[0]]["profile"]
            with contextlib.suppress(Exception):
                self.adapter_call({"op": "group_space", "driver": "qq", "profile": profile,
                                   "releaseWindow": session["window"]})

    def read_space(self, connector_id, frame, queued):
        if time.monotonic() - queued > 10:
            return {"ok": False, "error": "group_space_busy"}
        connector = self.connector_by_id[connector_id]
        self.select_connector(connector)
        directory = self.media_directory_for(connector_id)
        request = {
            "op": "group_space", "driver": "qq", "profile": connector["profile"],
            "account": connector_account(connector), "conversationExternalId": frame.get("conversationExternalId"),
            "folder": frame.get("folder") or "", "q": frame.get("q") or "", "cursor": frame.get("cursor") or "",
            "download": frame.get("download"), "mediaDirectory": directory, "maxMediaBytes": MAX_ATTACHMENT_BYTES,
        }
        scope = (connector_id, request["conversationExternalId"], request["folder"], request["q"])
        request["keepWindow"] = not request["download"]
        if self.space_session:
            previous, session, expires = self.space_session
            cursor = session["page"] if request["download"] else session["next"]
            if previous == scope and time.monotonic() < expires and request["cursor"] == cursor:
                request["session"] = session
                self.space_session = None
            else:
                self.release_space()
        with self.operation("fetch"):
            result = self.adapter_call(request)
        session = result.pop("session", None)
        if session:
            session.update(page=request["cursor"], next=result.get("next") or None)
            self.space_session = (scope, session, time.monotonic() + 180)
        if result.get("ok") is not True or not frame.get("download"):
            return result
        attachment = self.validate_staged_attachment(result.get("attachment"), any_type=True)
        try:
            self.upload_attachment(request, attachment, deadline=queued + 65)
            return {"ok": True, "externalId": attachment["externalId"]}
        finally:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(directory, attachment["stagingKey"]))

    def drain_signal(self):
        if self.signal_wake.is_set():
            with self.signal_lock:
                self.signal_wake.clear()
                self.read_cancel.clear()
            self.poll_commands(signalled_only=True)
            with self.signal_lock:
                space = self.space_request
            if space:
                connector_id, frame, queued = space
                try:
                    result = self.read_space(connector_id, frame, queued)
                except Exception:
                    result = {"ok": False, "error": "group_space_unavailable"}
                finally:
                    with self.signal_lock:
                        self.space_request = None
                with contextlib.suppress(SignalClosed):
                    self.signals[connector_id].reply_space(frame["id"], result)
                self.on_signal(connector_id)

    def continuing_burst(self):
        if not self.burst_until:
            return False
        if time.monotonic() < self.burst_until:
            return True
        self.burst_until = 0
        for connector in self.connectors:
            self.on_signal(connector["id"])
        return False

    def pass_once(self):
        if self.space_session and time.monotonic() >= self.space_session[2]:
            self.release_space()
        for _ in range(MAX_DELIVERIES_PER_PASS):
            self.drain_signal()
            if self.continuing_burst():
                return
            try:
                connector_id = self.flush_one()
                if not connector_id:
                    break
                self.send_heartbeat(connector_id, self.connector_heartbeat_state(connector_id))
            except Exception:
                break
        for connector in self.connectors:
            self.drain_signal()
            if self.continuing_burst():
                return
            self.select_connector(connector)
            profile = connector["profile"]
            connector_id = connector["id"]
            if (self.eligible(connector_id)
                    and time.monotonic() - self.last_scan[connector_id] >= self.scan_interval[connector_id]):
                try:
                    scan_health = self.scan_profile(profile)
                    if scan_health is not None:
                        self.health[connector_id] = scan_health
                        self.messages_scan_error.pop(connector_id, None)
                        self.last_scan[connector_id] = time.monotonic()
                        self.succeeded(connector_id)
                except Exception as error:
                    self.health[connector_id] = False
                    if connector.get("kind") in MESSAGES_SERVICES:
                        code = str(error)
                        self.messages_scan_error[connector_id] = (
                            code if isinstance(error, SourceReadError) and re.fullmatch(r"messages_[a-z_]{1,31}", code)
                            else "messages_scan_failed")
                    self.last_scan[connector_id] = time.monotonic() - self.scan_interval[connector_id]
                    self.failed(connector_id)
                    self.log_scan_failure(connector_id, error)
                finally:
                    self.cleanup_unreferenced_media()
            self.send_heartbeat(connector_id, self.connector_heartbeat_state(connector_id))
        self.poll_commands()
        if not self.burst_until:
            self.pull_history()

    def poll_commands(self, signalled_only=False):
        for connector in self.connectors:
            self.select_connector(connector)
            connector_id = self.connector
            if (connector.get("kind") == "imessage" or connector.get("receiveOnly") is True
                    or (connector.get("kind") == "sms" and connector.get("receiveOnly", True) is True)
                    or not self.eligible(connector_id)
                    or not self.health.get(connector_id)
                    or time.monotonic() - self.last_scan[connector_id] > self.scan_interval[connector_id] + 30
                    or not self.command_poll_due(connector_id, signalled_only)):
                continue
            self.last_command_poll[connector_id] = time.monotonic()
            path = "/api/connectors/commands?connectorId=" + urllib.parse.quote(self.connector, safe="") + "&limit=1"
            try:
                for _ in range(FETCH_ROUNDS_PER_POLL):
                    interactive = self.space_request or time.monotonic() < self.burst_until
                    query = path + "&outbound=1" if interactive else path
                    commands = self.http_call("GET", query, None).get("commands", [])
                    if not commands:
                        break
                    if commands[0].get("kind") != "fetch_media":
                        if self.process_command(commands[0], connector["profile"]) is False:
                            raise RuntimeError("command_failed")
                        if commands[0].get("kind") in ("send_text", "send_message_with_files"):
                            self.burst_until = min(time.monotonic() + BURST_IDLE_SECONDS,
                                                   self.last_scan[connector_id] + self.scan_interval[connector_id] + 20)
                        continue
                    if (commands[0].get("payload") or {}).get("open") is not False:
                        with self.operation("fetch", commands[0]["id"]):
                            self.fetch_media(commands[0], connector["profile"])
                        continue
                    # Only reads that cannot drive the desktop may share the profile concurrently.
                    background = path.replace("limit=1", "kind=fetch_media&background=1&limit={}".format(
                        PARALLEL_FETCHES - 1))
                    commands += self.http_call("GET", background, None).get("commands", [])
                    with concurrent.futures.ThreadPoolExecutor(len(commands)) as pool:
                        list(pool.map(lambda item: self.fetch_media(item, connector["profile"]), commands))
                    if self.read_cancel.is_set():
                        break
                else:
                    self.on_signal(connector_id)
                self.succeeded(connector_id)
            except Exception:
                self.failed(connector_id)

    def log_scan_failure(self, connector_id, error):
        cause = error.__cause__ or error
        observed_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        try:
            sys.stderr.write(compact({"observedAt": observed_at, "connectorId": connector_id,
                                      "error": str(cause)[:100] or type(cause).__name__}) + "\n")
            sys.stderr.flush()
        except Exception:
            pass


def main(argv):
    if len(argv) != 2:
        raise SystemExit("usage: device_runtime.py CONFIG.json")
    network.install()
    config_path = os.path.abspath(argv[1])
    if os.name == "posix" and os.stat(config_path).st_mode & 0o077:
        raise SystemExit("config_permissions_must_be_private")
    os.umask(0o077)
    with open(config_path, "r", encoding="utf-8") as source:
        config = json.load(source)
    config = resolve_local_paths(config, config_path)
    lock = None
    if os.name == "posix":
        database_parent = os.path.dirname(os.path.abspath(config["database"]))
        if not os.path.isdir(database_parent):
            os.makedirs(database_parent, mode=0o700)
        lock = open(config["database"] + ".lock", "a+")
        os.chmod(config["database"] + ".lock", 0o600)
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("device_runtime_already_running")
    # Validate the whole identity set before opening any sockets.
    relay = Relay(config)
    groups = {}
    for connector in relay.connectors:
        groups.setdefault(connector["profile"], []).append(connector)
    budget = relay.outbox_ceiling()
    relay.close()
    stop = threading.Event()
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(groups)) as pool:
        jobs = [pool.submit(run_profile, dict(config, connectors=group, outboxMaxBytes=budget * len(group)), stop)
                for group in groups.values()]
        try:
            done, _ = concurrent.futures.wait(jobs, return_when=concurrent.futures.FIRST_COMPLETED)
            for job in done:
                job.result()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()


def run_profile(config, stop):
    # The desktop and its state file are shared within one profile; each thread owns its SQLite connection.
    relay = Relay(config)
    try:
        relay.start_signals()
        backoff = 1
        while not stop.is_set():
            try:
                relay.drain_signal()
                relay.register_connectors()
                relay.pass_once()
                backoff = 1
                relay.signal_wake.wait(max(0, relay.burst_until - time.monotonic()) if relay.burst_until else 5)
            except Exception:
                stop.wait(backoff)
                backoff = min(backoff * 2, 300)
    finally:
        relay.close()


if __name__ == "__main__":
    main(sys.argv)
