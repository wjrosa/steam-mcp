"""Minimal Valve KeyValues (text VDF) parser: enough for steamcmd app_info_print and app_build scripts."""
from __future__ import annotations


class VdfError(ValueError):
    pass


def _tokens(text: str):
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif c == "/" and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif c in "{}":
            yield c
            i += 1
        elif c == '"':
            out = []
            i += 1
            while i < n and text[i] != '"':
                if text[i] == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    out.append({"n": "\n", "t": "\t", "\\": "\\", '"': '"'}.get(nxt, "\\" + nxt))
                    i += 2
                else:
                    out.append(text[i])
                    i += 1
            i += 1
            yield ("s", "".join(out))
        elif c == "[":  # conditional like [$WIN32]: skip
            j = text.find("]", i)
            i = n if j < 0 else j + 1
        else:
            j = i
            while j < n and text[j] not in " \t\r\n{}\"":
                j += 1
            yield ("s", text[i:j])
            i = j


def loads(text: str) -> dict:
    """Parse KeyValues text into nested dicts. Keys are kept as written; duplicate keys keep the last value."""
    root: dict = {}
    stack = [root]
    key = None
    for tok in _tokens(text):
        if tok == "{":
            if key is None:
                raise VdfError("'{' without a key")
            child: dict = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        elif tok == "}":
            if len(stack) == 1:
                raise VdfError("unbalanced '}'")
            stack.pop()
            key = None
        else:
            if key is None:
                key = tok[1]
            else:
                stack[-1][key] = tok[1]
                key = None
    return root


def find_block(text: str, key: str) -> dict | None:
    """Parse the first top-level block `"key" { ... }` found anywhere in noisy output (e.g. steamcmd logs)."""
    needle = f'"{key}"'
    start = 0
    while True:
        i = text.find(needle, start)
        if i < 0:
            return None
        j = i + len(needle)
        while j < len(text) and text[j] in " \t\r\n":
            j += 1
        if j < len(text) and text[j] == "{":
            depth, k, in_str = 0, j, False
            while k < len(text):
                ch = text[k]
                if in_str:
                    if ch == "\\":
                        k += 1
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        return loads(text[i:k + 1]).get(key)
                k += 1
            return None
        start = j


def ci_get(d: dict, key: str, default=None):
    """Case-insensitive dict lookup (VDF keys are case-insensitive)."""
    if key in d:
        return d[key]
    lk = key.lower()
    for k, v in d.items():
        if k.lower() == lk:
            return v
    return default
