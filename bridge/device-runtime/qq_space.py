"""Browse the signed-in QQ client's 群文件 window without persisting directory contents."""

import contextlib
import hashlib
import re
import time

from desktop_tree import AdapterError, control_in, find, text_of, walk


FOLDER = re.compile(r"^\d+\s*个文件$")
SIZE = re.compile(r"^([\d.]+)\s*([KMGT]?)B$", re.I)
PAGE_SCROLLS = 3
MAX_NOTCHES = 1200


def label(node):
    return " ".join(text_of(node).split())


def row_id(item):
    return tuple(item[key] for key in ("name", "detail", "at", "sender"))


def anchor(item):
    # A matching boundary avoids replaying every previous screen and detects a reordered directory.
    return hashlib.sha256("\0".join(row_id(item)).encode("utf-8")).hexdigest()[:20]


def entries(tree, limit):
    width = tree["bounds"]["w"]
    for node in walk(tree):
        rect = node.get("bounds") or {}
        if node.get("role") != "section" or rect.get("h") != 60 or rect.get("w", 0) < width * 0.8:
            continue
        parts = [text_of(n) for n in walk(node) if n.get("role") == "static" and text_of(n)]
        if len(parts) < 4:
            continue
        name, detail = parts[:2]
        detail = " ".join(detail.split())
        folder = bool(FOLDER.fullmatch(detail))
        size = SIZE.fullmatch(detail)
        if not folder and not size:
            continue
        amount = float(size[1]) * 1024 ** " KMGT".index(size[2].upper() or " ") if size else 0
        safe = re.fullmatch(r"[^/\\\x00-\x1f]{1,200}", name) and name not in (".", "..")
        item = {"name": name, "folder": folder, "detail": detail, "at": parts[-2], "sender": parts[-1],
                "canDownload": bool(safe and size and 0 < amount <= limit)}
        if len(parts) > 4:
            item["downloads"] = parts[2]
        yield item, node


class GroupSpace:
    def __init__(self, desktop, name, main, tree):
        self.desktop = desktop
        self.name = name
        self.main = main
        self.main_tree = tree
        self.window = None
        self.heading = "群文件 - " + name
        self.deadline = time.monotonic() + 34

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.window is not None:
            with contextlib.suppress(AdapterError):
                tree = self.desktop.tree(self.window)
                close = control_in(tree, r'button "关闭"')
                if text_of(tree) == "群文件" and close:
                    self.desktop.direct_press(self.window, close)

    @staticmethod
    def minimized(desktop, window):
        return any(w.get("id") == window and w.get("app_id") == "QQ" and w.get("title") == "群文件"
                   and w.get("minimized") for w in desktop.windows())

    def preserve(self):
        button = control_in(self.current(), r'button "最小化"')
        if not button:
            return None
        self.desktop.direct_press(self.window, button)
        self.wait(lambda: self.minimized(self.desktop, self.window), 2)
        key, self.window = self.window, None
        return key

    def resume(self, window, folder, query):
        self.desktop.call("/window/{}/restore".format(window), "POST")
        self.window = window
        if folder:
            self.heading = folder
        self.desktop.tool("look", window=window)
        self.wait(lambda: self.desktop.call("/desktop").get("focus") == window, 2)
        tree = self.current()
        entry = self.search_field(tree)
        if ((entry or {}).get("text") or "") != query:
            raise AdapterError("group_space_changed")
        return tree

    def wait(self, check, seconds=5):
        end = min(self.deadline, time.monotonic() + seconds)
        while time.monotonic() < end:
            time.sleep(0.1)
            value = check()
            if value:
                return value
        raise AdapterError("group_space_timeout")

    def at_heading(self, tree):
        top = tree["bounds"]["y"]
        return find(tree, lambda n: n.get("role") == "static" and text_of(n) == self.heading
                    and 40 < (n.get("bounds") or {}).get("y", 0) - top < 90)

    def current(self):
        if time.monotonic() > self.deadline:
            raise AdapterError("group_space_timeout")
        if self.desktop.call("/desktop").get("focus") != self.window:
            raise AdapterError("group_space_changed")
        tree = self.desktop.tree(self.window)
        if text_of(tree) != "群文件" or not self.at_heading(tree):
            raise AdapterError("group_space_changed")
        return tree

    def open(self):
        app = control_in(self.main_tree, r'button "群应用"')
        if not app:
            raise AdapterError("group_space_unavailable")
        before = {int(w["id"]) for w in self.desktop.windows() if w.get("mapped")}
        self.desktop.direct_press(self.main, app)
        files = self.wait(lambda: control_in(self.desktop.tree(self.main), r'menu item "群文件"'))
        self.desktop.direct_press(self.main, files)

        def opened():
            env = self.desktop.call("/desktop")
            window = next((w for w in env.get("windows", []) if w["id"] == env.get("focus")
                           and w.get("app_id") == "QQ" and w.get("mapped") and int(w["id"]) not in before), None)
            if not window:
                return None
            key = int(window["id"])
            tree = self.desktop.tree(key)
            if text_of(tree) != "群文件":
                return None
            self.window = key
            if self.at_heading(tree) and self.loaded(tree):
                return tree
        return self.wait(opened, 8)

    @staticmethod
    def loaded(tree):
        return find(tree, lambda n: n.get("role") == "static" and
                    (re.fullmatch(r"共\s*\d+\s*个文件", label(n)) or
                     any(s in text_of(n) for s in ("暂无文件", "没有文件", "暂无相关", "未找到", "暂无搜索结果", "个文件")))) or \
            any(n.get("role") == "static" and SIZE.fullmatch(label(n)) for n in walk(tree))

    @staticmethod
    def search_field(tree):
        return find(tree, lambda n: n.get("role") == "entry" and n.get("bounds")
                    and n["bounds"]["y"] < tree["bounds"]["y"] + 40)

    def search(self, tree, query):
        entry = self.search_field(tree)
        if not entry:
            raise AdapterError("group_space_unavailable")
        self.desktop.direct_press(self.window, entry)
        self.desktop.key("ctrl+a")
        self.desktop.write(query)
        entry = self.search_field(self.current())
        if not entry or entry.get("text") != query or not entry.get("states", {}).get("focused"):
            raise AdapterError("group_space_changed")
        self.desktop.key("Return")

        def found():
            current = self.current()
            if find(current, lambda n: n.get("role") == "static" and text_of(n) == "返回") and self.loaded(current):
                return current
        return self.wait(found)

    def scroll(self, times):
        if not times:
            return self.current()
        rect = self.bounds
        x, y = rect["x"] + rect["w"] // 2, rect["y"] + rect["h"] // 2
        if self.desktop.call("/desktop").get("focus") != self.window:
            raise AdapterError("group_space_changed")
        self.desktop.xdotool("mousemove", str(x), str(y), "click", "--repeat", str(abs(times)),
                             "--delay", "42", "4" if times < 0 else "5",
                             "mousemove", str(x), str(rect["y"] + 14))
        time.sleep(0.34)
        for _ in range(3):
            tree = self.current()
            positions = [node["bounds"]["y"] for _, node in entries(tree, 0)]
            if all(b - a >= 55 for a, b in zip(positions, positions[1:])):
                return tree
            time.sleep(0.1)
        raise AdapterError("group_space_changed")

    def seek(self, notches, after, limit):
        # QQ fetches the next block only after the wheel stops near the end of the current one.
        remaining = max(0, notches - 3)
        while remaining > 5:
            self.scroll(5)
            remaining -= 5
        tree = self.scroll(remaining)
        previous = None
        stalled = False
        for _ in range(14):
            keys = [anchor(item) for item, _ in entries(tree, limit)]
            if after in keys:
                return tree
            if stalled and keys == previous:
                break
            stalled = keys == previous
            previous = keys
            tree = self.scroll(2)
        raise AdapterError("group_space_changed")

    def open_folder(self, tree, folder, limit):
        for _ in range(24):
            rows = list(entries(tree, limit))
            for item, node in rows:
                if item["folder"] and item["name"] == folder:
                    rect = node["bounds"]
                    self.desktop.direct_press(self.window, {"bounds": dict(rect, x=rect["x"] + 30, w=40)}, 2)
                    self.heading = folder

                    def opened():
                        current = self.desktop.tree(self.window)
                        if self.at_heading(current) and self.loaded(current):
                            return current
                    return self.wait(opened)
            if not rows or not rows[-1][0]["folder"]:
                break
            tree = self.scroll(2)
        raise AdapterError("group_space_changed")

    def read(self, request):
        query, folder = request.get("q") or "", request.get("folder") or ""
        cursor, target = request.get("cursor") or "", request.get("download")
        limit = int(request["maxMediaBytes"])
        session = request.get("session")
        # Name search avoids replaying every scroll for a file from a later page.
        if target and cursor and not folder and not session and len(target["name"]) <= 100:
            query, cursor = target["name"], ""
        tree = self.resume(session["window"], folder, query) if session else self.open()
        self.bounds = tree["bounds"]
        labels = [label(n) for n in walk(tree) if n.get("role") == "static"]
        total = next((t for t in labels if re.fullmatch(r"共\s*\d+\s*个文件", t)), "")
        quota = next((t for t in labels if re.fullmatch(r"[\d.]+\s*[KMGT]?B\s*/\s*[\d.]+\s*[KMGT]?B", t)), "")
        if session:
            total, quota = session["total"], session["quota"]
        elif folder:
            tree = self.open_folder(tree, folder, limit)
        elif query:
            tree = self.search(tree, query)
        notches, after = 0, ""
        if cursor and not (session and target):
            match = re.fullmatch(r"([0-9]{1,4}):([a-f0-9]{20})", cursor)
            if not match or int(match[1]) > MAX_NOTCHES:
                raise AdapterError("group_space_changed")
            notches, after = int(match[1]), match[2]
            if not session:
                tree = self.seek(notches, after, limit)
        # A resumed download starts at the end of the requested page.
        step = -2 if session and target else 2
        expected = int(re.search(r"\d+", total)[0]) if total and not (cursor or query or folder or target) else None
        page, seen = [], set()
        previous = None
        more = None
        target_id = row_id(target) if target else None
        last_scroll = PAGE_SCROLLS + 1 if target else PAGE_SCROLLS
        for index in range(last_scroll + 1):
            rows = list(entries(tree, limit))
            if after:
                boundary = next((i for i, (item, _) in enumerate(rows) if anchor(item) == after), None)
                if boundary is None:
                    raise AdapterError("group_space_changed")
                seen.update(row_id(item) for item, _ in rows[:boundary + 1])
                after = ""
            current = [row_id(item) for item, _ in rows]
            if previous is not None and (current == previous or not set(previous).intersection(current)):
                time.sleep(0.2)
                tree = self.current()
                rows = list(entries(tree, limit))
                current = [row_id(item) for item, _ in rows]
                if current == previous and target_id not in current:
                    # QQ can append a batch below the viewport without changing the visible rows.
                    tree = self.scroll(step)
                    rows = list(entries(tree, limit))
                    current = [row_id(item) for item, _ in rows]
                    if current == previous:
                        break
                if not set(previous).intersection(current):
                    raise AdapterError("group_space_changed")
            if not rows:
                break
            previous = current
            for item, node in rows:
                identity = row_id(item)
                if identity in seen and not target:
                    continue
                seen.add(identity)
                if target_id == identity and not item["folder"]:
                    if not item["canDownload"]:
                        raise AdapterError("media_too_large")
                    if current.count(identity) > 1:
                        raise AdapterError("group_space_changed")
                    fresh = [(r, n) for r, n in entries(self.current(), limit) if row_id(r) == identity]
                    if len(fresh) != 1:
                        raise AdapterError("group_space_changed")
                    rect = fresh[0][1]["bounds"]
                    top = max(rect["y"] + 5, self.bounds["y"] + 142)
                    bottom = min(rect["y"] + 54, self.bounds["y"] + self.bounds["h"] - 60)
                    center = rect["y"] + rect["h"] // 2
                    if not top < center < bottom:
                        step = -1 if center <= top else 1
                        continue
                    area = {"x": rect["x"] + 90, "y": top, "w": 110, "h": bottom - top}
                    return {"bounds": area}, item["name"]
                page.append(item)
            if expected and len(page) == expected and not any(item["folder"] for item in page):
                break
            if index == last_scroll:
                if page and not target:
                    more = "{}:{}".format(notches, anchor(rows[-1][0]))
                break
            tree = self.scroll(step)
            notches += step
        if target:
            raise AdapterError("group_space_changed")
        result = {"ok": True, "items": page, "total": total, "quota": quota, "next": more}
        if request.get("keepWindow") and (more or any(item["canDownload"] for item in page)):
            window = self.preserve()
            if window:
                result["session"] = {"window": window, "total": total, "quota": quota}
        return result
