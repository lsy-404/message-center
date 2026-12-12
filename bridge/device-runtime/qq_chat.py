"""Read the active QQ chat through AT-SPI inside its desktop session."""

import json
import sys

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi


def children(node):
    for index in range(node.get_child_count()):
        child = node.get_child_at_index(index)
        if child is not None:
            yield child


def showing(node, roles, *states):
    match = Atspi.CollectionMatchType
    required = Atspi.StateSet.new([Atspi.StateType.SHOWING, *states])
    rule = Atspi.MatchRule.new(required, match.ALL, {}, match.ALL, roles, match.ANY, [], match.ALL, False)
    return Atspi.Collection.get_matches(node, rule, Atspi.CollectionSortOrder.CANONICAL, 0, True)


def bounds(node):
    rect = Atspi.Component.get_extents(node, Atspi.CoordType.SCREEN)
    return {"x": rect.x, "y": rect.y, "w": rect.width, "h": rect.height}


def leaf(node):
    name = node.get_name()
    if not name and "Text" in node.get_interfaces():
        name = Atspi.Text.get_text(node, 0, -1)
    return {"role": node.get_role_name(), "name": name}


def snapshot(pid):
    role, state = Atspi.Role, Atspi.StateType
    windows = [window for app in children(Atspi.get_desktop(0))
               if app.get_process_id() == pid and app.get_name().lower() == "qq"
               for window in children(app) if window.get_role() == role.FRAME and
               window.get_state_set().contains(state.ACTIVE)]
    if len(windows) != 1:
        return {}
    window = windows[0]
    fields = showing(window, [role.SECTION], state.EDITABLE)
    if len(fields) != 1 or not fields[0].get_name():
        return {}
    field = fields[0]
    controls = showing(window, [role.EMBEDDED, role.PUSH_BUTTON])
    lists = [n for n in controls if n.get_role() == role.EMBEDDED and n.get_name() == "消息列表"]
    buttons = [n for n in controls if n.get_role() == role.PUSH_BUTTON and n.get_name() == "发送"]
    if len(lists) != 1 or len(buttons) != 1:
        return {}
    editor = dict(leaf(field), bounds=bounds(field), states={
        "editable": True, "focused": field.get_state_set().contains(state.FOCUSED),
    })
    # The empty editor still contains a newline. Rich content needs full draft handling.
    parts = list(children(field))
    if any(n.get_role() != role.STATIC for n in parts):
        return {}
    editor["children"] = [leaf(n) for n in parts]
    content = Atspi.Text.get_text(field, 0, -1)
    if "\ufffc" in content or content.strip() != "".join(n["name"] for n in editor["children"]).strip():
        return {}
    messages = [leaf(n) for n in showing(lists[0], [role.STATIC, role.IMAGE])]
    return {"children": [editor, dict(leaf(buttons[0]), bounds=bounds(buttons[0])),
                         dict(leaf(lists[0]), children=messages)]}


if __name__ == "__main__":
    print(json.dumps(snapshot(int(sys.argv[1])), ensure_ascii=False))
