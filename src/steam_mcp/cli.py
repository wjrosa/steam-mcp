"""steamctl: every steam-mcp tool from the command line, for scripts and scheduled jobs.

    steamctl list                                   # tools and their parameters
    steamctl players_current games='["edda","dragona"]'
    steamctl pics_live_build game=dragona expect_buildid=27059246
    steamctl reviews_list '{"game": "edda", "since_days": 7, "unanswered_only": true}'

Arguments: one JSON object, or name=value pairs (values parsed as JSON when they parse, else strings).
Prints JSON. Exit 0 = ok, 1 = tool error (message on stderr as JSON {"error": ...}), 2 = usage.
"""
from __future__ import annotations

import inspect
import json
import sys


def _tools() -> dict:
    from . import server
    out = {}
    for name in dir(server):
        fn = getattr(server, name)
        if callable(fn) and getattr(fn, "__module__", "") == server.__name__ and fn.__doc__ and not name.startswith("_") \
                and name not in ("main", "cfg"):
            out[name] = fn
    return out


def _parse(args: list[str]) -> dict:
    if len(args) == 1 and args[0].lstrip().startswith("{"):
        return json.loads(args[0])
    kw = {}
    for a in args:
        if "=" not in a:
            raise SystemExit(f"bad argument {a!r}: use name=value or one JSON object")
        k, v = a.split("=", 1)
        try:
            kw[k] = json.loads(v)
        except json.JSONDecodeError:
            kw[k] = v
    return kw


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    argv = sys.argv[1:]
    tools = _tools()
    if not argv or argv[0] in ("-h", "--help", "help", "list"):
        for n, fn in sorted(tools.items()):
            sig = str(inspect.signature(fn)).replace("NoneType", "None")
            first = (fn.__doc__ or "").strip().splitlines()[0]
            print(f"{n}{sig}\n    {first}")
        sys.exit(0 if argv else 2)
    name = argv[0]
    if name not in tools:
        print(json.dumps({"error": f"unknown tool {name!r}"}), file=sys.stderr)
        sys.exit(2)
    try:
        res = tools[name](**_parse(argv[1:]))
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}), file=sys.stderr)
        sys.exit(1)
    print(json.dumps(res, ensure_ascii=False, indent=1, default=str))


if __name__ == "__main__":
    main()
