#!/usr/bin/env python3
"""Device adapter for WeChat and QQ desktop clients running in a wechat-selkies container.

The runtime runs this executable once per request with one JSON object on stdin. Each profile names a container in
``selkies_adapter.json`` beside this file and a file holding the container's Selkies master token. A scan reads the
client's chat list as it is on screen through the container's Pelorus accessibility API, without clicking, scrolling
or switching anything, and reports every chat whose last message changed. Input goes in with xdotool through ``docker exec``, since Pelorus pauses
about a second after every action it performs. Reading the list never opens a chat; a scanned picture or sticker comes
from QQ's own message database and picture cache (``qq_store.py``, run inside the container), and a chat is opened only
for a picture the client has not downloaded yet, or on WeChat. A send opens the chat, sends each file through the client's file picker and then the text, and checks the message list after each one
before it reports a receipt.
"""

import base64
import datetime
import hashlib
import http.client
import io
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
import zlib

import network
from qq_store import clean_name
from desktop_tree import AdapterError, control_in, find, text_of, walk

REQUEST_TIMEOUT = 15
MAX_REMEMBERED = 300
AVATAR_REFRESH_MS = 7 * 24 * 60 * 60 * 1000
MAX_PROFILES = 20
# A picture missing from the client's cache costs opening its chat, so a scan opens a few and leaves the rest to the
# next one or to 取回.
AVATARS_PER_SCAN = 8
AVATAR_WINDOW_S = 20
QQ_LOAD_WAIT_S = 6
# Pictures start only this many seconds into a scan, inside the runtime's 60-second scan limit.
PICTURE_CACHE_BYTES = 2 * 1024 ** 3
PREFETCH_WINDOW_S = 12
PREFETCH_RECENT_MS = 10 * 60 * 1000
MAX_PREFETCH_BYTES = 30 * 1024 * 1024
STICKER_WINDOW_S = 30
MAX_STICKER_BYTES = 8 * 1024 * 1024
MAX_BODY = 20000
MAX_STATE_CONVERSATIONS = 1000
FULL_SCAN_MS = 5 * 60 * 1000
RECENT_SEND_MS = 15 * 60 * 1000
SCROLL_PAGES = 8
MASK_REFRESH_MS = 10 * 60 * 1000
MAX_ATTACHMENTS = 20
OUTGOING_KEEP_S = 24 * 3600
FILE_SEND_WAIT_S = 90
CONFIG_PATH = os.path.splitext(os.path.abspath(__file__))[0] + ".json"
QQ_STORE = os.path.join(os.path.dirname(os.path.realpath(__file__)), "qq_store.py")
QQ_CHAT = os.path.join(os.path.dirname(os.path.realpath(__file__)), "qq_chat.py")
WECHAT_STORE = os.path.join(os.path.dirname(os.path.realpath(__file__)), "wechat_store.py")
STATE_BASE = os.path.splitext(os.path.abspath(__file__))[0]

APPS = {
    "wechat": {"app_id": "wechat", "sign_in": ("扫码登录", "当前登录用户", "需在手机上完成登录"), "folder": "折叠的聊天", "prefix": "wx"},
    "qq": {"app_id": "QQ", "sign_in": ("手机QQ扫码登录", "输入QQ密码"), "folder": "群助手", "prefix": "qq"},
}
# A login page that signs in with one press of a saved account, as a client shows after a start that failed to sign in.
LOGIN_BUTTONS = {"qq": {"登录", "进入QQ"}, "wechat": {"进入微信", "進入微信", "登录", "Enter Weixin", "Enter WeChat"}}
# A client started before the network was up stays on this page; a restart signs it in with the saved session.
OFFLINE_TEXTS = ("网络连接已断开", "请检查网络设置", "网络不可用", "当前网络不可用")
CLIENT_RESTART_GAP_S = 600
# The client's processes are stopped with SIGTERM, then restarted as the desktop's own start script starts them, with
# the environment (display, session and accessibility buses) of the client being replaced.
CLIENT_RESTART = r"""
import os, signal, subprocess, sys, time
program, command = sys.argv[1], sys.argv[2:]
marker = "/tmp/mc-client-restart-" + os.path.basename(program)
try:
    if time.time() - os.path.getmtime(marker) < {gap}:
        sys.exit(3)
except OSError:
    pass
pids, environment = [], None
for entry in os.listdir("/proc"):
    try:
        with open("/proc/%s/cmdline" % entry, "rb") as handle:
            argv = handle.read().split(b"\0")
    except OSError:
        continue
    if entry.isdigit() and argv[0] == program.encode():
        pids.append(int(entry))
        if environment is None or not any(a.startswith(b"--type=") for a in argv):
            with open("/proc/%s/environ" % entry, "rb") as handle:
                environment = dict(item.split(b"=", 1) for item in handle.read().split(b"\0") if b"=" in item)
if environment is None:
    sys.exit(4)
open(marker, "w").close()
for pid in pids:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
deadline = time.time() + 10
while time.time() < deadline and any(os.path.exists("/proc/%d" % pid) for pid in pids):
    time.sleep(0.5)
for pid in pids:
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
subprocess.Popen(command, env={k.decode(): v.decode() for k, v in environment.items()}, cwd=environment.get(b"HOME", b"/config").decode(),
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
""".replace("{gap}", str(CLIENT_RESTART_GAP_S))
CLIENT_PROGRAMS = {"qq": ("/opt/QQ/qq", ["/usr/bin/qq", "--no-sandbox"]),
                   "wechat": ("/usr/bin/wechat", ["/scripts/wechat/wechat-start.sh"])}
# Rows that gather other chats rather than being one conversation.
AGGREGATES = {
    "wechat": {"公众号", "折叠的聊天", "服务号", "订阅号"},
    "qq": {"群助手", "服务号", "订阅号"},
}
WECHAT_PINNED = "已置顶"
WECHAT_MUTED = "消息免打扰"
WECHAT_UNREAD = re.compile(r"^\[(\d+)条\]\s*")
QQ_UNREAD = re.compile(r"^(\d+)条未读$")
QQ_MUTED = "免打扰"
TIME_LABEL = re.compile(r"^(\d{1,4}[:/]\d{1,2}(/\d{1,2})?|昨天|前天|星期.)")
# Row-level markers the client prints in front of a preview; they describe the row, not the message.
# A muted chat's row counts what it has not shown: [4条] name: text.
ROW_MARKERS = re.compile(r"^(\[(有人@我|有新文件|有人@你|草稿|\d+条)\]\s*)+")
SENDER = re.compile(r"^([^:：\[\]\n]{1,64})(?:: |：)(.*)$", re.S)
# WeChat's grey notices as its chat list previews them, with no sender (a pat reads 我拍了拍 "name" 说).
WECHAT_NOTICE_PREVIEW = re.compile(r"拍了拍|撤回了一条消息|加入了群聊|移出了?群聊|修改群名为|成为新群主|领取了.{0,30}红包|"
                                   r"不是朋友关系|邀请你加入|群公告")
# QQ's grey group notices; the chat list shows them as the last message with no sender.
QQ_NOTICE = re.compile(r"(加入了?群聊|加入了本群|退出了群聊|移出了?群聊|被移出|撤回了一条(成员)?消息|拍了拍|修改了?群名称?|"
                       r"成为了?(新的)?管理员|取消了.{0,20}管理员|全员禁言|被禁言|解除了.{0,20}禁言|转让给|设为群主|"
                       r"群公告|设置了.{0,20}头衔)")
CONTAINER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
INPUT_TIMEOUT = 20
# Each signed-in account leaves a marker here; the newest one is the account signed in now.
ACCOUNT_MARKERS = {
    "qq": ("/config/.config/QQ/global/nt_data/Login", re.compile(r"^\.([1-9][0-9]{4,11})$")),
    "wechat": ("/config/xwechat_files/all_users/login", re.compile(r"^(wxid_[A-Za-z0-9_-]{4,60}|[A-Za-z][A-Za-z0-9_-]{5,19})$")),
}
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
SAFE_FILE_NAME = re.compile(r"^[^/\\\x00-\x1f]{1,200}$")
# QQ's small [表情] faces are under media_nodes' size floor, so only these previews are fetched on their own.
# A picture still loading is a flat placeholder, which compresses to almost nothing.
BLANK_PICTURE_BYTES = 1024


def digest(value):
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode("utf-8")).digest()).decode("ascii")[:16].replace("-", "x").replace("_", "y")


def collapse(value):
    return re.sub(r"\s+", "", value or "")


def iso(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def load_config():
    try:
        info = os.stat(CONFIG_PATH)
    except OSError:
        raise AdapterError("config_missing")
    if os.name == "posix" and stat.S_IMODE(info.st_mode) & 0o077:
        raise AdapterError("config_permissions")
    with open(CONFIG_PATH, encoding="utf-8") as handle:
        config = json.load(handle)
    if not isinstance(config, dict) or not isinstance(config.get("profiles"), dict):
        raise AdapterError("config_invalid")
    return config


def state_path(profile):
    """Each profile (one account) keeps its own chat names and recent sends."""
    if not isinstance(profile, str) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", profile):
        raise AdapterError("profile_invalid")
    return "{}.{}.state.json".format(STATE_BASE, profile)


def load_state(profile):
    try:
        with open(state_path(profile), encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    state.setdefault("conversations", {})
    state.setdefault("recent", {})
    state.setdefault("avatars", {})
    state["profile"] = profile
    return state


def save_state(state):
    conversations = state["conversations"]
    if len(conversations) > MAX_STATE_CONVERSATIONS:
        kept = sorted(conversations.items(), key=lambda item: -item[1].get("at", 0))[:MAX_STATE_CONVERSATIONS]
        state["conversations"] = dict(kept)
    now = int(time.time() * 1000)
    state["recent"] = {key: [entry for entry in entries if now - entry.get("at", 0) < RECENT_SEND_MS]
                       for key, entries in state["recent"].items()}
    state["recent"] = {key: entries for key, entries in state["recent"].items() if entries}
    state["avatars"] = {key: at for key, at in state.get("avatars", {}).items() if key in state["conversations"]}
    state.pop("carry", None)
    state["unread"] = {key: n for key, n in state.get("unread", {}).items() if key in state["conversations"]}
    state["senders"] = dict(sorted(state.get("senders", {}).items(), key=lambda item: -item[1])[:3000])
    path = state_path(state["profile"])
    directory = os.path.dirname(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".selkies-state-", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, separators=(",", ":"))
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def container(config, profile):
    entry = config["profiles"].get(profile)
    if not isinstance(entry, dict) or not isinstance(entry.get("desktopUrl"), str):
        raise AdapterError("profile_unknown")
    url = entry["desktopUrl"].rstrip("/")
    if not re.match(r"^https?://", url):
        raise AdapterError("profile_invalid")
    token_file = os.path.expanduser(str(entry.get("tokenFile", "")))
    try:
        with open(token_file, encoding="utf-8") as handle:
            token = handle.read().strip()
    except OSError:
        raise AdapterError("token_missing")
    if not token:
        raise AdapterError("token_missing")
    name, docker = entry.get("container"), config.get("docker")
    if not isinstance(name, str) or not CONTAINER_NAME.match(name) or not isinstance(docker, str) \
            or not os.path.isabs(docker):
        raise AdapterError("profile_invalid")
    return Desktop(url, "Bearer " + token, docker, name), entry


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        raise urllib.error.HTTPError(request.full_url, code, "redirect_refused", headers, response)


class Desktop:
    """The container's Pelorus API for windows, accessibility trees and pictures, and xdotool for input."""

    def __init__(self, url, authorization, docker, name):
        self.url = url
        self.authorization = authorization
        self.docker = docker
        self.name = name

    def call(self, path, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        if method == "POST" and data is None:
            data = b""
        headers = {"Authorization": self.authorization, "Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.url + "/api/pelorus" + path, method=method, data=data, headers=headers)
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=REQUEST_TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            raise AdapterError("desktop_auth_refused" if error.code in (401, 403) else "desktop_http_{}".format(error.code))
        except (urllib.error.URLError, OSError, ValueError):
            raise AdapterError("desktop_unreachable")

    def tree(self, window_id):
        return self.call("/window/{}/tree".format(window_id)).get("tree") or {}

    def tool(self, name, **arguments):
        result = self.call("/tool", "POST", {"name": name, "arguments": arguments})
        if result.get("failed"):
            raise AdapterError("desktop_action_failed")
        return result.get("text") or ""

    def exec(self, *command):
        try:
            return subprocess.run([self.docker, "exec", self.name, "env", "DISPLAY=:20"] + list(command),
                                  stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=INPUT_TIMEOUT, check=True).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            raise AdapterError("desktop_input_failed")

    def xdotool(self, *arguments):
        return self.exec("xdotool", *arguments)

    def pointer(self, *arguments):
        """The image's mc-input executor: moves the pointer along a human-like path before it clicks or scrolls."""
        return self.exec("mc-input", *[str(int(a)) if isinstance(a, (int, float)) else a for a in arguments])

    def qq_chat(self, window_id):
        """Read a plain QQ composer only in the focused desktop window."""
        env = self.call("/desktop")
        window = next((w for w in env["windows"] if w["id"] == window_id), None)
        if not window or env.get("focus") != window_id or window.get("app_id") != APPS["qq"]["app_id"]:
            raise AdapterError("window_not_focused")
        if not window.get("pid"):
            return {}
        try:
            with open(QQ_CHAT, "rb") as script:
                result = subprocess.run([self.docker, "exec", "-i", "-u", "ubuntu", self.name, "env", "DISPLAY=:20",
                                         "python3", "-", str(window["pid"])], stdin=script, capture_output=True,
                                        timeout=INPUT_TIMEOUT, check=True)
            return json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError):
            raise AdapterError("desktop_unreachable")

    def control(self, window_id, pattern):
        return control_in(self.tree(window_id), pattern)

    def press(self, control):
        self.click(control["bounds"])

    def direct_press(self, window_id, control, repeat=1):
        bounds = control.get("bounds")
        if not bounds or self.call("/desktop").get("focus") != window_id:
            raise AdapterError("window_not_focused")
        x, y = (bounds["x"] + bounds["w"] // 2, bounds["y"] + bounds["h"] // 2)
        self.xdotool("mousemove", str(int(x)), str(int(y)), "click", "--repeat", str(repeat), "--delay", "90", "1")

    def focus_composer(self, window_id, control):
        env = self.call("/desktop")
        window = next((w for w in env["windows"] if w["id"] == window_id), None)
        if not window or env.get("focus") != window_id:
            raise AdapterError("window_not_focused")
        if control.get("states", {}).get("focused") and window.get("pid"):
            pid = self.exec("sh", "-c", "xdotool getwindowfocus getwindowpid 2>/dev/null || true").strip()
            if pid == str(window["pid"]):
                return
        self.direct_press(window_id, control)
        self.focus_pointer_window()

    def press_to_type(self, control):
        """Clicks a text field and makes sure typed keys reach it: the desktop's window manager can show a window as
        active while the X keyboard focus stays on its wallpaper, so the window under the pointer is focused directly."""
        self.press(control)
        self.focus_pointer_window()

    def focus_pointer_window(self):
        self.exec("sh", "-c", 'eval "$(xdotool getmouselocation --shell)"; '
                              '[ "$(xdotool getwindowfocus)" = "$WINDOW" ] || xdotool windowfocus --sync "$WINDOW"')

    def click(self, bounds, button="left"):
        self.pointer("click", bounds["x"], bounds["y"], max(1, bounds["w"]), max(1, bounds["h"]), button)

    def point(self, x, y):
        self.pointer("move", x - 3, y - 3, 6, 6)

    def scroll(self, at, direction, amount):
        self.pointer("scroll", at[0], at[1], direction, amount)

    def key(self, *keys):
        self.xdotool("key", "--clearmodifiers", *keys)

    def write(self, text):
        """Types short ASCII and pastes anything else: `xdotool type` maps other characters to spare keycodes one at a
        time, Chromium-based clients such as QQ drop the characters that land on keycodes they reserve, and long text
        would outlast the input timeout at the typing delay."""
        if text.isascii() and text.isprintable() and len(text) <= 16:
            self.type_keys(text)
            return
        self.exec("sh", "-c", 'printf %s "$1" | xclip -selection clipboard -i >/dev/null 2>&1 && '
                              'xdotool key --clearmodifiers ctrl+v', "sh", text)
        time.sleep(0.1)

    def type_keys(self, text):
        """Key presses for every character, for fields that react to keystrokes such as a mention suggestion list."""
        self.xdotool("type", "--delay", "8", "--", text)

    def activate(self, window_id):
        """Brings the window to the front the way a person would, by clicking its title bar when it is not focused;
        clicks and scrolls land on whatever window is on top."""
        desktop = self.call("/desktop")
        if desktop.get("focus") == window_id:
            return
        window = next((w for w in desktop.get("windows") or [] if w.get("id") == window_id), None)
        if not window or not window.get("frame"):
            raise AdapterError("window_missing")
        self.click(title_spot(window, self.tree(window_id)))
        time.sleep(0.2)

    def windows(self):
        return self.call("/desktop").get("windows") or []

    def account(self, driver):
        """The account signed in to the client, read from the client's own data directory."""
        directory, pattern = ACCOUNT_MARKERS[driver]
        try:
            listing = subprocess.run([self.docker, "exec", self.name, "ls", "-At", directory],
                                     stdin=subprocess.DEVNULL, capture_output=True, timeout=INPUT_TIMEOUT, check=True)
        except (OSError, subprocess.SubprocessError):
            raise AdapterError("account_unknown")
        for line in listing.stdout.decode("utf-8", "replace").splitlines():
            match = pattern.match(line.strip())
            if match:
                return match.group(1)
        raise AdapterError("account_unknown")

    def screenshot(self, window_id):
        """The window's picture as PNG bytes, and the (x, y, scale) that maps a screen point into it."""
        result = self.call("/tool", "POST", {"name": "screenshot", "arguments": {"window": window_id}})
        match = re.search(r"screen point (-?\d+),(-?\d+) and it is (\d+)x(\d+)", result.get("text") or "")
        image = (result.get("image") or "").split(",", 1)[-1]
        if result.get("failed") or not match or not image:
            raise AdapterError("desktop_action_failed")
        png = base64.b64decode(image)
        width = int.from_bytes(png[16:20], "big")
        return png, (int(match.group(1)), int(match.group(2)), width / max(1, int(match.group(3))))

    def store(self, payload, script=QQ_STORE):
        """Runs a store script (qq_store.py or wechat_store.py) inside the container on `payload` and returns its JSON
        result."""
        try:
            with open(script, encoding="utf-8") as handle:
                source = handle.read() + "\nmain(__import__('json').loads({!r}))\n".format(json.dumps(payload))
            result = subprocess.run([self.docker, "exec", "-i", self.name, "python3", "-"], input=source.encode("utf-8"),
                                    capture_output=True, timeout=60, check=True)
            return json.loads(result.stdout.decode("utf-8"))
        except (OSError, subprocess.SubprocessError, ValueError):
            raise AdapterError("store_unreachable")

    def restart_client(self, driver):
        """Restarts the client inside the running container (never the container), at most once per ten minutes."""
        program, command = CLIENT_PROGRAMS[driver]
        try:
            result = subprocess.run([self.docker, "exec", "-i", "-u", "ubuntu", self.name, "python3", "-", program] + command,
                                    input=CLIENT_RESTART.encode("utf-8"), capture_output=True, timeout=40)
        except (OSError, subprocess.SubprocessError):
            raise AdapterError("client_restart_failed")
        return result.returncode == 0

    def read_file(self, path):
        try:
            return subprocess.run([self.docker, "exec", self.name, "cat", path], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=INPUT_TIMEOUT, check=True).stdout
        except (OSError, subprocess.SubprocessError):
            raise AdapterError("media_read_failed")

    def park_pointer(self, window_id):
        """Moves the pointer onto the window's title bar so no list row is drawn hovered."""
        window = next((w for w in self.windows() if int(w.get("id", -1)) == window_id), None)
        if window and window.get("rect"):
            x, y, w, _ = window["rect"]
            self.point(x + w / 2, y + 12)


CONTROL_ROLES = {"button", "push button", "toggle button", "link", "entry", "password text", "page tab", "menu item",
                 "check box", "radio button", "combo box", "list item", "image", "static", "label"}


def title_spot(window, tree):
    """An empty patch of the window's title strip to click on: the window manager's title bar when the window has
    one, otherwise the top of the client's own drag area away from any control."""
    fx, fy, fw, _ = window["frame"]
    rx, ry = window["rect"][0], window["rect"][1]
    if ry - fy >= 12:
        return {"x": fx + fw * 0.3, "y": fy + 2, "w": fw * 0.4, "h": ry - fy - 4}
    controls = [n["bounds"] for n in walk(tree) if n.get("role") in CONTROL_ROLES and n.get("bounds")]
    for step in range(30, 70, 4):
        spot = {"x": rx + fw * step / 100, "y": ry + 2, "w": 24, "h": 10}
        if not any(b["x"] < spot["x"] + spot["w"] and spot["x"] < b["x"] + b["w"]
                   and b["y"] < spot["y"] + spot["h"] and spot["y"] < b["y"] + b["h"] for b in controls):
            return spot
    raise AdapterError("window_title_covered")


def type_into(desktop, text, control=None, replace=False):
    """Types `text` where the keyboard focus is, or into `control` after clicking it, first clearing the field with
    `replace`."""
    if control is not None:
        desktop.press_to_type(control)
    if replace:
        clear_input(desktop)
    desktop.write(text)


def png_left_columns(png, columns):
    """RGB(A) rows of an 8-bit, non-interlaced PNG, each cut to its first `columns` pixels. PNG filters only refer to
    the pixels left of and above a byte, so decoding that prefix of every row is exact and avoids decoding the rest."""
    position, chunks, header = 8, [], None
    while position + 8 <= len(png):
        length = int.from_bytes(png[position:position + 4], "big")
        kind = png[position + 4:position + 8]
        data = png[position + 8:position + 8 + length]
        position += 12 + length
        if kind == b"IHDR":
            header = data
        elif kind == b"IDAT":
            chunks.append(data)
    if header is None or header[8] != 8 or header[9] not in (2, 6) or header[12] != 0:
        raise AdapterError("screenshot_unsupported")
    width, height = int.from_bytes(header[0:4], "big"), int.from_bytes(header[4:8], "big")
    bpp = 4 if header[9] == 6 else 3
    raw = zlib.decompress(b"".join(chunks))
    stride, span = width * bpp + 1, min(columns, width) * bpp
    rows, previous = [], bytearray(span)
    for y in range(height):
        kind = raw[y * stride]
        line = bytearray(raw[y * stride + 1:y * stride + 1 + span])
        for i in range(span):
            left = line[i - bpp] if i >= bpp else 0
            up = previous[i]
            if kind == 1:
                line[i] = (line[i] + left) & 255
            elif kind == 2:
                line[i] = (line[i] + up) & 255
            elif kind == 3:
                line[i] = (line[i] + ((left + up) >> 1)) & 255
            elif kind == 4:
                corner = previous[i - bpp] if i >= bpp else 0
                estimate = left + up - corner
                distances = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
                line[i] = (line[i] + (left if distances[0] <= distances[1] and distances[0] <= distances[2]
                                      else up if distances[1] <= distances[2] else corner)) & 255
        rows.append(bytes(line))
        previous = line
    return rows, bpp


def wechat_list_rows(chats, placement):
    """WeChat names each row ``name\\n[已置顶\\n]preview\\ntime\\n[消息免打扰\\n]``; muted and folded chats add ``[n条]``."""
    rows = []
    for item in chats.get("children") or []:
        if item.get("role") != "list item":
            continue
        lines = (item.get("name") or item.get("text") or "").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        pinned = any(line.strip() == WECHAT_PINNED for line in lines)
        muted = any(line.strip() == WECHAT_MUTED for line in lines)
        lines = [line for line in lines if line.strip() not in (WECHAT_PINNED, WECHAT_MUTED)]
        if not lines or not lines[0].strip():
            continue
        name = lines.pop(0).strip()
        label = lines.pop().strip() if len(lines) >= 2 else ""
        body = [line.strip() for line in lines if line.strip()]
        unread = None
        match = WECHAT_UNREAD.match(body[0]) if body else None
        if match:
            unread = int(match.group(1))
            body[0] = body[0][match.end():]
        rows.append({"name": name, "preview": " ".join(part for part in body if part).strip(), "time": label,
                     "unread": unread, "pinned": pinned, "muted": muted, "placement": placement,
                     "bounds": item.get("bounds"), "selected": bool((item.get("states") or {}).get("selected"))})
    return rows


def wechat_open_chat(tree):
    """The open chat's name: its input box is named after it."""
    node = find(tree, lambda n: n.get("role") == "text" and (n.get("states") or {}).get("editable") and n.get("name") not in (None, "", "搜索"))
    return node.get("name") if node else None


def wechat_rows(tree):
    chats = find(tree, lambda n: n.get("role") == "list" and n.get("name") == "会话")
    if chats is None:
        return None
    rows = wechat_list_rows(chats, "normal")
    # The selected row's name is elided in the narrow list; the open chat carries the full name.
    title = wechat_open_chat(tree)
    for row in rows:
        if row["selected"] and title and row["name"] != title and title.startswith(row["name"]):
            row["name"] = title
    return rows


def qq_list_rows(chats, placement):
    """QQ draws each 会话列表 row as a panel: name pieces, then sections for the time, the preview pieces, the unread
    badge (``n条未读``) and the muted mark (``免打扰``). Names with emoji arrive as several pieces."""
    rows = []
    for panel in chats.get("children") or []:
        content = find(panel, lambda n: any(c.get("role") == "static" and text_of(c) for c in n.get("children") or []))
        if content is None:
            continue
        name = clean_name("".join(text_of(c) for c in content.get("children") or []
                                  if c.get("role") == "static" and text_of(c)))
        label, preview, unread, muted = "", [], 0, False
        for child in content.get("children") or []:
            if child.get("role") == "static":
                continue
            child_name = child.get("name") or ""
            match = QQ_UNREAD.match(child_name)
            if match:
                unread = int(match.group(1))
                continue
            if child_name == QQ_MUTED:
                muted = True
                continue
            texts = [text_of(n) for n in walk(child) if n.get("role") == "static" and text_of(n)]
            if not label and not preview and len(texts) == 1 and TIME_LABEL.match(texts[0]):
                label = texts[0]
                continue
            preview.extend(texts)
        if name:
            rows.append({"name": name, "preview": "".join(preview).strip(), "time": label, "unread": unread,
                         "pinned": False, "muted": muted, "placement": placement, "bounds": panel.get("bounds"), "selected": False})
    return rows


def qq_rows(tree):
    chats = find(tree, lambda n: n.get("name") == "会话列表")
    return None if chats is None else qq_list_rows(chats, "normal")


def qq_owner(tree):
    for node in walk(tree):
        name = node.get("name") or ""
        if node.get("role") == "button" and name.endswith("的头像"):
            return name[:-len("的头像")]
    return None


def qq_open_chat(tree):
    """The open chat's name: the input box carries it while it holds text, the chat header's leftmost button always."""
    node = find(tree, lambda n: n.get("role") == "section" and (n.get("states") or {}).get("editable") and n.get("name"))
    if node:
        return node.get("name")
    header = [n for n in walk(tree) if n.get("role") == "button" and text_of(n) and n.get("bounds")
              and n["bounds"]["x"] > 300 and 40 < n["bounds"]["y"] < 120]
    return min(header, key=lambda n: n["bounds"]["x"]).get("name") if header else None


def qq_mark_pinned(desktop, window_id, rows, open_name):
    """QQ draws pinned rows on their own background and does not say so in the accessibility tree, so each row's
    background is sampled from a screenshot: a row whose colour differs from the most common row colour is pinned.
    The open chat's row is highlighted either way; it, the row under the pointer (drawn hovered) and any row that
    cannot be sampled get `pinned: None`. Nothing is sampled while another window has the focus and may cover the list."""
    for row in rows:
        row["pinned"] = None
    placed = [row for row in rows if row.get("bounds")]
    if len(placed) < 5 or desktop.call("/desktop").get("focus") != window_id:
        return rows
    px, py = pointer_at(desktop)
    placed = [row for row in placed if not (0 <= px - row["bounds"]["x"] < row["bounds"]["w"]
                                            and 0 <= py - row["bounds"]["y"] < row["bounds"]["h"])]
    png, (left, top, scale) = desktop.screenshot(window_id)
    points = [(row, int((row["bounds"]["x"] + 3 - left) * scale),
               int((row["bounds"]["y"] + row["bounds"]["h"] / 2 - top) * scale)) for row in placed]
    points = [(row, x, y) for row, x, y in points if x >= 0 and y >= 0]
    if not points:
        return rows
    pixels, bpp = png_left_columns(png, max(x for _, x, _ in points) + 1)
    colours = [(row, pixels[y][x * bpp:x * bpp + 3]) for row, x, y in points if y < len(pixels)]
    tally = {}
    for _, colour in colours:
        tally[colour] = tally.get(colour, 0) + 1
    if not tally:
        return rows
    common = max(tally, key=tally.get)
    for row, colour in colours:
        if row["name"] != open_name:
            row["pinned"] = colour != common
    # The list puts pinned chats first and the rest newest first: an open chat below an unpinned chat is not pinned,
    # and one older than an unpinned chat below it is.
    for index, row in enumerate(rows):
        if row["pinned"] is not None or row["name"] != open_name:
            continue
        if any(other["pinned"] is False for other in rows[:index]):
            row["pinned"] = False
        elif time_rank(row["time"]) is not None and any(
                other["pinned"] is False and (time_rank(other["time"]) or (-1,)) > time_rank(row["time"])
                for other in rows[index + 1:]):
            row["pinned"] = True
    return rows


def time_rank(label):
    """A sortable key for a chat-list time label (16:30, 昨天, 前天, 11/17, 2025/11/17); None for others."""
    match = re.match(r"^(\d{1,2}):(\d{2})$", label or "")
    if match:
        return (5, int(match.group(1)) * 60 + int(match.group(2)))
    if label in ("昨天", "前天"):
        return (4 if label == "昨天" else 3, 0)
    match = re.match(r"^(\d{1,2})/(\d{1,2})$", label or "")
    if match:
        return (1, int(match.group(1)) * 100 + int(match.group(2)))
    match = re.match(r"^(\d{4})/(\d{1,2})/(\d{1,2})$", label or "")
    if match:
        return (0, int(match.group(1)) * 10000 + int(match.group(2)) * 100 + int(match.group(3)))
    return None


def in_folder(driver, tree):
    if driver == "wechat":
        return find(tree, lambda n: n.get("role") == "list" and n.get("name") == APPS[driver]["folder"]) is not None
    return find(tree, lambda n: n.get("role") == "static" and n.get("name") == "返回") is not None


def leave_folder(desktop, driver, window_id, tree):
    if driver == "wechat":
        back = desktop.control(window_id, r'button "返回"')
        if back:
            desktop.press(back)
    else:
        back = find(tree, lambda n: n.get("role") == "static" and n.get("name") == "返回")
        if back and back.get("bounds"):
            desktop.click(back["bounds"])
    time.sleep(1)


def main_rows(driver, tree):
    return wechat_rows(tree) if driver == "wechat" else qq_rows(tree)


def check_account(desktop, driver, request):
    """Refuses to act for a connector whose id names another account than the one signed in."""
    if desktop.account(driver) != request.get("account"):
        raise AdapterError("account_mismatch")


def open_client(desktop, driver, target=None, compact=False):
    """Keep a verified foreground conversation in place. Otherwise locate the main chat list."""
    app = APPS[driver]

    def client_windows():
        return [w for w in desktop.call("/desktop").get("windows") or []
                if w.get("app_id") == app["app_id"] and w.get("type") == "normal" and w.get("mapped")]

    def main_window(windows):
        windows.sort(key=lambda w: (not (target and w.get("focused")), -(w["rect"][2] * w["rect"][3])))
        for window in windows:
            window_id = int(window["id"])
            if compact and window.get("focused") and not window.get("minimized"):
                chat = desktop.qq_chat(window_id)
                field, draft = chat_input(driver, chat, target)
                if field and not draft:
                    return window_id, chat
            tree = desktop.tree(window_id)
            check_sign_in(desktop, driver, window_id, tree)
            if target and window.get("focused") and not window.get("minimized") and chat_input(driver, tree, target)[0]:
                return window_id, tree
            if main_rows(driver, tree) is None and not in_folder(driver, tree):
                tab = control_in(tree, r'toggle button "消息' if driver == "qq" else r'button "(WeChat|微信)"')
                if not tab:
                    continue
                desktop.press(tab)
                time.sleep(1)
                tree = desktop.tree(window_id)
                if main_rows(driver, tree) is None:
                    continue
            # Only rows on screen are in the tree, so a maximized window exposes the most chats.
            if window.get("minimized"):
                desktop.call("/window/{}/restore".format(window_id), "POST")
            if window.get("minimized") or not window.get("maximized"):
                desktop.call("/window/{}/maximize".format(window_id), "POST")
                tree = desktop.tree(window_id)
            if in_folder(driver, tree):
                leave_folder(desktop, driver, window_id, tree)
                tree = desktop.tree(window_id)
            if main_rows(driver, tree) is not None:
                return window_id, tree
        return None

    windows = client_windows()
    if not windows:
        if not restore_from_tray(desktop, driver):
            raise AdapterError("client_not_running")
        windows = client_windows()
    found = main_window(windows)
    # A chat opened in a window of its own can leave the main window hidden in the tray.
    if found is None and restore_from_tray(desktop, driver):
        found = main_window(client_windows())
    if found is None:
        recover_sign_in(desktop, driver, client_windows())
        raise AdapterError("chat_list_hidden")
    if driver == "qq" and not (target and chat_input(driver, found[1], target)[0]):
        close_chat_windows(desktop, client_windows(), found[0])
    return found


def scan_view(desktop, driver):
    """The client's main window and tree as the person left them: a scan reads without switching tabs, leaving a
    folder, restoring, scrolling or closing anything. (None, None) while the main window is hidden to the tray."""
    app = APPS[driver]
    windows = [w for w in desktop.call("/desktop").get("windows") or []
               if w.get("app_id") == app["app_id"] and w.get("type") == "normal" and w.get("mapped")]
    windows.sort(key=lambda w: -(w["rect"][2] * w["rect"][3]))
    # QQ's tab name carries the unread count (消息 12条未读).
    tab = r'toggle button "消息' if driver == "qq" else r'button "(WeChat|微信)"'
    for window in windows:
        window_id = int(window["id"])
        tree = desktop.tree(window_id)
        check_sign_in(desktop, driver, window_id, tree)
        if main_rows(driver, tree) is not None or in_folder(driver, tree) or control_in(tree, tab):
            return window_id, tree
    recover_sign_in(desktop, driver, windows)
    return None, None


def login_button(driver, tree):
    """The saved account's one-press login button on a client's login page, when it is there and enabled."""
    return next((n for n in walk(tree) if n.get("role") in ("button", "push button")
                 and (n.get("name") or "").strip() in LOGIN_BUTTONS[driver]
                 and (n.get("states") or {}).get("enabled", True)), None)


# A shell test inside the container that allows one login confirmation per client every ten minutes, so a page that
# keeps the button (a phone confirmation that was declined) is not pressed in a loop.
LOGIN_PRESS_GATE = ('f=/tmp/mc-login-press-$0; [ -f "$f" ] && [ $(( $(date +%s) - $(stat -c %Y "$f") )) -lt {} ] '
                    '&& exit 1; touch "$f"').format(CLIENT_RESTART_GAP_S)


def confirm_login(desktop, driver, window_id, button):
    """Confirms the saved account's login the way a person would: focuses the login window and presses Enter, which
    activates its default button; presses the button itself when the page is still there."""
    try:
        desktop.exec("sh", "-c", LOGIN_PRESS_GATE, driver)
    except AdapterError:
        raise AdapterError("client_signed_out")
    desktop.activate(window_id)
    desktop.key("Return")
    time.sleep(2)
    still = login_button(driver, desktop.tree(window_id))
    if still is not None:
        desktop.press(still)
    raise AdapterError("client_signing_in")


def check_sign_in(desktop, driver, window_id, tree):
    """Raises when the window is a login page: confirms a saved account's login, else reports the sign-out."""
    # Enter in a chat window would send its draft, so only a window without the chat list counts as a login page.
    if main_rows(driver, tree) is not None or in_folder(driver, tree):
        return
    button = login_button(driver, tree)
    if button is not None:
        confirm_login(desktop, driver, window_id, button)
    if any(text_of(node).startswith(APPS[driver]["sign_in"]) for node in walk(tree)):
        raise AdapterError("client_signed_out")


def recover_sign_in(desktop, driver, windows):
    """Signs a client back in from the page a failed start leaves on screen: confirms the saved account's login, or
    restarts the client when it reports no network. Raises with what it did; returns when it sees neither page."""
    for window in windows:
        window_id = int(window["id"])
        tree = desktop.tree(window_id)
        if login_button(driver, tree) is not None:
            check_sign_in(desktop, driver, window_id, tree)
        if any(text_of(n).strip() in OFFLINE_TEXTS for n in walk(tree)):
            raise AdapterError("client_restarting" if desktop.restart_client(driver) else "client_offline")


def close_chat_windows(desktop, windows, main_id):
    """Closes QQ chats opened in windows of their own, which float over the main window and take its clicks."""
    for window in windows:
        if int(window["id"]) == main_id:
            continue
        tree = desktop.tree(int(window["id"]))
        close = control_in(tree, r'button "关闭"')
        if close and find(tree, lambda n: n.get("name") == "消息列表"):
            # Pelorus `look` raises the window, which may sit under the maximized main window.
            desktop.tool("look", window=int(window["id"]))
            desktop.press(close)
            time.sleep(0.3)


def wechat_list_center(tree, list_name):
    chats = find(tree, lambda n: n.get("role") == "list" and n.get("name") == list_name)
    bounds = chats.get("bounds") if chats else None
    return [int(bounds["x"] + bounds["w"] / 2), int(bounds["y"] + bounds["h"] / 2)] if bounds else None


def wechat_find_row(desktop, window_id, list_name, name):
    """Scrolls a WeChat chat list from the top until the row named `name` is on screen."""
    tree = desktop.tree(window_id)
    center = wechat_list_center(tree, list_name)
    if not center:
        return None
    def visible_rows():
        chats = find(desktop.tree(window_id), lambda n: n.get("role") == "list" and n.get("name") == list_name)
        return wechat_list_rows(chats, "normal") if chats else []
    # The client drops wheel notches that arrive close together, so scroll up until the rows stop changing.
    previous = None
    for _ in range(SCROLL_PAGES):
        desktop.scroll(center, "up", 15)
        time.sleep(0.4)
        names = [row["name"] for row in visible_rows()]
        if names == previous:
            break
        previous = names
    previous = None
    for _ in range(SCROLL_PAGES):
        rows = visible_rows()
        for row in rows:
            if row["bounds"] and (row["name"] == name or (row["selected"] and name.startswith(row["name"]))):
                return row
        names = [row["name"] for row in rows]
        if names == previous:
            return None
        previous = names
        desktop.scroll(center, "down", 5)
        time.sleep(0.5)
    return None


def stable_click(desktop, window_id, locate):
    """Clicks the row `locate(tree)` returns once two reads 400 ms apart agree on it and on every row above it.

    Chat lists reorder whenever a message arrives, so a row read a moment ago may have moved; clicking a moved row
    would open another chat and mark it read."""
    for _ in range(4):
        first = locate(desktop.tree(window_id))
        time.sleep(0.4)
        second = locate(desktop.tree(window_id))
        if first and second and first[0]["bounds"] == second[0]["bounds"] and first[1] == second[1]:
            desktop.click(second[0]["bounds"])
            return True
    return False


def row_locator(driver, list_name, name, placement="normal"):
    """A locate function for stable_click: the row named `name` and the names of the rows above it."""
    def locate(tree):
        if driver == "wechat":
            chats = find(tree, lambda n: n.get("role") == "list" and n.get("name") == list_name)
            rows = wechat_list_rows(chats, placement) if chats else []
        else:
            chats = find(tree, lambda n: n.get("name") == "会话列表")
            rows = qq_list_rows(chats, placement) if chats else []
        for index, row in enumerate(rows):
            if row["bounds"] and (row["name"] == name or (row["selected"] and name.startswith(row["name"]))):
                return row, [r["name"] for r in rows[:index]]
        return None
    return locate


def by_conversation(prefix, chats):
    """A store's per-chat-id mapping keyed by conversation id."""
    return {"{}-{}".format(prefix, key): value for key, value in (chats or {}).items()}


def remember_settings(state, feed, prefix):
    """Keeps the latest full picture of the client's per-group settings in the state until every change has gone out."""
    if isinstance((feed or {}).get("muted"), dict):
        state["quiet"] = by_conversation(prefix, feed["muted"])
    if isinstance((feed or {}).get("folded"), dict):
        state["folders"] = by_conversation(prefix, feed["folded"])


def placement_of(state, row, conversation):
    folded = (state.get("folders") or {}).get(conversation)
    if folded is None or row["placement"] == "message_box":
        return row["placement"]
    return "folded" if folded else "normal"


def settings_profiles(state, profiles):
    """Profiles for chats whose mute state or folder placement differs from the one last reported, within the per-scan
    profile limit; a chat `profiles` already covers gets them on that profile instead, so busy chats are not starved."""
    muted, folders = state.get("quiet") or {}, state.get("folders") or {}
    reported, placed = state.setdefault("muted", {}), state.setdefault("placed", {})
    covered = {profile["conversationExternalId"]: profile for profile in profiles}
    changed = []
    for conversation in sorted(set(muted) | set(folders)):
        update = {}
        if conversation in muted and reported.get(conversation) != muted[conversation]:
            update["muted"] = muted[conversation]
        placement = None if conversation not in folders else "folded" if folders[conversation] else "normal"
        if placement and placed.get(conversation) != placement:
            update["placement"] = placement
        name = (state["conversations"].get(conversation) or {}).get("name")
        if not update:
            continue
        if conversation in covered:
            covered[conversation].update(update)
        elif name and len(profiles) + len(changed) < MAX_PROFILES:
            changed.append(dict(update, conversationExternalId=conversation, displayName=name[:200]))
        else:
            continue
        if "muted" in update:
            reported[conversation] = update["muted"]
        if placement:
            placed[conversation] = placement
    return changed


def missing_avatars(driver, desktop, state, feed, profiles, now, started):
    """Avatar profiles for known chats whose picture is missing or stale, a few per scan: QQ's from its avatar service,
    WeChat's from its own databases."""
    everyone = by_conversation(APPS[driver]["prefix"], (feed or {}).get("everyone"))
    covered = {p["conversationExternalId"] for p in profiles if p.get("avatarBase64")}
    budget = 120_000 - sum(len(p.get("avatarBase64", "")) for p in profiles)
    due = []
    for conversation, known in sorted(state["conversations"].items(), key=lambda item: -item[1].get("at", 0)):
        if len(due) >= AVATARS_PER_SCAN or len(profiles) + len(due) >= MAX_PROFILES:
            break
        chat = everyone.get(conversation)
        if chat and chat["name"] and conversation not in covered and now - state["avatars"].get(conversation, 0) > AVATAR_REFRESH_MS:
            due.append((conversation, chat))
    pictures = wechat_avatars(desktop, state, [chat["peer"] for _, chat in due]) if driver == "wechat" and due else {}
    out = []
    for conversation, chat in due:
        if budget <= 0 or time.monotonic() - started > AVATAR_WINDOW_S:
            break
        state["avatars"][conversation] = now
        picture = qq_avatar(chat["kind"], chat["peer"] if chat["kind"] == "group" else chat["uin"]) \
            if driver == "qq" else pictures.get(chat["peer"])
        if picture is None:
            continue
        encoded = base64.b64encode(picture).decode("ascii")
        budget -= len(encoded)
        out.append({"conversationExternalId": conversation, "displayName": chat["name"][:200],
                    "conversationType": chat["kind"], "avatarBase64": encoded})
    return out


def split_preview(preview):
    """The row markers, the sender a group preview names, and the message text."""
    markers = ROW_MARKERS.match(preview)
    marker_text = markers.group(0) if markers else ""
    rest = preview[len(marker_text):]
    sender = SENDER.match(rest)
    # A pat with a suffix reads 我拍了拍 "name" 说：text, which is a notice rather than a sender.
    if sender and "拍了拍" not in sender.group(1):
        return marker_text, sender.group(1).strip(), sender.group(2).strip()
    return marker_text, None, rest.strip()


def own_echo(state, conversation, texts, now):
    """Whether a preview repeats a message this adapter just sent; consumes the matching record."""
    entries = state["recent"].get(conversation) or []
    wanted = {digest(collapse(text)) for text in texts if text}
    for index, entry in enumerate(entries):
        if now - entry.get("at", 0) < RECENT_SEND_MS and (entry.get("t") in wanted or set(entry.get("ts") or ()) & wanted):
            del entries[index]
            return True
    return False


def row_traits(row):
    return "{}{}{}".format(int(bool(row["muted"])), int(bool(row["pinned"])), row["placement"][0])


def rows_known(driver, rows, seen, conversation_of):
    """Whether the chat list as read, before any pin sampling, shows nothing the last full scan did not: every row's
    preview and mute state as last seen and no unread count grown. QQ pins need a screenshot, so they are compared on
    full scans only."""
    if not rows:
        return False
    for row in rows:
        conversation = conversation_of(row["name"])
        if row["name"] in AGGREGATES[driver] or not row["preview"] or conversation is None:
            continue
        previous = seen.get(conversation)
        unread = row["unread"] if isinstance(row["unread"], int) else 0
        if previous is None or previous.get("p") != digest(row["preview"]) or unread > previous.get("u", 0):
            return False
        traits, known = row_traits(row), previous.get("s") or ""
        if (traits != known) if driver == "wechat" else (traits[0] + traits[2:] != known[:1] + known[2:]):
            return False
    return True


def quiet_background(message, quiet, viewed):
    return (message.get("conversationType") == "group" and
            message.get("trigger", "background") == "background" and
            message.get("isSelf") is not True and message.get("presentation") != "system" and
            message.get("conversationExternalId") in quiet and message.get("conversationExternalId") not in viewed)


def scan(request, config):
    started = time.monotonic()
    driver = request.get("driver")
    if driver not in APPS:
        raise AdapterError("driver_unsupported")
    desktop, _ = container(config, request.get("profile"))
    state = load_state(request.get("profile"))
    window_id, tree = scan_view(desktop, driver)
    check_account(desktop, driver, request)
    owner = None
    if driver == "qq":
        owner = (qq_owner(tree) if tree else None) or state.get("owner")
        state["owner"] = owner
    cursor = request.get("cursor") if isinstance(request.get("cursor"), dict) else {}
    seen = dict(cursor.get("chats") or {})
    limit = max(1, min(int(request.get("limit") or 100), 100))
    now = int(time.time() * 1000)
    # Senders whose picture went out in the last committed scan count as refreshed only now.
    state.setdefault("senders", {}).update({k: v for k, v in (cursor.get("sa") or {}).items() if isinstance(v, int)})
    full_at = cursor.get("full") if isinstance(cursor.get("full"), int) else 0

    # Another tab or an open folder shows no main list; the client's databases still give every message.
    rows = (main_rows(driver, tree) or []) if tree and not in_folder(driver, tree) else []
    account = str(request.get("account") or "")
    # The client's own database gives every chat's messages in full, with sender and time, folded chats included.
    names = [r["name"] for r in rows if r["name"] not in AGGREGATES[driver]]
    if driver == "qq":
        feed = qq_store_feed(desktop, state, account, cursor.get(driver), limit, names)
    else:
        feed = wechat_store_feed(desktop, state, cursor.get(driver), limit, names)
    prefix = APPS[driver]["prefix"]
    viewed = set(request.get("viewedGroups", []))
    contacts = (feed or {}).get("chats") or {}
    remembered = {}
    for key, known in state["conversations"].items():
        remembered.setdefault(known.get("name"), []).append(key)

    def conversation_of(name):
        """The chat id behind a list row's name: the store's match, or while the store cannot be read the one chat
        last seen under that name; None when neither is unique."""
        if contacts.get(name):
            return "{}-{}".format(prefix, contacts[name]["id"])
        keys = (remembered.get(name) or []) if feed is None else []
        return keys[0] if len(keys) == 1 else None
    remember_settings(state, feed, prefix)
    muted_by = dict(state.get("quiet") or {})
    for row in rows:
        key = conversation_of(row["name"])
        if key and key not in muted_by:
            muted_by[key] = row["muted"]
    group_ids = {key for key, chat in by_conversation(prefix, (feed or {}).get("everyone")).items()
                 if chat.get("kind") == "group"}

    def quiet_page(messages, profiles):
        current = {m["conversationExternalId"] for m in messages if m.get("conversationType") == "group"}
        for profile in profiles:
            key = profile["conversationExternalId"]
            if key in group_ids or key in current or profile.get("conversationType") == "group":
                current.add(key)
                profile["conversationType"] = "group"
                if key in muted_by:
                    profile["muted"] = muted_by[key]
        return {key for key in current if request.get("alwaysQuiet") is True or muted_by.get(key) is True}

    def outgoing(messages, quiet):
        return [m for m in messages if not quiet_background(m, quiet, viewed)]

    unread_by = by_conversation(prefix, (feed or {}).get("unread"))
    store_cursor = (feed.get("start") or cursor.get(driver)) if feed else cursor.get(driver)
    pictures_due = driver == "qq" and any(
        r.get("bounds") and not r["unread"] and conversation_of(r["name"]) and
        now - state["avatars"].get(conversation_of(r["name"]), 0) > AVATAR_REFRESH_MS for r in rows)
    unread_moved = any(state.get("unread", {}).get(key, count) != count
                       for key, count in unread_by.items() if key in state["conversations"])
    if feed is None and not rows:
        raise AdapterError("chat_list_hidden")
    if now - full_at < FULL_SCAN_MS and not pictures_due and rows_known(driver, rows, seen, conversation_of) \
            and not unread_moved:
        # The list is as last read, so only the database's new messages go out, without re-reading the list.
        messages, upload_messages = [], []
        if feed and feed["messages"]:
            messages = feed_events(driver, feed, owner, state, {r["name"]: r for r in rows}, now)
            upload_messages = outgoing(messages, quiet_page(messages, []))
            attach_stickers(driver, desktop, state, request, feed["messages"], upload_messages, started)
            store_cursor = feed_cursor(store_cursor, feed["messages"])
            if driver == "qq":
                prefetch_pictures(desktop, state, feed["messages"], now, started)
        sender_avatars = sender_pictures(driver, desktop, state, upload_messages, now, started) if upload_messages else []
        quiet = settings_profiles(state, [])
        quiet += missing_avatars(driver, desktop, state, feed, quiet, now, started)
        quiet_groups = quiet_page(messages, quiet)
        save_state(state)
        return {"ok": True, "sourceReadStatus": "complete", "health": "online",
                "cursor": dict(cursor, sa=sent_senders(sender_avatars, now), **{driver: store_cursor}),
                "messages": messages, "conversationProfiles": quiet, "senderAvatars": sender_avatars, "quietGroups": sorted(quiet_groups), "active": True,
                "more": bool(feed and feed["more"])}
    if driver == "qq" and rows:
        rows = qq_mark_pinned(desktop, window_id, rows, qq_open_chat(tree))

    messages, profiles, more = [], [], False
    latest_at, avatar_fetches = {}, 0
    if feed:
        for message in feed_events(driver, feed, owner, state, {r["name"]: r for r in rows}, now):
            messages.append(message)
            stamp = int(datetime.datetime.fromisoformat(message["occurredAt"].replace("Z", "+00:00")).timestamp() * 1000)
            latest_at[message["conversationExternalId"]] = max(stamp, latest_at.get(message["conversationExternalId"], 0))
        upload_messages = outgoing(messages, quiet_page(messages, []))
        attach_stickers(driver, desktop, state, request, feed["messages"], upload_messages, started)
        store_cursor = feed_cursor(store_cursor, feed["messages"])
        more = bool(feed["more"])
        if driver == "qq":
            prefetch_pictures(desktop, state, feed["messages"], now, started)
    for row in rows:
        conversation = conversation_of(row["name"])
        if row["name"] in AGGREGATES[driver] or conversation is None:
            continue
        if not row["preview"]:
            # A chat opened without messages yet has no preview but must still be sendable.
            state["conversations"][conversation] = {"name": row["name"], "folder": row["placement"] == "folded", "at": now}
            continue
        markers, sender, body = split_preview(row["preview"])
        previous = seen.get(conversation)
        contact = contacts.get(row["name"])
        group = contact["kind"] == "group" if contact else bool(sender) or bool(previous and previous.get("g"))
        fingerprint = digest(row["preview"])
        unread = row["unread"] if isinstance(row["unread"], int) else 0
        state["conversations"][conversation] = {"name": row["name"], "folder": row["placement"] == "folded", "at": now}
        if row["pinned"] is None:
            row["pinned"] = bool(previous and len(previous.get("s") or "") > 1 and previous["s"][1] == "1")
        traits = row_traits(row)
        changed = previous is None or previous.get("p") != fingerprint or unread > previous.get("u", 0)
        picture = None
        if driver == "qq" and contact and avatar_fetches < 8 and now - state["avatars"].get(conversation, 0) > AVATAR_REFRESH_MS:
            avatar_fetches += 1
            picture = qq_avatar(contact["kind"], contact["peer"] if group else contact["uin"])
        if not changed and previous.get("s") == traits and picture is None:
            continue
        if (changed and feed is None and len(messages) >= limit) or len(profiles) >= MAX_PROFILES:
            more = True
            continue
        # A draft row previews unsent text in the input box.
        if changed and feed is None and "草稿" not in markers and not own_echo(state, conversation, [row["preview"], body], now):
            message = {
                "externalId": "{}:{}:{}".format(conversation, fingerprint, now),
                "conversationExternalId": conversation,
                "conversationTitle": row["name"][:200],
                "senderName": (sender if group and sender else row["name"])[:200],
                "occurredAt": iso(now),
                "observedAt": iso(now),
                "body": (body or row["preview"])[:MAX_BODY],
                "conversationType": "group" if group else "direct",
                "trigger": ("mention" if "@" in markers else "background") if group else "direct",
                "placement": row["placement"],
            }
            notice = not sender and (QQ_NOTICE if driver == "qq" else WECHAT_NOTICE_PREVIEW).search(body or "")
            if group and owner and sender == owner:
                message["isSelf"] = True
            elif notice:
                message.update({"presentation": "system", "isSelf": False, "senderName": row["name"][:200]})
            elif driver == "wechat" and group and not sender:
                # WeChat names the sender of every group preview except the account's own messages.
                message.update({"isSelf": True, "senderName": "我"})
            messages.append(message)
        quiet = muted_by.get(conversation)
        profile = {"conversationExternalId": conversation, "displayName": row["name"][:200],
                   "conversationType": "group" if group else "direct", "placement": placement_of(state, row, conversation),
                   "pinned": bool(row["pinned"]), "muted": bool(row["muted"]) if quiet is None else quiet}
        state.setdefault("muted", {})[conversation] = profile["muted"]
        if changed:
            profile["lastMessagePreview"] = row["preview"][:500]
            profile["lastMessageAt"] = iso(latest_at.get(conversation, now))
        # QQ's database counts what was read on any device; the list badge stops at 99+.
        count = unread_by.get(conversation, row["unread"])
        if isinstance(count, int):
            profile["unreadCount"] = count
            profile["unreadObservedAt"] = iso(now)
        if picture is not None and sum(len(p.get("avatarBase64", "")) for p in profiles) < 120_000:
            profile["avatarBase64"] = base64.b64encode(picture).decode("ascii")
            state["avatars"][conversation] = now
        profiles.append(profile)
        seen[conversation] = {"p": fingerprint, "u": unread, "g": group, "s": traits,
                              "at": now if changed else previous.get("at", now)}
    # Read state follows the client: every known QQ chat's unread count, including chats off the visible list.
    reported = state.setdefault("unread", {})
    for profile in profiles:
        if "unreadCount" in profile:
            reported[profile["conversationExternalId"]] = profile["unreadCount"]
    for conversation, count in unread_by.items():
        if conversation not in state["conversations"] or len(profiles) >= MAX_PROFILES:
            continue
        if reported.get(conversation) == count:
            continue
        profiles.append({"conversationExternalId": conversation,
                         "displayName": state["conversations"][conversation]["name"][:200], "unreadCount": count,
                         "unreadObservedAt": iso(now)})
        reported[conversation] = count
    profiles += settings_profiles(state, profiles)
    profiles += missing_avatars(driver, desktop, state, feed, profiles, now, started)
    quiet_groups = quiet_page(messages, profiles)
    upload_messages = outgoing(messages, quiet_groups)
    sender_avatars = sender_pictures(driver, desktop, state, upload_messages, now, started)
    save_state(state)
    kept = sorted(seen.items(), key=lambda item: -item[1].get("at", 0))[:MAX_REMEMBERED]
    return {"ok": True, "sourceReadStatus": "complete", "health": "online",
            "cursor": {"chats": dict(kept), "full": now, "sa": sent_senders(sender_avatars, now), driver: store_cursor},
            "messages": messages, "conversationProfiles": profiles, "senderAvatars": sender_avatars, "quietGroups": sorted(quiet_groups), "active": True,
            "more": more}


def chat_input(driver, tree, name):
    """Match the full chat title, including the WeChat transfer assistant's expanded label."""
    def named(node_name):
        return node_name == name or (driver == "wechat" and name == "文件传输" and node_name == "文件传输助手")
    if driver == "wechat":
        node = find(tree, lambda n: n.get("role") == "text" and (n.get("states") or {}).get("editable")
                    and n.get("name") != "搜索" and named(n.get("name")))
        return (node, (node.get("text") or "") if node else "")
    node = find(tree, lambda n: n.get("role") == "section" and (n.get("states") or {}).get("editable") and named(n.get("name")))
    if node is None:
        titled = find(tree, lambda n: n.get("role") == "button" and named(n.get("name")) and (n.get("bounds") or {}).get("x", 0) > 300)
        editable = [n for n in walk(tree) if n.get("role") == "section" and (n.get("states") or {}).get("editable")]
        node = editable[0] if titled and len(editable) == 1 else None
    if node is None:
        return None, ""
    return node, "\n".join(text_of(n) for n in walk(node) if n is not node and n.get("role") == "static" and text_of(n))


def last_message(driver, tree):
    if driver == "wechat":
        messages = find(tree, lambda n: n.get("role") == "list" and n.get("name") == "消息")
        items = [n for n in (messages.get("children") or []) if n.get("role") == "list item"] if messages else []
        return (items[-1].get("name") or "") if items else "", len(items)
    messages = find(tree, lambda n: n.get("name") == "消息列表")
    texts = [text_of(n) for n in walk(messages) if n.get("role") == "static" and text_of(n)] if messages else []
    return (texts[-1] if texts else ""), len(texts)


def qq_result_match(item, name):
    """How a QQ search result names `name`: "exact", "truncated" (a long name cut off with an ellipsis) or None.
    Results list the name in pieces followed by descriptions such as member counts or the matched message; the pieces
    lose the spaces between them, so names are compared without whitespace."""
    name = re.sub(r"\s+", "", name)
    joined = ""
    for child in walk(item):
        piece = text_of(child) if child is not item and child.get("role") == "static" else ""
        if not piece:
            continue
        if piece in ("...", "…"):
            return "truncated" if len(joined) >= 4 and name.startswith(joined) else None
        joined += re.sub(r"\s+", "", piece)
        if joined == name:
            return "exact"
        if not name.startswith(joined):
            return None
    return None


def qq_search_queries(name):
    """The whole name, then its first run of letters, digits or Chinese characters for names whose punctuation or
    symbols QQ search does not match. An early run keeps the hit near the start of the name, which results otherwise
    show behind an ellipsis."""
    run = next((r for r in re.findall(r"[0-9A-Za-z\u4e00-\u9fff]+", name) if len(r) >= 2), "")
    return [name] + ([run] if run and run != name else [])


def restore_from_tray(desktop, driver):
    """Shows a client whose main window was hidden to the panel tray (WeChat's tray button is named, QQ's sits beside it).
    A task button carries its window's title, so one for a chat window is not taken for the tray icon."""
    panel = next((s for s in desktop.call("/desktop").get("surfaces") or [] if s.get("title") == "面板"), None)
    if panel is None:
        return False
    tree = desktop.tree(panel["id"])
    tray = [n for n in walk(tree) if n.get("role") == "button" and n.get("bounds")
            and n.get("name") not in ("开始菜单", "通知", "时钟", "显示桌面")]
    if driver == "wechat":
        target = next((n for n in tray if (n.get("name") or "").lower() == "wechat"), None)
    else:
        target = next((n for n in tray if (n.get("name") or "").lower() in ("qq", "")), None)
    if target is None:
        return False
    desktop.click(target["bounds"])
    time.sleep(2)
    return True


def open_conversation(desktop, driver, window_id, tree, name, folded):
    """Opens the chat named `name` and returns the window tree once its input belongs to that chat."""
    node, _ = chat_input(driver, tree, name)
    if node is not None:
        return tree
    desktop.activate(window_id)
    if driver == "wechat":
        folder = APPS[driver]["folder"]
        if folded:
            if wechat_find_row(desktop, window_id, "会话", folder) is None or \
                    not stable_click(desktop, window_id, row_locator(driver, "会话", folder)):
                raise AdapterError("conversation_not_found")
            wait_for(lambda: in_folder(driver, desktop.tree(window_id)), 3)
        list_name = folder if folded else "会话"
        if wechat_find_row(desktop, window_id, list_name, name) is None or \
                not stable_click(desktop, window_id, row_locator(driver, list_name, name)):
            raise AdapterError("conversation_not_found")
    else:
        # QQ search results stay still while the chat list reorders.
        search = control_in(tree, r'entry\b')
        if not search:
            raise AdapterError("conversation_not_found")
        results, match = [], None

        def exact_listed():
            results[:] = [n for n in walk(desktop.tree(window_id)) if n.get("role") == "list item" and n.get("bounds")]
            return any(qq_result_match(n, name) == "exact" for n in results)
        for query in qq_search_queries(name):
            desktop.direct_press(window_id, search)
            desktop.focus_pointer_window()
            type_into(desktop, query, replace=True)
            wait_for(exact_listed, 3, every=0.1)
            exact = [n for n in results if qq_result_match(n, name) == "exact"]
            truncated = [n for n in results if qq_result_match(n, name) == "truncated"]
            match = exact[0] if exact else (truncated[0] if len(truncated) == 1 else None)
            if match is not None:
                break
        if match is None:
            # Escape would hide the client to the tray, so the search text is cleared by hand.
            clear_input(desktop)
            raise AdapterError("conversation_not_found")
        desktop.direct_press(window_id, match)

    def opened():
        tree = desktop.tree(window_id)
        return tree if chat_input(driver, tree, name)[0] is not None else None
    tree = wait_for(opened, 4, every=0.1)
    if tree is None:
        raise AdapterError("conversation_open_failed")
    return tree


def mention_parts(body, mentions):
    """`body` split into (is_mention, text) pieces, a mention being "@<name>" for a name in `mentions`."""
    names = sorted({m for m in mentions if m}, key=len, reverse=True)
    parts, start, index = [], 0, 0
    while index < len(body):
        hit = next((n for n in names if body.startswith("@" + n, index)), None)
        if hit is None:
            index += 1
            continue
        if index > start:
            parts.append((False, body[start:index]))
        parts.append((True, hit))
        index += len(hit) + 1
        start = index
    if start < len(body):
        parts.append((False, body[start:]))
    return parts


def without_mentions(text, mentions):
    """`text` with mention pills (WeChat shows each as U+FFFC) and "@<name>" pieces removed, whitespace collapsed."""
    for name in sorted(mentions, key=len, reverse=True):
        text = text.replace("@" + name, "")
    return collapse(text.replace("\ufffc", ""))


def qq_mentions(field):
    """QQ wraps each real mention in a section inside the paragraph, unlike ordinary typed text."""
    tags = []
    for paragraph in walk(field):
        if paragraph.get("role") != "paragraph":
            continue
        for span in paragraph.get("children") or []:
            if span.get("role") != "section":
                continue
            label = "".join(text_of(child) for child in walk(span) if child.get("role") == "static")
            if label.startswith("@"):
                tags.append(label[1:])
    return tags


def pick_qq_mention(desktop, window_id, chat, account, expected):
    def option():
        tree = desktop.tree(window_id)
        field, draft = chat_input("qq", tree, chat)
        if not field or not field.get("states", {}).get("focused") or not draft.endswith("@" + account):
            return None
        menu = find(tree, lambda n: n.get("role") == "embedded" and n.get("name") == "成员列表")
        rows = (menu or {}).get("children") or []
        if len(rows) == 1 and rows[0].get("role") == "section" and rows[0].get("bounds"):
            return rows[0]
        return None

    item = wait_for(option, 2, every=0.1)
    if item is None:
        raise AdapterError("mention_unavailable")
    desktop.direct_press(window_id, item)

    def inserted():
        field, _ = chat_input("qq", desktop.tree(window_id), chat)
        if not field:
            return False
        selected = qq_mentions(field)
        if len(selected) < len(expected):
            return False
        if selected != expected:
            raise AdapterError("mention_mismatch")
        return True

    if not wait_for(inserted, 2, every=0.1):
        raise AdapterError("mention_unavailable")


def type_text(desktop, driver, window_id, tree, name, body, mentions=(), mention_accounts=None):
    node, _ = chat_input(driver, tree, name)
    if node is None or not node.get("bounds"):
        raise AdapterError("input_not_found")
    desktop.focus_composer(window_id, node)
    selected = []
    for is_mention, text in mention_parts(body, mentions):
        if not is_mention:
            if text:
                desktop.write(text)
            continue
        desktop.type_keys("@")
        time.sleep(0.3)
        if driver == "qq":
            account = mention_accounts[text]
            desktop.type_keys(account)
            selected.append(text)
            pick_qq_mention(desktop, window_id, name, account, selected)
        else:
            desktop.type_keys(text)
            popup = wait_for(lambda: any(w.get("app_id") == "wechat" and w.get("type") == "utility" and w.get("mapped")
                                         for w in desktop.windows()), 2, every=0.1)
            if not popup:
                raise AdapterError("mention_unavailable")
            # Return without the list open would send the draft.
            desktop.key("Return")
            time.sleep(0.2)


def clear_input(desktop):
    desktop.key("ctrl+a", "BackSpace")


def outgoing_files(entry, attachments, command_id):
    """Copies each attachment into the profile's outgoing directory, which the container mounts, under its own file
    name (recipients see it) in a fresh folder; returns (attachment, path inside the container) pairs."""
    host = os.path.expanduser(str(entry.get("outgoingDirectory") or ""))
    inside = str(entry.get("containerOutgoingDirectory") or "").rstrip("/")
    if not host or not os.path.isabs(host) or not inside.startswith("/"):
        raise AdapterError("attachments_unconfigured")
    os.makedirs(host, mode=0o755, exist_ok=True)
    now = time.time()
    with os.scandir(host) as entries:
        for item in entries:
            try:
                if item.is_dir(follow_symlinks=False) and now - item.stat(follow_symlinks=False).st_mtime > OUTGOING_KEEP_S:
                    shutil.rmtree(item.path, ignore_errors=True)
            except OSError:
                pass
    folder = "{}-{}".format(digest(str(command_id))[:10], secrets.token_hex(4))
    os.mkdir(os.path.join(host, folder), 0o755)
    staged = []
    for index, attachment in enumerate(attachments):
        # Clipboard images often share a filename within the same message.
        directory = os.path.join(folder, str(index))
        os.mkdir(os.path.join(host, directory), 0o755)
        target = os.path.join(host, directory, attachment["fileName"])
        shutil.copyfile(attachment["localPath"], target)
        os.chmod(target, 0o644)
        staged.append((attachment, "{}/{}/{}".format(inside, directory, attachment["fileName"])))
    return staged


def dialog_windows(desktop):
    return {int(w["id"]): w for w in desktop.windows() if w.get("type") == "dialog" and w.get("mapped")}


def new_file_dialog(desktop, driver, window_id, before):
    def opened():
        return next((key for key, win in dialog_windows(desktop).items() if key not in before
                     and (driver != "qq" or win.get("parent") == window_id)), None)
    dialog = wait_for(opened, 5, every=0.1)
    if dialog is None:
        raise AdapterError("file_dialog_missing")
    if desktop.call("/desktop").get("focus") != dialog:
        desktop.activate(dialog)
    if desktop.call("/desktop").get("focus") != dialog:
        raise AdapterError("window_not_focused")
    return dialog


def pick_file(desktop, driver, window_id, control, path):
    """Choose a file through the focused Qt name field or the QQ GTK location bar."""
    if not control:
        raise AdapterError("file_button_not_found")
    before = set(dialog_windows(desktop))
    desktop.direct_press(window_id, control)
    dialog = new_file_dialog(desktop, driver, window_id, before)
    if driver == "wechat":
        field = wait_for(lambda: desktop.control(dialog, r'text "文件名称'), 2, every=0.1)
        if not field:
            raise AdapterError("file_field_missing")
        desktop.focus_composer(dialog, field)
        type_into(desktop, path, replace=True)
    else:
        desktop.key("ctrl+l")
        time.sleep(0.2)
        if desktop.call("/desktop").get("focus") != dialog:
            raise AdapterError("window_not_focused")
        desktop.write(path)
        time.sleep(0.2)
    if desktop.call("/desktop").get("focus") != dialog:
        raise AdapterError("window_not_focused")
    desktop.key("Return")
    if not wait_for(lambda: dialog not in dialog_windows(desktop), 5, every=0.1):
        desktop.tool("window", action="close", window=dialog)
        raise AdapterError("file_not_chosen")


def message_tail(driver, tree):
    """The last entries of the open chat's message list: list item names in WeChat, (role, text) leaves in QQ."""
    if driver == "wechat":
        messages = find(tree, lambda n: n.get("role") == "list" and n.get("name") == "消息")
        return [n.get("name") or "" for n in (messages.get("children") or []) if n.get("role") == "list item"][-6:] \
            if messages else []
    messages = find(tree, lambda n: n.get("name") == "消息列表")
    leaves = [(n.get("role"), text_of(n)) for n in walk(messages)
              if n.get("role") == "image" or (n.get("role") == "static" and text_of(n))] if messages else []
    return leaves[-16:]


def visible_copies(driver, tree, text):
    tail = message_tail(driver, tree)
    values = tail if driver == "wechat" else (value for role, value in tail if role == "static")
    return sum(collapse(value) == text for value in values)


def file_landed(driver, tail, before, attachment, as_image):
    if tail == before or not tail:
        return False
    name = attachment["fileName"]
    if driver == "wechat":
        last = tail[-1]
        if last.startswith("文件\n" + name + "\n"):
            return True
        return as_image and last in ("图片", "动画表情")
    if as_image:
        return tail[-1][0] == "image"
    statics = [text for role, text in tail if role == "static"]
    return bool(statics) and statics[-1].endswith("已发送") and name in "".join(statics)


def qq_file_confirmation(tree, name, file_name):
    """QQ asks before sending a file: "发送给 <chat>", the file name, and a 发送(n) button."""
    target = find(tree, lambda n: n.get("role") == "static" and text_of(n).startswith("发送给 "))
    if target is None:
        return False
    chat = text_of(target)[len("发送给 "):].rstrip("…. ")
    if not chat or not (chat == name or name.startswith(chat)):
        return False
    return any(n.get("role") == "paragraph" and "".join(text_of(c) for c in walk(n) if c is not n) == file_name
               for n in walk(tree))


def send_file(desktop, driver, window_id, tree, name, attachment, path):
    """Submit one file only after verifying the native selection and its recipient."""
    node, draft = chat_input(driver, tree, name)
    if node is None or collapse(draft) or not plain_draft(driver, node, draft):
        raise AdapterError("input_mismatch")
    before = message_tail(driver, tree)
    as_image = attachment["mimeType"] in IMAGE_TYPES
    if driver == "wechat":
        control = control_in(tree, r'button "发送文件"')
    else:
        control = control_in(tree, r'button "图片"') if as_image else None
        as_image = bool(control)
        control = control or control_in(tree, r'button "文件"')
    pick_file(desktop, driver, window_id, control, path)

    def ready():
        current = desktop.tree(window_id)
        if driver == "qq" and not as_image:
            if qq_file_confirmation(current, name, attachment["fileName"]):
                return control_in(current, r'button "发送\(1\)"')
            return None
        node, held = chat_input(driver, current, name)
        if not node:
            return None
        if driver == "wechat":
            return node if collapse(held) == "\ufffc" else None
        held = "".join(text_of(n) or (n.get("text") or "") for n in walk(node) if n.get("role") == "paragraph")
        if re.sub(r"[\s\u200b]", "", held) == "\ufffc":
            return control_in(current, r'button "发送"')

    control = wait_for(ready, 4, every=0.1)
    if not control:
        raise AdapterError("file_confirmation_mismatch")
    if driver == "wechat":
        if desktop.call("/desktop").get("focus") != window_id:
            raise AdapterError("window_not_focused")
        desktop.key("Return")
    else:
        desktop.direct_press(window_id, control)
    return before, as_image


def wait_for(check, seconds, every=0.3):
    """Polls `check` until it returns something truthy or `seconds` pass; returns its last result."""
    deadline = time.time() + seconds
    while True:
        time.sleep(every)
        result = check()
        if result or time.time() >= deadline:
            return result


def echo_texts(attachment):
    """Chat-list previews the client may show for a file this adapter sent."""
    name = attachment["fileName"]
    if attachment["mimeType"] in IMAGE_TYPES:
        return ["[图片]", "[动画表情]", "[表情]", name, "[文件]" + name]
    return [name, "[文件]" + name, "[文件] " + name]


def valid_attachments(request):
    attachments = request.get("attachments") or []
    if not isinstance(attachments, list) or len(attachments) > MAX_ATTACHMENTS:
        return None
    for attachment in attachments:
        if not isinstance(attachment, dict) or not isinstance(attachment.get("fileName"), str) \
                or not SAFE_FILE_NAME.match(attachment["fileName"]) or attachment["fileName"] in (".", "..") \
                or attachment["fileName"].startswith(".") or not isinstance(attachment.get("mimeType"), str) \
                or not isinstance(attachment.get("localPath"), str) or not os.path.isfile(attachment["localPath"]):
            return None
    return attachments


def plain_draft(driver, node, draft):
    """Whether a draft in the chat input is text alone, which can be typed back after the send; WeChat holds mentions,
    pictures and stickers as U+FFFC objects, and QQ shows them as images inside the input."""
    if driver == "wechat":
        return "\ufffc" not in draft
    return not qq_mentions(node) and not any(n.get("role") in ("image", "img", "graphic") for n in walk(node))


def put_back_draft(desktop, driver, window_id, name, draft):
    """Types a draft set aside for the send back into the chat input, when the input is still empty."""
    try:
        tree = desktop.tree(window_id)
        node, current = chat_input(driver, tree, name)
        if node is None or collapse(current):
            return
        type_text(desktop, driver, window_id, tree, name, draft)
    except AdapterError as error:
        print("draft_not_restored: {}".format(error), file=sys.stderr)


def send(request, config):
    """One approved send: each file, then the text. A text draft already in the chat input is set aside and typed
    back afterwards. Failures before anything was sent report `dispatched: false`; once something may have gone out,
    a result that cannot be confirmed reports neither a receipt nor `dispatched: false`, which the runtime treats as
    uncertain and never retries on its own."""
    held = []
    try:
        return deliver(request, config, held)
    finally:
        if held:
            put_back_draft(*held[0])


def deliver(request, config, held):
    driver = request.get("driver")
    body = request.get("body") if isinstance(request.get("body"), str) else ""
    body = body.replace("\r\n", "\n").strip()
    if driver not in APPS:
        return {"ok": False, "dispatched": False, "error": "driver_unsupported"}
    attachments = valid_attachments(request)
    if attachments is None:
        return {"ok": False, "dispatched": False, "error": "invalid_attachments"}
    if (not body and not attachments) or len(body) > MAX_BODY:
        return {"ok": False, "dispatched": False, "error": "invalid_body"}
    mentions = request.get("mentions") or []
    if not isinstance(mentions, list) or len(mentions) > 10 or not all(
            isinstance(m, str) and 0 < len(m) <= 64 and "\n" not in m and "@" + m in body for m in mentions):
        return {"ok": False, "dispatched": False, "error": "invalid_mentions"}
    accounts = request.get("mentionAccounts") or {}
    if driver == "qq" and mentions and (not isinstance(accounts, dict) or any(
            not isinstance(accounts.get(m), str) or not re.fullmatch(r"[1-9][0-9]*", accounts[m]) for m in mentions)):
        return {"ok": False, "dispatched": False, "error": "mention_identity_unknown"}
    conversation = request.get("conversationExternalId")
    dispatched = False

    def refused(error):
        # After a file went out, a later refusal still leaves the command partly sent.
        return {"ok": False, "error": error} if dispatched else {"ok": False, "dispatched": False, "error": error}

    try:
        desktop, entry = container(config, request.get("profile"))
        state = load_state(request.get("profile"))
        target = state["conversations"].get(conversation) if isinstance(conversation, str) else None
        if not target:
            return refused("conversation_unknown")
        name = target["name"]
        staged = outgoing_files(entry, attachments, request.get("commandId")) if attachments else []
        check_account(desktop, driver, request)
        compact = driver == "qq" and not staged and not mentions
        window_id, tree = open_client(desktop, driver, name, compact=compact)
        desktop.activate(window_id)
        tree = open_conversation(desktop, driver, window_id, tree, name, bool(target.get("folder")))
        node, draft = chat_input(driver, tree, name)
        if not node:
            return refused("input_not_found")
        if not plain_draft(driver, node, draft):
            return refused("draft_present")
        if collapse(draft):
            desktop.focus_composer(window_id, node)
            clear_input(desktop)

            def emptied():
                current = desktop.tree(window_id)
                field, text = chat_input(driver, current, name)
                return current if field and not collapse(text) else None
            tree = wait_for(emptied, 2, every=0.1)
            if not tree:
                return refused("draft_present")
            held.append((desktop, driver, window_id, name, draft))
        for attachment, path in staged:
            before, as_image = send_file(desktop, driver, window_id, tree, name, attachment, path)
            dispatched = True

            def landed_file():
                current = desktop.tree(window_id)
                if chat_input(driver, current, name)[0] and file_landed(
                        driver, message_tail(driver, current), before, attachment, as_image):
                    return current

            tree = wait_for(landed_file, FILE_SEND_WAIT_S, every=0.2)
            if not tree:
                return {"ok": False, "error": "send_unverified"}
        now = int(time.time() * 1000)
        if not body:
            state["recent"].setdefault(conversation, []).append(
                {"ts": [digest(collapse(text)) for text in echo_texts(attachments[-1])], "at": now})
            save_state(state)
            return {"ok": True, "receipt": "{}:{}:{}".format(conversation, digest(json.dumps(
                [a["fileName"] for a in attachments], ensure_ascii=False)), now)}
        before_text, before_count = last_message(driver, tree)
        expected = collapse(body)
        identical = collapse(before_text) == expected
        copies = visible_copies(driver, tree, expected) if identical else 0
        wanted = [text for is_mention, text in mention_parts(body, mentions) if is_mention]

        def clear_partial():
            if desktop.call("/desktop").get("focus") != window_id:
                return
            field, value = chat_input(driver, desktop.tree(window_id), name)
            if not field or not field.get("states", {}).get("focused") or not collapse(value):
                return
            partial = collapse(value)
            if driver == "qq" and mentions:
                for actual, intended in zip(qq_mentions(field), wanted):
                    partial = partial.replace("@" + collapse(actual), "@" + collapse(intended), 1)
                prefix, marker, query = partial.rpartition("@")
                if marker and query and any(accounts[m].startswith(query) for m in mentions):
                    partial = prefix + marker
            if expected.startswith(partial) or (driver == "wechat" and mentions and
                    without_mentions(body, mentions).startswith(without_mentions(value, mentions))):
                clear_input(desktop)

        try:
            type_text(desktop, driver, window_id, tree, name, body, mentions, accounts)
        except AdapterError:
            clear_partial()
            raise

        def current_chat():
            if compact:
                chat = desktop.qq_chat(window_id)
                if chat_input(driver, chat, name)[0]:
                    return chat
            return desktop.tree(window_id)

        def typed_in():
            current = current_chat()
            node, typed = chat_input(driver, current, name)
            if node is None:
                return None
            if driver == "qq" and mentions:
                return current if qq_mentions(node) == wanted and collapse(typed) == expected else None
            if not mentions:
                return current if collapse(typed) == expected else None
            pills = typed.count("\ufffc") + sum(typed.count("@" + m) for m in mentions)
            return current if pills >= len(wanted) and without_mentions(typed, mentions) == without_mentions(body, mentions) \
                else None
        tree = typed_in() or wait_for(typed_in, 2, every=0.1)
        if not tree:
            clear_partial()
            return refused("input_mismatch")
    except AdapterError as error:
        return refused(str(error))
    except OSError:
        return refused("attachment_staging_failed")

    try:
        send_button = control_in(tree, r'button "发送"') if driver == "qq" else None
        if send_button:
            desktop.direct_press(window_id, send_button)
        elif driver == "wechat" and desktop.call("/desktop").get("focus") == window_id:
            desktop.key("Return")
        else:
            clear_partial()
            return refused("send_control_missing")
        deadline = time.time() + 5
        while time.time() < deadline:
            tree = current_chat()
            node, remaining = chat_input(driver, tree, name)
            last, count = last_message(driver, tree)
            # A virtualized list can drop an older row as a second identical message appears.
            fresh = not identical or count != before_count or visible_copies(driver, tree, expected) > copies
            landed = collapse(last) == expected or (
                mentions and count != before_count and without_mentions(last, mentions) == without_mentions(body, mentions))
            if node is not None and not collapse(remaining) and landed and fresh:
                now = int(time.time() * 1000)
                state["recent"].setdefault(conversation, []).append({"t": digest(expected), "at": now})
                save_state(state)
                return {"ok": True, "receipt": "{}:{}:{}".format(conversation, digest(body), now)}
            time.sleep(0.1)
    except AdapterError as error:
        print(str(error), file=sys.stderr)
    return {"ok": False, "error": "send_unverified"}


WECHAT_TIME_ROW = re.compile(r"^(昨天|前天|星期[一二三四五六日天]|\d{4}年|\d{1,2}月\d{1,2}日)?\s*\d{1,2}:\d{2}$")
WECHAT_NOTICE_ROW = re.compile(r"拍了拍|撤回了一条消息|加入了群聊|邀请|移出了群聊|修改群名|以下为新消息|收到红包|领取了")


def wechat_message_avatars(desktop, window_id, messages):
    """Avatar squares down the message list's left (others) and right (own) edges, read from a screenshot:
    [(top, left_side, bounds)] from top to bottom. Each message row carries one avatar and time and notice rows none."""
    box = messages["bounds"]
    png, (left, top, scale) = desktop.screenshot(window_id)
    rows, bpp = png_left_columns(png, int((box["x"] + box["w"] - left) * scale))
    def px(x, y):
        return rows[int((y - top) * scale)][int((x - left) * scale) * bpp:int((x - left) * scale) * bpp + 3]
    # The list's left padding is never covered by a time label or bubble, unlike its top centre.
    samples = [bytes(px(box["x"] + 6, y)) for y in range(box["y"] + 2, box["y"] + box["h"] - 2, 7)]
    background = max(set(samples), key=samples.count)
    found = []
    for side, x0 in ((True, box["x"] + 20), (False, box["x"] + box["w"] - 58)):
        start = None
        for y in range(box["y"], box["y"] + box["h"]):
            ink = sum(1 for x in range(x0, x0 + 36, 2) if max(abs(a - b) for a, b in zip(px(x, y), background)) > 24)
            if ink >= 6 and start is None:
                start = y
            elif ink < 6 and start is not None:
                if 24 <= y - start <= 48:
                    found.append((start, side, {"x": x0 + 4, "y": start + 4, "w": 28, "h": y - start - 8}))
                start = None
    return sorted(found, key=lambda item: item[0])


def wechat_pat_target(desktop, window_id, tree, message_text):
    """The avatar beside the newest visible message from someone else whose text is `message_text` (a chat-list
    preview, so possibly cut short with an ellipsis), matching message rows to avatars from the bottom up."""
    messages = find(tree, lambda n: n.get("role") == "list" and n.get("name") == "消息")
    if not messages or not messages.get("bounds"):
        raise AdapterError("message_list_missing")
    items = [n.get("name") or "" for n in (messages.get("children") or []) if n.get("role") == "list item"]
    items = [t for t in items if not WECHAT_TIME_ROW.match(t.strip()) and not WECHAT_NOTICE_ROW.search(t)]
    avatars = wechat_message_avatars(desktop, window_id, messages)
    wanted = collapse(message_text).rstrip("…").rstrip(".")
    for item, (_, others, bounds) in zip(reversed(items), reversed(avatars)):
        if others and wanted and collapse(item).startswith(wanted):
            return bounds
    raise AdapterError("pat_target_not_visible")


def pointer_at(desktop):
    found = dict(re.findall(r"(\w+)=(-?\d+)", desktop.xdotool("getmouselocation", "--shell")))
    return int(found["X"]), int(found["Y"])


def pat(request, config):
    """Pats the member who sent a group message: right-clicks their avatar beside the message and picks 拍一拍.
    The client then adds a notice naming whom it patted, which is the receipt."""
    driver = request.get("driver")
    sender = request.get("senderName") if isinstance(request.get("senderName"), str) else ""
    message_text = request.get("messageText") if isinstance(request.get("messageText"), str) else ""
    conversation = request.get("conversationExternalId")
    if driver not in APPS:
        return {"ok": False, "dispatched": False, "error": "driver_unsupported"}
    if not sender or len(sender) > 200:
        return {"ok": False, "dispatched": False, "error": "invalid_sender"}
    try:
        desktop, _ = container(config, request.get("profile"))
        state = load_state(request.get("profile"))
        target = state["conversations"].get(conversation) if isinstance(conversation, str) else None
        if not target:
            return {"ok": False, "dispatched": False, "error": "conversation_unknown"}
        name = target["name"]
        window_id, tree = open_client(desktop, driver)
        check_account(desktop, driver, request)
        tree = open_conversation(desktop, driver, window_id, tree, name, bool(target.get("folder")))
        _, draft = chat_input(driver, tree, name)
        if collapse(draft):
            return {"ok": False, "dispatched": False, "error": "draft_present"}
        before_text, before_count = last_message(driver, tree)
        if driver == "wechat":
            spot = wechat_pat_target(desktop, window_id, tree, message_text)
            desktop.click(spot, button="right")
            time.sleep(0.5)
            x, y = pointer_at(desktop)
            # The menu opens at the pointer: "@ <name>" first, 拍一拍 second.
            item = {"x": x + 16, "y": y + 50, "w": 60, "h": 12}
        else:
            messages = find(tree, lambda n: n.get("name") == "消息列表")
            avatars = [n for n in walk(messages) if n.get("bounds") and n.get("role") in ("button", "image")
                       and n.get("name") == sender + "的头像"] if messages else []
            if not avatars:
                return {"ok": False, "dispatched": False, "error": "pat_target_not_visible"}
            desktop.click(avatars[-1]["bounds"], button="right")
            found = wait_for(lambda: next((n for n in walk(desktop.tree(window_id)) if n.get("bounds")
                                           and n.get("role") == "menu item" and text_of(n) == "拍一拍"), None), 2, every=0.1)
            if found is None:
                desktop.click({"x": avatars[-1]["bounds"]["x"] + 300, "y": avatars[-1]["bounds"]["y"], "w": 40, "h": 10})
                return {"ok": False, "dispatched": False, "error": "pat_menu_missing"}
            item = found["bounds"]
    except AdapterError as error:
        return {"ok": False, "dispatched": False, "error": str(error)}
    try:
        desktop.click(item)

        def noticed():
            last, count = last_message(driver, desktop.tree(window_id))
            return last if count != before_count or collapse(last) != collapse(before_text) else None
        notice = wait_for(noticed, 5, every=0.2)
        if notice and "拍了拍" in notice and sender[:6] in notice:
            now = int(time.time() * 1000)
            state["recent"].setdefault(conversation, []).append({"t": digest(collapse(notice)), "at": now})
            save_state(state)
            return {"ok": True, "receipt": "{}:{}:{}".format(conversation, digest(notice), now)}
        _, draft = chat_input(driver, desktop.tree(window_id), name)
        if collapse(draft):
            # The click took the menu's other entry and left a mention in the input.
            clear_input(desktop)
    except AdapterError as error:
        print(str(error), file=sys.stderr)
    return {"ok": False, "error": "pat_unverified"}


RECALL_MENU_ITEM = r'menu item "撤回"$'
# WeChat draws its context menu as an unmanaged popup outside the accessibility tree, so its red 撤回 row (undo arrow
# and text, 49x14 at scale 1) is found by shape in a screenshot; the red 删除 row in the same place overlaps it ~0.2.
WECHAT_RECALL_MASK = ("101000000", "1ffe111000010", "1002179000018", "10027010001f8", "11f240b800210", "12120c9000420",
                      "1212139000400", "1212303000400", "1212239800400", "13f2201000300", "10022390000ff", "1002301000000",
                      "1ffe481000000", "1002021800000")
WECHAT_RECALL_POINTS = frozenset((x, y) for y, row in enumerate(WECHAT_RECALL_MASK) for x in range(49)
                                 if int(row, 16) >> x & 1)


def wechat_menu_recall(desktop):
    """Bounds of the 撤回 row in WeChat's open context menu, read from a screenshot, or None."""
    result = desktop.call("/tool", "POST", {"name": "screenshot", "arguments": {}})
    image = (result.get("image") or "").split(",", 1)[-1]
    if result.get("failed") or not image:
        raise AdapterError("desktop_action_failed")
    rows, bpp = png_left_columns(base64.b64decode(image), 1 << 16)
    red = set()
    for y, line in enumerate(rows):
        for x in range(0, len(line) // bpp):
            r, g, b = line[x * bpp], line[x * bpp + 1], line[x * bpp + 2]
            if r > 180 and g < 120 and b < 120 and r - g > 90:
                red.add((x, y))
    best, spot = 0.0, None
    for y0 in sorted({y for _, y in red}):
        line = [x for x, y in red if y == y0]
        for x0 in {min(line)}:
            for dx in range(-3, 4):
                for dy in range(-3, 4):
                    placed = {(x0 + dx + x, y0 + dy + y) for x, y in WECHAT_RECALL_POINTS}
                    window = {(x, y) for x, y in red if x0 + dx <= x < x0 + dx + 49 and y0 + dy <= y < y0 + dy + 14}
                    score = len(placed & window) / max(1, len(placed | window))
                    if score > best:
                        best, spot = score, {"x": x0 + dx, "y": y0 + dy, "w": 49, "h": 14}
    return spot if best >= 0.6 else None
QQ_TIME_ROW = re.compile(r"^(昨天|前天|星期[一二三四五六日天]|\d{4}年|\d{1,2}月\d{1,2}日)?\s*\d{1,2}:\d{2}$")


def own_bubbles(desktop, driver, window_id, tree):
    """The own message bubbles of the open chat after its last time label, oldest first, as {kind, text, spot}: kind
    is text, file or image, text is the message text or file name, and spot is a patch inside the bubble to right-click.
    A recall is only allowed for two minutes, so the message being recalled is always in that stretch."""
    found = []
    if driver == "wechat":
        messages = find(tree, lambda n: n.get("role") == "list" and n.get("name") == "消息")
        if not messages or not messages.get("bounds"):
            raise AdapterError("message_list_missing")
        names = [n.get("name") or "" for n in (messages.get("children") or []) if n.get("role") == "list item"]
        stretch = max((i for i, name in enumerate(names) if WECHAT_TIME_ROW.match(name.strip())), default=-1)
        rows = [(i, name) for i, name in enumerate(names)
                if not WECHAT_TIME_ROW.match(name.strip()) and not WECHAT_NOTICE_ROW.search(name)]
        avatars = wechat_message_avatars(desktop, window_id, messages)
        for (index, name), (_, others, bounds) in zip(reversed(rows), reversed(avatars)):
            if index < stretch:
                break
            if others:
                continue
            if name.startswith("文件\n"):
                kind, text = "file", name.split("\n")[1]
            elif name in ("图片", "动画表情"):
                kind, text = "image", ""
            else:
                kind, text = "text", name
            found.append({"kind": kind, "text": text,
                          "spot": {"x": bounds["x"] - 40, "y": bounds["y"] + 4, "w": 20, "h": 12}})
        return found[::-1]
    messages = find(tree, lambda n: n.get("name") == "消息列表")
    if messages is None or not messages.get("bounds"):
        raise AdapterError("message_list_missing")
    box = messages["bounds"]
    nodes = [n for n in walk(messages) if n.get("bounds")]
    stamps = [n["bounds"]["y"] for n in nodes if n.get("role") == "static" and QQ_TIME_ROW.match(text_of(n))]
    top = max(stamps, default=box["y"] - 1)

    def own_side(bounds):
        return bounds["y"] > top and bounds["x"] + bounds["w"] / 2 > box["x"] + box["w"] / 2

    def joined(node):
        return text_of(node) if node.get("role") == "static" else "".join(
            text_of(c) for c in walk(node) if c is not node and c.get("role") == "static")
    texts = [n for n in nodes if own_side(n["bounds"]) and n.get("role") in ("static", "paragraph") and joined(n)]
    inner = [n for n in texts if not any(o is not n and any(c is o for c in walk(n)) for o in texts)]
    for node in inner:
        bounds = node["bounds"]
        found.append({"kind": "text", "text": joined(node), "spot": bounds, "y": bounds["y"]})
    for node in nodes:
        bounds = node["bounds"]
        if node.get("role") == "image" and bounds["w"] >= 24 and bounds["h"] >= 24 and own_side(bounds) \
                and not any(f["y"] <= bounds["y"] < f["y"] + f["spot"]["h"] for f in found):
            found.append({"kind": "image", "text": "", "spot": bounds, "y": bounds["y"]})
    return sorted(found, key=lambda item: item["y"])


def recall_targets(request):
    """What the recall must find: the text bubble, then one bubble per file, as (kind, text)."""
    body = request.get("body") if isinstance(request.get("body"), str) else ""
    files = request.get("files") if isinstance(request.get("files"), list) else []
    targets = [("text", collapse(body))] if collapse(body) else []
    for item in files:
        name = item.get("fileName") if isinstance(item, dict) else None
        if not isinstance(name, str) or not SAFE_FILE_NAME.match(name):
            return None
        image = str(item.get("mimeType") or "") in IMAGE_TYPES
        targets.append(("image", "") if image else ("file", collapse(name)))
    return targets or None


def recall_matches(bubbles, kind, text):
    if kind == "image":
        return [b for b in bubbles if b["kind"] == "image"]
    return [b for b in bubbles if b["kind"] in ("text", "file") and collapse(b["text"]) == text]


def recall_one(desktop, driver, window_id, kind, text, wanted):
    """Recalls the one own bubble matching (kind, text) through its context menu's 撤回, `wanted` being how many
    bubbles of that kind the message put in the chat (one, but all of a message's pictures still there)."""
    tree = desktop.tree(window_id)
    matches = recall_matches(own_bubbles(desktop, driver, window_id, tree), kind, text)
    if not matches:
        raise AdapterError("recall_target_not_found")
    if len(matches) != wanted:
        raise AdapterError("recall_target_ambiguous")
    bounds = matches[-1]["spot"]
    before = set(dialog_windows(desktop))
    desktop.click(bounds, button="right")
    time.sleep(0.8)
    # Only this exact item is ever clicked; the same menu holds 删除.
    item = {"bounds": wechat_menu_recall(desktop)} if driver == "wechat" else desktop.control(window_id, RECALL_MENU_ITEM)
    if item and not item["bounds"]:
        item = None
    if not item:
        desktop.park_pointer(window_id)
        desktop.click({"x": bounds["x"] + bounds["w"] / 2, "y": 18, "w": 0, "h": 0})
        raise AdapterError("recall_menu_missing")
    desktop.press(item)

    def confirmation():
        for key in dialog_windows(desktop):
            if key not in before:
                button = desktop.control(key, r'button "(确定|确认|撤回)"')
                if button:
                    return button
        return desktop.control(window_id, r'button "(确定|确认)"')
    button = wait_for(confirmation, 1.5, every=0.3)
    if button:
        desktop.press(button)

    def recalled():
        current = own_bubbles(desktop, driver, window_id, desktop.tree(window_id))
        return len(recall_matches(current, kind, text)) < len(matches)
    if not wait_for(recalled, 6, every=0.4):
        raise AdapterError("recall_unverified")


def recall(request, config):
    """Recalls the owner's own message from the open chat: each bubble (the text, every file) is found among the own
    bubbles after the chat's last time label, right-clicked, and 撤回 is chosen. A bubble that cannot be found exactly
    once is never guessed at. A failure before anything was recalled reports `dispatched: false`; a click whose
    effect cannot be confirmed, or a failure after part of the message was recalled, reports neither a receipt nor
    `dispatched: false`, which the runtime treats as uncertain."""
    driver = request.get("driver")
    conversation = request.get("conversationExternalId")
    if driver not in APPS:
        return {"ok": False, "dispatched": False, "error": "driver_unsupported"}
    targets = recall_targets(request)
    if targets is None:
        return {"ok": False, "dispatched": False, "error": "invalid_recall"}
    dispatched = False
    images = sum(1 for kind, _ in targets if kind == "image")
    try:
        desktop, _ = container(config, request.get("profile"))
        state = load_state(request.get("profile"))
        target = state["conversations"].get(conversation) if isinstance(conversation, str) else None
        if not target:
            return {"ok": False, "dispatched": False, "error": "conversation_unknown"}
        name = target["name"]
        window_id, tree = open_client(desktop, driver)
        check_account(desktop, driver, request)
        tree = open_conversation(desktop, driver, window_id, tree, name, bool(target.get("folder")))
        desktop.park_pointer(window_id)
        time.sleep(0.5)
        bubbles = own_bubbles(desktop, driver, window_id, desktop.tree(window_id))
        for kind, text in targets:
            wanted = images if kind == "image" else 1
            found = len(recall_matches(bubbles, kind, text))
            if not found:
                return {"ok": False, "dispatched": False, "error": "recall_target_not_found"}
            if found != wanted:
                return {"ok": False, "dispatched": False, "error": "recall_target_ambiguous"}
        # Bottom up, so the bubbles still to recall keep their place.
        for kind, text in reversed(targets):
            recall_one(desktop, driver, window_id, kind, text, images if kind == "image" else 1)
            dispatched = True
            images -= kind == "image"
    except AdapterError as error:
        unsure = dispatched or str(error) == "recall_unverified"
        return {"ok": False, "error": str(error)} if unsure else {"ok": False, "dispatched": False, "error": str(error)}
    now = int(time.time() * 1000)
    state["recent"].setdefault(conversation, []).append({"t": digest("你撤回了一条消息"), "at": now})
    save_state(state)
    return {"ok": True, "receipt": "{}:recall:{}".format(conversation, now)}


def png_encode(rows, width, bpp):
    """An 8-bit PNG (RGB or RGBA) from raw rows, unfiltered."""
    def chunk(kind, data):
        return len(data).to_bytes(4, "big") + kind + data + (zlib.crc32(kind + data) & 0xffffffff).to_bytes(4, "big")
    header = width.to_bytes(4, "big") + len(rows).to_bytes(4, "big") + bytes([8, 6 if bpp == 4 else 2, 0, 0, 0])
    raw = b"".join(b"\x00" + row for row in rows)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def crop_window(desktop, window_id, bounds):
    """PNG bytes of the screen rectangle `bounds` inside the window, cut from a screenshot."""
    png, (left, top, scale) = desktop.screenshot(window_id)
    x0, y0 = max(0, int((bounds["x"] - left) * scale)), max(0, int((bounds["y"] - top) * scale))
    x1, y1 = int((bounds["x"] + bounds["w"] - left) * scale), int((bounds["y"] + bounds["h"] - top) * scale)
    rows, bpp = png_left_columns(png, x1)
    y1 = min(y1, len(rows))
    if x1 - x0 < 8 or y1 - y0 < 8:
        raise AdapterError("media_not_visible")
    return png_encode([row[x0 * bpp:x1 * bpp] for row in rows[y0:y1]], x1 - x0, bpp)


def stage_media(request, data, file_name, mime_type):
    """Writes fetched bytes under the runtime's media directory and returns the attachment entry for them."""
    directory = request.get("mediaDirectory")
    if not isinstance(directory, str) or not os.path.isdir(directory):
        raise AdapterError("media_directory_missing")
    if len(data) > int(request.get("maxMediaBytes") or 0):
        raise AdapterError("media_too_large")
    sha256 = hashlib.sha256(data).hexdigest()
    nonce = secrets.token_hex(4)
    key = "fetch-{}-{}".format(sha256[:24], nonce)
    descriptor, temporary = tempfile.mkstemp(prefix=".fetch-", dir=directory)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.replace(temporary, os.path.join(directory, key))
    # The id goes into a URL path segment, where the runtime percent-encodes ":". The same sticker arrives in many
    # messages and the Worker binds an attachment id to one message, so the id is unique per staging.
    return {"externalId": "fetch-{}-{}-{}".format(request.get("profile"), sha256, nonce), "fileName": file_name,
            "mimeType": mime_type, "sizeBytes": len(data), "sha256": sha256, "stagingKey": key}


def media_nodes(driver, tree, kind, file_name):
    """On-screen message elements of `kind` in the open chat, oldest first."""
    if driver == "wechat":
        messages = find(tree, lambda n: n.get("role") == "list" and n.get("name") == "消息")
        items = [n for n in (messages.get("children") or []) if n.get("role") == "list item" and n.get("bounds")] \
            if messages else []
        if kind == "file":
            return [n for n in items if (n.get("name") or "").startswith("文件\n" + file_name + "\n")]
        found = []
        for item in items:
            if item.get("name") in ("图片", "动画表情"):
                image = find(item, lambda n: n is not item and n.get("role") == "image" and n.get("bounds"))
                found.append(image or item)
        return found
    messages = find(tree, lambda n: n.get("name") == "消息列表")
    if messages is None:
        return []
    if kind == "file":
        return [n for n in walk(messages) if n.get("role") == "paragraph" and n.get("bounds")
                and "".join(text_of(c) for c in walk(n) if c is not n) == file_name]
    return [n for n in walk(messages) if n.get("role") == "image" and n.get("bounds")
            and n["bounds"]["w"] >= 24 and n["bounds"]["h"] >= 24]


# WeChat downloads received files into msg/file/<month>/ under their own names, a repeated name as "name(1).ext".
WECHAT_RECEIVED_FILE = r"""
import glob, os, re, sys
name = sys.argv[1]
stem, ext = os.path.splitext(name)
same = re.compile(re.escape(stem) + r"(\(\d+\))?" + re.escape(ext) + "$")
found = [p for p in glob.glob("/config/xwechat_files/*/msg/file/*/*") if same.match(os.path.basename(p)) and os.path.isfile(p)]
if found:
    sys.stdout.write(max(found, key=os.path.getmtime))
"""


def wechat_received_file(desktop, file_name):
    """The newest copy WeChat downloaded of a received file named `file_name`, or None."""
    try:
        result = subprocess.run([desktop.docker, "exec", desktop.name, "python3", "-c", WECHAT_RECEIVED_FILE, file_name],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=INPUT_TIMEOUT, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.decode("utf-8", "replace") or None


def save_file_as(desktop, driver, window_id, node, entry, file_name, limit):
    """Read a private copy selected through the client’s 另存为 menu."""
    host = os.path.expanduser(str(entry.get("outgoingDirectory") or ""))
    inside = str(entry.get("containerOutgoingDirectory") or "").rstrip("/")
    if not host or not os.path.isabs(host) or not inside.startswith("/"):
        raise AdapterError("attachments_unconfigured")
    if not SAFE_FILE_NAME.fullmatch(file_name) or file_name in (".", ".."):
        raise AdapterError("invalid_filename")
    with tempfile.TemporaryDirectory(prefix="fetch-", dir=host) as directory:
        os.chmod(directory, 0o777)
        path = os.path.join(directory, file_name)
        target = "{}/{}/{}".format(inside, os.path.basename(directory), file_name)
        save_dialog(desktop, driver, window_id, node["bounds"], path, target)
        with open(path, "rb") as handle:
            return handle.read(limit + 1)


def save_dialog(desktop, driver, window_id, bounds, path, target):
    if desktop.call("/desktop").get("focus") != window_id:
        raise AdapterError("window_not_focused")
    before = set(dialog_windows(desktop))
    desktop.click(bounds, button="right")
    time.sleep(0.8)
    # Only this exact item is ever clicked; the same menu holds 撤回 and 删除.
    save_item = desktop.control(window_id, r'menu item "另存为(\.\.\.|…)?"')
    if not save_item:
        desktop.park_pointer(window_id)
        desktop.click({"x": bounds["x"] + bounds["w"] / 2, "y": 18, "w": 0, "h": 0})
        raise AdapterError("save_menu_missing")
    desktop.press(save_item)
    dialog = new_file_dialog(desktop, driver, window_id, before)
    field = None
    if driver == "wechat":
        field = wait_for(lambda: desktop.control(dialog, r'text "文件名'), 2, every=0.1)
        if not field:
            raise AdapterError("file_field_missing")
    type_into(desktop, target, field, replace=True)
    if desktop.call("/desktop").get("focus") != dialog:
        raise AdapterError("window_not_focused")
    desktop.key("Return")
    previous = -1
    for _ in range(120):
        time.sleep(0.5)
        if dialog in dialog_windows(desktop) and _ == 10:
            desktop.tool("window", action="close", window=dialog)
            raise AdapterError("file_not_saved")
        if os.path.isfile(path) and not os.path.islink(path):
            size = os.path.getsize(path)
            if size > 0 and size == previous:
                return
            previous = size
    raise AdapterError("file_not_saved")


PICTURE_TYPES = ((b"\xff\xd8\xff", "image/jpeg", "jpg"), (b"\x89PNG", "image/png", "png"), (b"GIF8", "image/gif", "gif"))


_connections = {}


def read_body(response, limit, deadline):
    """Up to `limit` + 1 bytes of the body, read in pieces so a server sending slowly cannot hold it past `deadline`."""
    data = bytearray()
    while len(data) <= limit:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("download_deadline")
        chunk = response.read1(min(64 * 1024, limit + 1 - len(data)))
        if not chunk:
            # Settles the response, which read1 leaves open, so the connection can be reused.
            response.read()
            break
        data += chunk
    return bytes(data)


def https_get(url, limit, timeout=10, deadline=None):
    """GET over a kept-alive HTTPS connection per host (pictures and avatars come in runs from a few hosts); returns
    the body when the status is 200 and it fits `limit`, else None, also once `deadline` (monotonic clock) passes."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return None
    for attempt in range(2):
        wait = timeout if deadline is None else min(timeout, deadline - time.monotonic())
        if wait <= 0:
            return None
        connection = _connections.get(parts.netloc)
        if connection is None:
            connection = _connections[parts.netloc] = http.client.HTTPSConnection(parts.netloc, timeout=wait)
        connection.timeout = wait
        if connection.sock is not None:
            connection.sock.settimeout(wait)
        try:
            connection.request("GET", (parts.path or "/") + ("?" + parts.query if parts.query else ""))
            response = connection.getresponse()
            data = read_body(response, limit, deadline) if response.status == 200 else None
            if data is None or len(data) > limit:
                connection.close()
                _connections.pop(parts.netloc, None)
                location = response.getheader("Location") or ""
                if response.status in (301, 302) and location.startswith("https://"):
                    return https_get(location, limit, timeout, deadline)
                return None
            return data
        except (http.client.HTTPException, OSError):
            connection.close()
            _connections.pop(parts.netloc, None)
    return None


WECHAT_AVATAR_URL = re.compile(r"^https://wx\.qlogo\.cn/")
WECHAT_STICKER_URL = re.compile(r"^http://[a-z0-9-]+\.tc\.qq\.com/")
QQ_AVATAR_URLS = {"group": "https://p.qlogo.cn/gh/{0}/{0}/100", "direct": "https://q.qlogo.cn/headimg_dl?dst_uin={0}&spec=100"}
MAX_SENDER_AVATAR_BATCH = 100_000


def qq_avatar(kind, number):
    """A QQ account's or group's public profile picture from QQ's own avatar service, or None."""
    if not re.match(r"^[1-9][0-9]{4,11}$", str(number or "")):
        return None
    data = https_get(QQ_AVATAR_URLS[kind].format(number), 64 * 1024, timeout=5)
    return data if data and data[:3] in (b"\xff\xd8\xff", b"\x89PN") else None


def qq_store_feed(desktop, state, account, after, limit, names):
    """QQ's own database read through qq_store.py's "recent" op: every chat's messages after the cursor, and the chat
    for each of `names`. None when the database cannot be read; the scan then reads previews only."""
    try:
        for _ in range(2):
            if not state.get("qqKey"):
                found = desktop.store({"op": "key"})
                if not found.get("key"):
                    raise AdapterError(found.get("error") or "key_not_found")
                state["qqKey"] = found["key"]
            masks = int(time.time() * 1000) - state.get("masksAt", 0) > MASK_REFRESH_MS
            result = desktop.store({"op": "recent", "key": state["qqKey"], "self": account, "after": after,
                                    "limit": limit, "names": names, "masks": masks})
            if result.get("error") != "key_rejected":
                if result.get("error"):
                    raise AdapterError(result["error"])
                if isinstance(result.get("muted"), dict):
                    state["masksAt"] = int(time.time() * 1000)
                return result
            state.pop("qqKey", None)
        raise AdapterError("key_rejected")
    except AdapterError as error:
        print("qq_store_failed {}".format(error), file=sys.stderr)
        return None


def wechat_store_feed(desktop, state, after, limit, names):
    """WeChat's own databases read through wechat_store.py's "recent" op, with the database keys found in the
    client's memory once and kept until they stop opening the databases. None when the databases cannot be read; the
    scan then reads previews only."""
    try:
        for _ in range(2):
            if not state.get("wechatKeys"):
                found = desktop.store({"op": "keys"}, WECHAT_STORE)
                if not found.get("keys"):
                    raise AdapterError(found.get("error") or "key_not_found")
                state["wechatKeys"] = found["keys"]
            result = desktop.store({"op": "recent", "keys": state["wechatKeys"], "after": after, "limit": limit,
                                    "names": names}, WECHAT_STORE)
            if result.get("error") != "key_rejected":
                if result.get("error"):
                    raise AdapterError(result["error"])
                return result
            state.pop("wechatKeys", None)
        raise AdapterError("key_rejected")
    except AdapterError as error:
        print("wechat_store_failed {}".format(error), file=sys.stderr)
        return None


def feed_events(driver, feed, owner, state, rows_by_name, now):
    """The event for each message of a store feed in a chat the client names, oldest first. A message this adapter
    sent itself is left out. Photos stay in the client's cache (and on QQ's media server), fetched on request;
    attach_stickers adds each sticker to its message."""
    prefix = APPS[driver]["prefix"]
    events = []
    for item in feed["messages"]:
        chat = item["chat"]
        if not chat or not chat["name"] or not (item["text"] or item["pictures"]):
            continue
        conversation = "{}-{}".format(prefix, chat["id"])
        own = item["own"]
        if own and own_echo(state, conversation, [item["text"]], now):
            continue
        row = rows_by_name.get(chat["name"])
        known = state["conversations"].get(conversation) or {}
        folded = (state.get("folders") or {}).get(conversation)
        if folded is None:
            folded = row["placement"] == "folded" if row else bool(known.get("folder"))
        state["conversations"][conversation] = {"name": chat["name"], "folder": folded, "at": now}
        group = chat["kind"] == "group"
        message = {
            "externalId": "{}:m{}".format(conversation, item["id"]),
            "conversationExternalId": conversation,
            "conversationTitle": chat["name"][:200],
            "senderName": (item["name"] or (owner if own else None) or ("" if group else chat["name"]) or "群成员")[:200],
            "occurredAt": iso(item["time"] * 1000),
            "observedAt": iso(now),
            "body": (item["text"] or "[图片]")[:MAX_BODY],
            "conversationType": "group" if group else "direct",
            "trigger": ("mention" if item["mentioned"] and not own else "background") if group else "direct",
            "placement": "folded" if folded else (row["placement"] if row else "unknown"),
        }
        if item["uin"] and item["uin"] != "0":
            message["senderId"] = sender_id(driver, item["uin"])
        if item["reply"]:
            message["reply"] = {"sourceText": item["reply"][:4000], "sourceTextTruncated": len(item["reply"]) > 4000,
                                "sourceExpired": False}
        # A notice is a grey line even when the account caused it (its own pat or recall).
        if item["notice"]:
            message.update({"presentation": "system", "isSelf": False})
            message.pop("senderId", None)
        elif own:
            message["isSelf"] = True
        events.append(message)
    return events


def feed_cursor(previous, items):
    """The (time, ids at that time) cursor past `items`, carried over from `previous` when nothing is newer."""
    if not items:
        return previous
    last = max(item["time"] for item in items)
    earlier = previous[1] if previous and previous[0] == last else []
    # The cursor lives in the runtime's bounded source cursor, so it keeps a bounded number of ids of the last second.
    return [last, sorted(set(earlier) | {item["id"] for item in items if item["time"] == last})[-50:]]


def sender_id(driver, user):
    """The sender id of a client's user name; WeChat's enterprise and chat room names hold an "@", outside the id
    alphabet, and never a ":", so it stands in for the "@"."""
    return "{}-{}".format(driver, user.replace("@", ":"))


def sender_user(sender, prefix):
    return sender[len(prefix):].replace(":", "@")


def sent_senders(avatars, now):
    return {item["senderId"]: now for item in avatars}


def sender_pictures(driver, desktop, state, messages, now, started):
    """Profile pictures for the senders of `messages` not refreshed within a week, a few per scan and only while the
    scan has time left: QQ's from its avatar service, WeChat's from its own databases. A sender is refreshed once the
    scan that carried its picture is committed (see the cursor's "sa"), so a rejected upload is tried again."""
    refreshed = state.setdefault("senders", {})
    prefix = driver + "-"
    due = [sender for sender in dict.fromkeys(m["senderId"] for m in messages if m.get("senderId"))
           if sender.startswith(prefix) and now - refreshed.get(sender, 0) >= AVATAR_REFRESH_MS][:10]
    pictures = wechat_avatars(desktop, state, [sender_user(sender, prefix) for sender in due]) if driver == "wechat" and due else {}
    out, size = [], 0
    for sender in due:
        if time.monotonic() - started > 45:
            break
        data = qq_avatar("direct", sender_user(sender, prefix)) if driver == "qq" else pictures.get(sender_user(sender, prefix))
        if data is None and driver == "wechat":
            refreshed[sender] = now
        if data is None or size + len(data) > MAX_SENDER_AVATAR_BATCH:
            continue
        size += len(data)
        out.append({"senderId": sender, "avatarBase64": base64.b64encode(data).decode("ascii")})
    return out


def wechat_avatars(desktop, state, users):
    """Each user's (or group's) profile picture as image bytes: WeChat's own copy in its database, else the picture
    on WeChat's CDN at the address the database gives."""
    if not users or not state.get("wechatKeys"):
        return {}
    try:
        result = desktop.store({"op": "avatars", "keys": state["wechatKeys"], "users": users}, WECHAT_STORE)
    except AdapterError:
        return {}
    pictures = {}
    for user, entry in (result.get("avatars") or {}).items():
        if not isinstance(entry, dict):
            continue
        if entry.get("data"):
            data = base64.b64decode(entry["data"])
        else:
            url = re.sub(r"^http://", "https://", str(entry.get("url") or ""))
            data = https_get(url, 64 * 1024, timeout=5) if WECHAT_AVATAR_URL.match(url) else None
        if data and data[:3] in (b"\xff\xd8\xff", b"\x89PN"):
            pictures[user] = data
    return pictures


def stage_cached_picture(desktop, request, picture):
    """Stages a picture file from the client's cache as it is (original format, animation kept)."""
    if picture["size"] > int(request.get("maxMediaBytes") or 0):
        raise AdapterError("media_too_large")
    data = desktop.read_file(picture["path"])
    for magic, mime_type, extension in PICTURE_TYPES:
        if data.startswith(magic):
            return stage_media(request, data, "{}.{}".format(picture["md5"], extension), mime_type)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return stage_media(request, data, picture["md5"] + ".webp", "image/webp")
    raise AdapterError("media_type_unknown")


RKEY_REFRESH_MS = 20 * 60 * 1000


def qq_download(desktop, state, picture, budget, deadline=None):
    """A QQ picture's bytes downloaded from QQ's media server with a download key the client holds, checked against its
    MD5, or None, also once `deadline` passes. The keys expire, so they are read again from the client when none works."""
    if not picture.get("url", "").startswith("https://") or budget <= 0:
        return None
    now = int(time.time() * 1000)
    for attempt in range(2):
        if deadline is not None and time.monotonic() >= deadline:
            return None
        cached = state.get("qqRkeys") or {}
        if attempt or now - cached.get("at", 0) > RKEY_REFRESH_MS:
            try:
                cached = {"keys": desktop.store({"op": "rkeys"}).get("rkeys") or [], "at": now}
            except AdapterError:
                return None
            state["qqRkeys"] = cached
        # The key that worked last for this kind of chat (group and direct pictures take different keys) goes first.
        app = (re.search(r"appid=(\d+)", picture["url"]) or [None, ""])[1]
        good = (cached.get("good") or {}).get(app)
        for key in ([good] if good in cached.get("keys", []) else []) + [k for k in cached.get("keys", []) if k != good]:
            data = https_get(picture["url"] + "&rkey=" + key, budget, timeout=15, deadline=deadline)
            if data and hashlib.md5(data).hexdigest() == picture["md5"]:
                cached.setdefault("good", {})[app] = key
                state["qqRkeys"] = cached
                return data
    return None


def picture_cache(profile):
    """The folder where this node keeps QQ pictures it downloaded, by MD5."""
    folder = "{}.{}.pictures".format(STATE_BASE, profile)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    return folder


def kept_picture(state, md5):
    path = os.path.join(picture_cache(state["profile"]), md5)
    return path if os.path.isfile(path) else None


def keep_picture(state, md5, data):
    folder = picture_cache(state["profile"])
    descriptor, partial = tempfile.mkstemp(dir=folder, suffix=".part")
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.replace(partial, os.path.join(folder, md5))


def prune_pictures(profile):
    """Removes the oldest kept pictures once the folder holds more than PICTURE_CACHE_BYTES."""
    entries = [(e.stat().st_mtime, e.stat().st_size, e.path) for e in os.scandir(picture_cache(profile)) if e.is_file()]
    total = sum(size for _, size, _ in entries)
    for _, size, path in sorted(entries):
        if total <= PICTURE_CACHE_BYTES * 0.9:
            break
        try:
            os.unlink(path)
        except OSError:
            pass
        total -= size


def prefetch_pictures(desktop, state, items, now, started):
    """Downloads the pictures of recent feed messages to this node, newest first and for a few seconds per scan, so a
    later fetch reads them here; backlog pictures are left to the fetch itself."""
    fetched, deadline = 0, started + PREFETCH_WINDOW_S
    for item in sorted(items, key=lambda entry: -entry["time"]):
        if time.monotonic() > deadline or now - item["time"] * 1000 > PREFETCH_RECENT_MS:
            break
        picture = item["pictures"][-1] if item["pictures"] and not item["notice"] else {}
        md5 = picture.get("md5") or ""
        if not re.match(r"^[0-9a-f]{32}$", md5) or kept_picture(state, md5):
            continue
        data = qq_download(desktop, state, picture, MAX_PREFETCH_BYTES, deadline)
        if data:
            keep_picture(state, md5, data)
            fetched += 1
    if fetched:
        prune_pictures(state["profile"])


def wechat_download(picture, limit, deadline):
    """A WeChat sticker's bytes from its address on WeChat's CDN, checked against its MD5, or None, also once
    `deadline` passes."""
    url = picture.get("url") or ""
    wait = min(15, deadline - time.monotonic())
    if not WECHAT_STICKER_URL.match(url) or wait <= 0:
        return None
    parts = urllib.parse.urlsplit(url)
    connection = http.client.HTTPConnection(parts.netloc, timeout=wait)
    try:
        connection.request("GET", parts.path + ("?" + parts.query if parts.query else ""))
        response = connection.getresponse()
        data = read_body(response, limit, deadline) if response.status == 200 else b""
    except (http.client.HTTPException, OSError):
        return None
    finally:
        connection.close()
    return data if 0 < len(data) <= limit and hashlib.md5(data).hexdigest() == picture["md5"] else None


def wechat_sticker(state, request, picture, deadline):
    """A WeChat sticker staged from this node's copy or downloaded from the CDN, or None."""
    md5, limit = picture["md5"], int(request.get("maxMediaBytes") or 0)
    kept = kept_picture(state, md5)
    if kept:
        if os.path.getsize(kept) > limit:
            raise AdapterError("media_too_large")
        with open(kept, "rb") as handle:
            return stage_qq_bytes(request, handle.read(), md5)
    data = wechat_download(picture, limit, deadline)
    if not data:
        return None
    keep_picture(state, md5, data)
    return stage_qq_bytes(request, data, md5)


def attach_stickers(driver, desktop, state, request, items, messages, started):
    """Adds each sticker of the feed `items` to its event in `messages`, taken from this node's copy, the client's
    cache or the sticker's server, while the scan has time and media budget; the others stay fetchable on request."""
    by_id = {item["id"]: item for item in items}
    budget, added, deadline = int(request.get("maxMediaBytes") or 0), False, started + STICKER_WINDOW_S
    for message in messages:
        item = by_id.get(message["externalId"].rpartition(":m")[2])
        picture = next((p for p in reversed(item["pictures"]) if p.get("sticker")), None) if item else None
        if not picture or not re.match(r"^[0-9a-f]{32}$", picture.get("md5") or "") or item["notice"]:
            continue
        if time.monotonic() > deadline or budget <= 0:
            break
        limited = dict(request, maxMediaBytes=min(budget, MAX_STICKER_BYTES))
        try:
            staged = qq_picture_without_opening(desktop, state, limited, picture, deadline) if driver == "qq" \
                else wechat_sticker(state, limited, picture, deadline)
        except (AdapterError, OSError):
            continue
        if staged:
            budget -= staged["sizeBytes"]
            message["attachments"] = [dict(staged, presentation="sticker")]
            added = True
    if added:
        prune_pictures(state["profile"])


def stage_qq_bytes(request, data, md5):
    for magic, mime_type, extension in PICTURE_TYPES:
        if data.startswith(magic):
            return stage_media(request, data, "{}.{}".format(md5, extension), mime_type)
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return stage_media(request, data, md5 + ".webp", "image/webp")
    raise AdapterError("media_type_unknown")


def qq_picture_without_opening(desktop, state, request, picture, deadline=None):
    """A QQ picture staged from the client's cache or downloaded with the client's key before `deadline`, or None."""
    md5 = picture.get("md5") or ""
    if not re.match(r"^[0-9a-f]{32}$", md5):
        return None
    kept = kept_picture(state, md5)
    if kept:
        if os.path.getsize(kept) > int(request.get("maxMediaBytes") or 0):
            raise AdapterError("media_too_large")
        with open(kept, "rb") as handle:
            return stage_qq_bytes(request, handle.read(), md5)
    try:
        cached = desktop.store({"op": "locate", "md5": md5})
    except AdapterError:
        cached = {}
    if cached.get("path") and (cached.get("original") or not picture.get("sticker")):
        return stage_cached_picture(desktop, request, dict(cached, md5=md5))
    data = qq_download(desktop, state, picture, int(request.get("maxMediaBytes") or 0), deadline)
    if not data:
        return None
    keep_picture(state, md5, data)
    return stage_qq_bytes(request, data, md5)


def capture_picture(desktop, driver, window_id, tree, target, request, md5=None):
    """Opens the chat `target` and stages its last picture: on QQ the file the client downloads for the picture with
    `md5` once the chat shows it, otherwise the last on-screen image or sticker cut from a screenshot."""
    tree = open_conversation(desktop, driver, window_id, tree, target["name"], bool(target.get("folder")))
    desktop.park_pointer(window_id)
    if md5:
        def located():
            found = desktop.store({"op": "locate", "md5": md5})
            return found if found.get("path") else None
        try:
            picture = wait_for(located, QQ_LOAD_WAIT_S, every=0.5)
            if picture:
                return stage_cached_picture(desktop, request, dict(picture, md5=md5))
        except AdapterError as error:
            print("qq_store_failed {}".format(error), file=sys.stderr)
    for _ in range(4):
        time.sleep(1)
        nodes = media_nodes(driver, desktop.tree(window_id), "image", "")
        data = crop_window(desktop, window_id, nodes[-1]["bounds"]) if nodes else b""
        if len(data) > BLANK_PICTURE_BYTES:
            return stage_media(request, data, "image.png", "image/png")
    raise AdapterError("media_not_visible" if not nodes else "media_not_loaded")


def fetch_voice(desktop, request, state, target):
    conversation = request["conversationExternalId"]
    listed = re.fullmatch(re.escape(conversation) + r":m([0-9]+)", str(request.get("messageExternalId") or ""))
    if not listed or not int(listed.group(1)):
        raise AdapterError("invalid_fetch")
    limit = int(request["maxMediaBytes"])
    source = {"op": "message_voice", "id": listed.group(1), "name": target["name"], "limit": limit}
    if request["driver"] == "qq":
        result = desktop.store(dict(source, key=state.get("qqKey") or ""))
    else:
        result = desktop.store(dict(source, keys=state.get("wechatKeys") or {}), WECHAT_STORE)
    if not result.get("audio"):
        raise AdapterError("media_not_on_node")
    data = bytes.fromhex(result["audio"])
    if not data.startswith((b"\x02#!SILK_V3", b"#!SILK_V3")):
        raise AdapterError("media_type_unknown")
    try:
        pcm = subprocess.run([desktop.docker, "exec", "-i", desktop.name, "node", "/opt/mc-input/voice.mjs",
                              str(limit - 44)], input=data, capture_output=True, timeout=20, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise AdapterError("voice_decode_failed")
    recording = io.BytesIO()
    with wave.open(recording, "wb") as audio:
        audio.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
        audio.writeframes(pcm)
    return stage_media(request, recording.getvalue(), "voice-{}.wav".format(listed.group(1)), "audio/wav")


def fetch(request, config):
    """Stage a recording by message ID without opening the chat, or retrieve an image or named file."""
    driver, kind = request.get("driver"), request.get("kind")
    file_name = request.get("fileName") if isinstance(request.get("fileName"), str) else ""
    if driver not in APPS or kind not in ("image", "file", "voice") or (kind == "file" and not SAFE_FILE_NAME.match(file_name)):
        return {"ok": False, "error": "invalid_fetch"}
    try:
        desktop, entry = container(config, request.get("profile"))
        state = load_state(request.get("profile"))
        target = state["conversations"].get(request.get("conversationExternalId"))
        if not target:
            return {"ok": False, "error": "conversation_unknown"}
        check_account(desktop, driver, request)
        if kind == "voice":
            return {"ok": True, "attachment": fetch_voice(desktop, request, state, target)}
        if kind == "image":
            picture = {}
            listed = re.search(r":m(\d+)$", str(request.get("messageExternalId") or ""))
            if driver == "qq" and listed:
                # The message is known exactly: its picture from the cache or QQ's media server, no chat opened.
                try:
                    found = desktop.store({"op": "message_picture", "key": state.get("qqKey") or "",
                                           "id": listed.group(1), "self": request.get("account") or ""})
                except AdapterError:
                    found = {}
                staged = qq_picture_without_opening(desktop, state, request, found) if found.get("md5") else None
                save_state(state)
                if staged:
                    return {"ok": True, "attachment": staged}
                if found.get("sticker"):
                    return {"ok": False, "error": "media_not_on_node"}
                picture = {"md5": found.get("md5")} if found.get("md5") else {}
            if driver == "wechat" and listed and state.get("wechatKeys"):
                # WeChat keeps every received picture's thumbnail, and the original once downloaded, on disk.
                try:
                    picture = desktop.store({"op": "message_picture", "keys": state["wechatKeys"], "id": listed.group(1)},
                                            WECHAT_STORE)
                except AdapterError:
                    picture = {}
            if picture.get("path"):
                return {"ok": True, "attachment": stage_cached_picture(desktop, request, picture)}
        else:
            downloaded = wechat_received_file(desktop, file_name) if driver == "wechat" else None
            if downloaded:
                return {"ok": True, "attachment": stage_media(request, desktop.read_file(downloaded), file_name,
                                                              "application/octet-stream")}
        if request.get("open") is False:
            return {"ok": False, "error": "media_not_on_node"}
        window_id, tree = open_client(desktop, driver, target["name"])
        desktop.activate(window_id)
        if kind == "image":
            return {"ok": True, "attachment": capture_picture(desktop, driver, window_id, tree, target, request,
                                                              picture.get("md5"))}
        tree = open_conversation(desktop, driver, window_id, tree, target["name"], bool(target.get("folder")))
        desktop.park_pointer(window_id)
        time.sleep(0.5)
        nodes = media_nodes(driver, desktop.tree(window_id), kind, file_name)
        if not nodes:
            return {"ok": False, "error": "media_not_visible"}
        data = save_file_as(desktop, driver, window_id, nodes[-1], entry, file_name, int(request["maxMediaBytes"]))
        return {"ok": True, "attachment": stage_media(request, data, file_name, "application/octet-stream")}
    except AdapterError as error:
        return {"ok": False, "error": str(error)}
    except OSError:
        return {"ok": False, "error": "media_staging_failed"}


def group_space(request, config):
    from qq_space import GroupSpace
    if request.get("driver") != "qq":
        return {"ok": False, "error": "group_space_unavailable"}
    try:
        desktop, entry = container(config, request.get("profile"))
        if request.get("releaseWindow"):
            window = request["releaseWindow"]
            if GroupSpace.minimized(desktop, window):
                desktop.tool("window", action="close", window=window)
            return {"ok": True}
        target = load_state(request["profile"])["conversations"].get(request.get("conversationExternalId"))
        if not target:
            raise AdapterError("conversation_unknown")
        check_account(desktop, "qq", request)
        name = target["name"]
        window_id, tree = None, None
        session = request.get("session")
        if session and not GroupSpace.minimized(desktop, session["window"]):
            request.pop("session")
        if not request.get("session"):
            window_id, tree = open_client(desktop, "qq", name)
            desktop.activate(window_id)
            tree = open_conversation(desktop, "qq", window_id, tree, name, bool(target.get("folder")))
            if chat_input("qq", tree, name)[0] is None:
                raise AdapterError("group_space_changed")
        with GroupSpace(desktop, name, window_id, tree) as space:
            result = space.read(request)
            if not request.get("download"):
                return result
            node, file_name = result
            data = save_file_as(desktop, "qq", space.window, node, entry, file_name, int(request["maxMediaBytes"]))
            return {"ok": True, "attachment": stage_media(request, data, file_name, "application/octet-stream")}
    except AdapterError as error:
        return {"ok": False, "error": str(error)}
    except OSError:
        return {"ok": False, "error": "group_space_unavailable"}


def handle(request):
    operation = request.get("op") if isinstance(request, dict) else None
    try:
        config = load_config()
    except AdapterError as error:
        if operation in ("send", "pat", "recall"):
            return {"ok": False, "dispatched": False, "error": str(error)}
        return {"ok": False, "sourceReadStatus": "failed", "error": str(error)}
    if operation == "send":
        return send(request, config)
    if operation == "pat":
        return pat(request, config)
    if operation == "recall":
        return recall(request, config)
    if operation == "fetch":
        return fetch(request, config)
    if operation == "group_space":
        return group_space(request, config)
    if operation != "scan":
        return {"ok": False, "error": "operation_unsupported"}
    try:
        return scan(request, config)
    except AdapterError as error:
        print(str(error), file=sys.stderr)
        return {"ok": False, "sourceReadStatus": "failed", "error": str(error)}


def main():
    network.install()
    request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    sys.stdout.write(json.dumps(handle(request), ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
