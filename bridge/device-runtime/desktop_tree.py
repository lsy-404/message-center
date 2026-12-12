import re


class AdapterError(Exception):
    pass


def walk(node):
    yield node
    for child in node.get("children") or []:
        yield from walk(child)


def text_of(node):
    return (node.get("name") or node.get("text") or "").strip()


def find(tree, predicate):
    return next((node for node in walk(tree) if predicate(node)), None)


def control_in(tree, pattern):
    """The first control in `tree` whose ``role "name"`` line matches `pattern`, as Pelorus `look` writes it."""
    for node in walk(tree):
        name = node.get("name")
        line = "{} \"{}\"".format(node.get("role"), name) if name else str(node.get("role"))
        if node.get("bounds") and re.match(pattern, line):
            return node
    return None
