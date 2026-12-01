"""Configuration: games, key sources, steamcmd, safety switches.

Everything works with no config at all for the public surface (store, reviews, players, news,
discussions, PICS). Publisher Web API calls need a key profile.

STEAM_MCP_CONFIG points at a JSON file:

    {
      "games": {
        "mygame": {
          "name": "My Game", "appid": 480, "aliases": ["mg"],
          "apps": {"demo": 481, "soundtrack": 482},     # related apps, resolvable as "mygame:demo"
          "depots": [481], "packages": [1234],
          "key": "mygame-box",                          # key profile for publisher calls on these apps
          "default_branch": "public"
        }
      },
      "keys": {
        "local":       {"env": "STEAM_WEB_API_KEY"},                          # key in this process' env
        "file":        {"key_file": "~/.steam/publisher-key"},                # file holding only the key
        "dotenv":      {"env_file": "C:/game/.env", "env_key": "STEAM_WEB_API_KEY"},
        "mygame-box":  {"ssh": "mygame-box", "env_file": "C:/api/.env", "env_key": "STEAM_WEB_API_KEY",
                        "shell": "powershell"}                                # or "sh" (curl) for Linux
      },
      "financial_key": "file",          # key profile with the Financial API (IPartnerFinancialsService)
      "default_key": "local",           # for calls not tied to one app (player summaries, bans)
      "steamcmd": {"pics_dir": "~/.steam-mcp/steamcmd", "builder_exe": "C:/sdk/tools/ContentBuilder/builder/steamcmd.exe",
                   "builder_account": "my_builder"},
      "browser_lock": "~/.claude/steamworks-browser.lock",
      "read_only": false,
      "protect_default_branch": true,
      "promote_note": "Use the promote gate for the default branch."
    }

An "ssh" key profile never brings the key to this machine: the request is executed ON that host
(publisher keys are usually IP-allowlisted to the game server) and only the response comes back.
Keys are never returned by any tool.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


def expand(p: str | None) -> str | None:
    if not p:
        return p
    return os.path.expandvars(os.path.expanduser(p))


@dataclass
class Game:
    id: str
    name: str
    appid: int
    aliases: list[str] = field(default_factory=list)
    apps: dict[str, int] = field(default_factory=dict)
    depots: list[int] = field(default_factory=list)
    packages: list[int] = field(default_factory=list)
    key: str | None = None
    default_branch: str = "public"
    store_item: int | None = None
    notes: str = ""

    def all_appids(self) -> list[int]:
        return [self.appid, *self.apps.values()]

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "appid": self.appid, "apps": self.apps, "depots": self.depots,
                "packages": self.packages, "store_item": self.store_item, "key_profile": self.key,
                "default_branch": self.default_branch, "aliases": self.aliases, "notes": self.notes}


@dataclass
class KeyProfile:
    name: str
    spec: dict
    description: str = ""

    @property
    def remote(self) -> bool:
        return bool(self.spec.get("ssh"))

    def public(self) -> dict:
        s = self.spec
        if self.remote:
            where = f"ssh {s['ssh']} ({s.get('shell', 'powershell')}), key read there from " + (
                f"{s.get('env_file')}:{s.get('env_key', 'STEAM_WEB_API_KEY')}" if s.get("env_file") else str(s.get("key_file")))
        elif s.get("env"):
            where = f"env var {s['env']}" + ("" if os.environ.get(s["env"]) else " (NOT SET)")
        elif s.get("key_file"):
            where = f"file {s['key_file']}" + ("" if Path(expand(s["key_file"])).exists() else " (MISSING)")
        elif s.get("env_file"):
            where = f"{s['env_file']}:{s.get('env_key', 'STEAM_WEB_API_KEY')}"
        else:
            where = "?"
        return {"name": self.name, "transport": "ssh" if self.remote else "local", "source": where,
                "description": self.description}


def read_env_file(path: Path, key: str) -> str | None:
    if not path.exists():
        raise ConfigError(f"env file {path} does not exist")
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:]
        k, v = line.split("=", 1)
        if k.strip() == key:
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            return v or None
    return None


class Config:
    def __init__(self) -> None:
        self.games: dict[str, Game] = {}
        self.keys: dict[str, KeyProfile] = {}
        self.raw: dict = {}
        self.path: Path | None = None
        self.load()

    # ------------------------------------------------------------------ loading
    def load(self) -> None:
        self.games.clear()
        self.keys.clear()
        data: dict = {}
        p = os.environ.get("STEAM_MCP_CONFIG")
        if p:
            self.path = Path(expand(p))
            try:
                data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            except Exception as e:  # noqa: BLE001
                raise ConfigError(f"cannot read STEAM_MCP_CONFIG {self.path}: {e}") from e
        self.raw = data
        for gid, g in (data.get("games") or {}).items():
            self.games[gid.lower()] = Game(
                id=gid.lower(), name=g.get("name", gid), appid=int(g["appid"]),
                aliases=[a.lower() for a in g.get("aliases", [])],
                apps={k: int(v) for k, v in (g.get("apps") or {}).items()},
                depots=[int(x) for x in g.get("depots", [])], packages=[int(x) for x in g.get("packages", [])],
                key=g.get("key"), default_branch=g.get("default_branch", "public"),
                store_item=int(g["store_item"]) if g.get("store_item") else None, notes=g.get("notes", ""))
        for name, spec in (data.get("keys") or {}).items():
            self.keys[name] = KeyProfile(name, spec, spec.get("description", ""))
        if os.environ.get("STEAM_WEB_API_KEY") and "env" not in self.keys:
            self.keys["env"] = KeyProfile("env", {"env": "STEAM_WEB_API_KEY"}, "STEAM_WEB_API_KEY in the environment")
        if os.environ.get("STEAM_FINANCIAL_KEY") and "financial-env" not in self.keys:
            self.keys["financial-env"] = KeyProfile("financial-env", {"env": "STEAM_FINANCIAL_KEY"},
                                                    "STEAM_FINANCIAL_KEY in the environment")

    # ------------------------------------------------------------------ settings
    @property
    def read_only(self) -> bool:
        env = os.environ.get("STEAM_MCP_READ_ONLY")
        if env is not None:
            return env.strip().lower() in ("1", "true", "yes")
        return bool(self.raw.get("read_only", False))

    @property
    def protect_default_branch(self) -> bool:
        return bool(self.raw.get("protect_default_branch", True))

    @property
    def promote_note(self) -> str:
        return self.raw.get("promote_note") or (
            "Setting a build live on the default branch is refused here (protect_default_branch). "
            "Use your release/promote process, or set protect_default_branch false in the config.")

    @property
    def steamcmd(self) -> dict:
        s = dict(self.raw.get("steamcmd") or {})
        for k in ("pics_exe", "pics_dir", "builder_exe"):
            if s.get(k):
                s[k] = expand(s[k])
        s.setdefault("pics_dir", str(Path.home() / ".steam-mcp" / "steamcmd"))
        return s

    @property
    def browser_lock(self) -> Path:
        return Path(expand(self.raw.get("browser_lock") or "~/.steam-mcp/steamworks-browser.lock"))

    @property
    def cache_dir(self) -> Path:
        d = Path(expand(self.raw.get("cache_dir") or "~/.steam-mcp/cache"))
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def financial_key(self) -> str | None:
        k = self.raw.get("financial_key")
        if k:
            return k
        return "financial-env" if "financial-env" in self.keys else None

    @property
    def default_key(self) -> str | None:
        k = self.raw.get("default_key")
        if k:
            return k
        if "env" in self.keys:
            return "env"
        for g in self.games.values():
            if g.key:
                return g.key
        return None

    # ------------------------------------------------------------------ resolving
    def game(self, ref: str | int | None) -> Game | None:
        """Resolve a game id, alias, name or app id (also 'game:demo' for a related app)."""
        if ref is None or ref == "":
            return None
        s = str(ref).strip().lower()
        if ":" in s:
            s = s.split(":", 1)[0]
        if s in self.games:
            return self.games[s]
        for g in self.games.values():
            if s in g.aliases or s == g.name.lower():
                return g
        if s.isdigit():
            n = int(s)
            for g in self.games.values():
                if n in g.all_appids() or n in g.depots:
                    return g
        return None

    def appid(self, ref: str | int) -> int:
        """App id for a game reference: a number, a configured game, or 'game:demo'."""
        s = str(ref).strip()
        if s.isdigit():
            return int(s)
        g = self.game(s)
        if not g:
            known = ", ".join(sorted(self.games)) or "none configured"
            raise ConfigError(f"unknown game {ref!r} (pass an app id, or one of: {known})")
        if ":" in s:
            sub = s.split(":", 1)[1].lower()
            for k, v in g.apps.items():
                if k.lower() == sub:
                    return v
            raise ConfigError(f"{g.id} has no related app {sub!r}; known: {sorted(g.apps)}")
        return g.appid

    def key_for(self, ref: str | int | None = None, profile: str | None = None) -> KeyProfile:
        name = profile
        if not name and ref is not None:
            g = self.game(ref)
            if g and g.key:
                name = g.key
        if not name:
            name = self.default_key
        if not name:
            raise ConfigError("No publisher Web API key configured: set STEAM_WEB_API_KEY, or add a key profile "
                              "in STEAM_MCP_CONFIG (an 'ssh' profile keeps an IP-allowlisted key on its server).")
        if name not in self.keys:
            raise ConfigError(f"unknown key profile {name!r}; known: {sorted(self.keys)}")
        return self.keys[name]


_CFG: Config | None = None


def get() -> Config:
    global _CFG
    if _CFG is None:
        _CFG = Config()
    return _CFG


def reload() -> Config:
    global _CFG
    _CFG = Config()
    return _CFG
