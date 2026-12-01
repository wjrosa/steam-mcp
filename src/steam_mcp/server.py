"""steam-mcp server: the Steam surface a game studio uses, as MCP tools.

Layers
* public reads (no key): store, reviews, current players, global achievements, news/events,
  community discussions, PICS (what Steam is really serving, via a forced steamcmd read);
* publisher Web API (partner.steam-api.com) through key profiles: builds and branches, set-live
  on beta branches, ownership, player summaries/bans, achievements and stats, leaderboards,
  game-server accounts, and EVERY other method the key may call (partner_api_list/partner_api_call);
* Financial API sales reports;
* SteamPipe uploads through the builder's steamcmd (detached jobs);
* coordination helpers for the Steamworks website work that has no API (browser lock, links).
"""
from __future__ import annotations

import functools
import json
import os
import time
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__, community, config, financial, partner, steamcmd, store, web

INSTRUCTIONS = """Steam for game studios. Games can be named by configured id/alias/name or by app id
(steam_config lists them; "game:demo" picks a related app).

Read first, then act:
- How is a game doing? game_snapshot (players, reviews, latest news, waiting threads), then
  reviews_list / discussions_waiting / news_list / players_current / sales_report.
- Is build X live? pics_live_build (forced PICS read: the source of truth after a release) and
  builds_status (publisher view: branches, last builds with descriptions).
- Anything the publisher Web API offers: partner_api_list shows every interface/method/parameter
  the key may call; partner_api_call calls it (POST methods need allow_write=true).
Writes are explicit: build_set_live (beta branches only unless the config allows the default
branch), user_stats_set, build_upload, partner_api_call with allow_write. STEAM_MCP_READ_ONLY=1
refuses them all. Steam has NO API for posting announcements, discussion replies, review responses,
store-page edits or discounts: those are Steamworks website jobs (steamworks_links gives the pages,
steamworks_browser_lock coordinates the shared browser). Publisher keys on 'ssh' profiles stay on
their server; a call costs one SSH round trip (several seconds), so prefer the batched tools."""

_server = MCPServer("steam", instructions=INSTRUCTIONS, version=__version__)

RO = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
EXPECTED = (PermissionError, ValueError, config.ConfigError, partner.PartnerError, steamcmd.SteamCmdError,
            web.SteamHTTPError, KeyError)


def _guard(fn):
    """Expected failures reach the agent as a clear tool error (not a traceback + 'unexpected exception')."""
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except EXPECTED as e:
            raise ToolError(f"{type(e).__name__}: {e}") from e
    return wrapper


class _Tools:
    """mcp.tool(...) that registers the guarded function but returns the plain one (for steamctl and tests)."""
    def tool(self, **kw):
        def deco(fn):
            _server.tool(**kw)(_guard(fn))
            return fn
        return deco

    def run(self):
        _server.run()


mcp = _Tools()


def cfg() -> config.Config:
    return config.get()


def _app(game: str | int) -> int:
    return cfg().appid(game)


def _need_write(what: str) -> None:
    if cfg().read_only:
        raise PermissionError(f"{what}: refused, steam-mcp is in read-only mode (STEAM_MCP_READ_ONLY / read_only).")


def _iso(ts: int | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts))) if ts else None


# =========================================================================== config
@mcp.tool(annotations=RO)
def steam_config() -> dict:
    """Configured games (app ids, related apps, depots, packages, key profile), key profiles (where each
    key lives, never the key), steamcmd paths, safety switches."""
    c = cfg()
    return {"version": __version__, "config_file": str(c.path) if c.path else None,
            "games": [g.public() for g in c.games.values()], "keys": [k.public() for k in c.keys.values()],
            "financial_key": c.financial_key, "default_key": c.default_key, "steamcmd": c.steamcmd,
            "read_only": c.read_only, "protect_default_branch": c.protect_default_branch,
            "browser_lock": str(c.browser_lock)}


@mcp.tool(annotations=RO)
def steam_reload_config() -> dict:
    """Re-read STEAM_MCP_CONFIG after editing it."""
    config.reload()
    return steam_config()


# =========================================================================== store / public
@mcp.tool(annotations=RO)
def store_app_details(game: str, cc: str = "us", lang: str = "english", filters: str | None = None) -> dict:
    """Store page data (store.steampowered.com/api/appdetails): name, type, price, release date, genres,
    categories, DLC, platforms, screenshots, movies, descriptions. filters e.g. 'basic,price_overview,release_date'
    keeps it short."""
    return store.app_details(_app(game), cc, lang, filters)


@mcp.tool(annotations=RO)
def store_items(games: list[str], cc: str = "US", lang: str = "english") -> list:
    """IStoreBrowseService/GetItems for several apps at once: basic info, release, platforms, review summary,
    top tags, assets, ratings."""
    return store.store_items([_app(g) for g in games], cc, lang)


@mcp.tool(annotations=RO)
def store_package(packageid: int, cc: str = "us") -> dict:
    """Package (sub) details: apps inside, price, platforms."""
    return store.package_details(packageid, cc)


@mcp.tool(annotations=RO)
def store_search(term: str, cc: str = "us") -> list:
    """Search the Steam store by name (any game, also competitors)."""
    return store.search(term, cc)


@mcp.tool(annotations=RO)
def reviews_list(game: str, filter: str = "recent", review_type: str = "all", purchase_type: str = "all",
                 languages: list[str] | None = None, num: int = 20, cursor: str | None = None,
                 since_days: int | None = None, unanswered_only: bool = False, include_offtopic: bool = False,
                 max_pages: int = 1, text_limit: int = 1500) -> dict:
    """User reviews via IUserReviewsService/GetAppReviews (the old /appreviews endpoint is retired).
    filter: recent|updated|helpful|funny. review_type: all|positive|negative. purchase_type: all|steam|non_steam
    (default all: free-to-play and key activations count). languages: e.g. ['english','brazilian'], default all.
    since_days limits to reviews created in the last N days. unanswered_only drops reviews that already have a
    developer response. Page with next_cursor or max_pages (100 per page max)."""
    df = dt = None
    if since_days:
        dt = int(time.time())
        df = dt - since_days * 86400
    return store.reviews(_app(game), filter, languages, review_type, purchase_type, num, cursor, None, df, dt,
                         include_offtopic, unanswered_only, max_pages, text_limit)


@mcp.tool(annotations=RO)
def reviews_summary(games: list[str]) -> list:
    """Review score summary (positive/negative/total, score text) for several games, all languages and purchase types."""
    return [_each(g, lambda g: {"appid": _app(g), **(store.reviews(_app(g), "recent", None, "all", "all", 1, None)
                                                      .get("summary") or {})}) for g in games]


@mcp.tool(annotations=RO)
def players_current(games: list[str]) -> list:
    """Concurrent players right now (ISteamUserStats/GetNumberOfCurrentPlayers) for several games."""
    return [_each(g, lambda g: store.players(_app(g))) for g in games]


def _each(g: str, fn) -> dict:
    """Per-game result for multi-game tools: one bad game never sinks the others."""
    try:
        return {"game": g, **fn(g)}
    except Exception as e:  # noqa: BLE001
        return {"game": g, "error": f"{type(e).__name__}: {e}"[:400]}


@mcp.tool(annotations=RO)
def achievements_global_percentages(game: str) -> list:
    """Global unlock percentage of every achievement (public)."""
    return store.achievements_global(_app(game))


@mcp.tool(annotations=RO)
def steamspy_estimates(game: str) -> dict:
    """Third-party SteamSpy estimates (owners range, yesterday's CCU, average playtime, tags). Not Valve data."""
    return store.steamspy(_app(game))


@mcp.tool(annotations=RO)
def public_api_call(interface: str, method: str, version: int = 1, params: dict | None = None) -> Any:
    """Any KEYLESS Steam Web API method on api.steampowered.com (e.g. ISteamNews/GetNewsForApp,
    ISteamApps/UpToDateCheck, IStoreBrowseService/GetItems with input_json). Lists become name[0], name[1]..."""
    return web.get_json(f"{web.API}/{interface}/{method}/v{version}/", params=web.flatten_params(params))


# =========================================================================== news / community
@mcp.tool(annotations=RO)
def news_list(game: str, count: int = 10, source: str = "events") -> list:
    """Published announcements/events. source 'events' = the store's events feed (what the page shows; the news
    API misses some posts), falls back to 'news' = ISteamNews/GetNewsForApp (also lists external feeds)."""
    return community.news(_app(game), count, source)


@mcp.tool(annotations=RO)
def discussions_list(game: str, page: int = 1, forum_url: str | None = None) -> list:
    """Topics of the game's community discussions (General forum by default, or any forum URL): title, author,
    replies, last post time and author, locked/sticky, preview."""
    return community.discussions(_app(game), forum_url, page)


@mcp.tool(annotations=RO)
def discussion_read(url: str, page: int | None = None) -> dict:
    """Read one discussion thread: opening post plus the replies of a page (default the LAST page), each with
    author, [developer] badge, time and text."""
    return community.topic(url, page)


@mcp.tool(annotations=RO)
def discussions_waiting(game: str, grace_minutes: int = 30, max_age_days: int = 14, max_fetch: int = 10,
                        handled: dict | None = None) -> list:
    """Threads waiting for a developer reply: last post by a player, older than grace_minutes, newer than
    max_age_days, not locked. handled = {topic_id: last_post_ts already dealt with} skips handled ones.
    Replying is a browser job (no API)."""
    return community.waiting(_app(game), grace_minutes, max_age_days, max_fetch, handled)


# =========================================================================== PICS / builds
@mcp.tool(annotations=RO)
def pics_app_info(game: str, full: bool = False) -> dict:
    """Forced PICS read (anonymous steamcmd +app_info_update 1): branches with live buildid and update time,
    depots with manifests, release state, review score. full=true adds the raw KeyValues. Falls back to the
    api.steamcmd.net mirror (labelled; may lag)."""
    return steamcmd.pics(_app(game), full)


@mcp.tool(annotations=RO)
def pics_live_build(game: str, branch: str = "public", expect_buildid: str | None = None,
                    allow_mirror: bool = True) -> dict:
    """Which build a branch serves right now, from a forced PICS read. With expect_buildid, says whether that
    build is live (the 'done = players have it' check after a release). allow_mirror=false refuses the
    lagging third-party mirror and fails instead (use it when the answer gates an announcement)."""
    appid = _app(game)
    r = steamcmd.live_build(appid, branch, allow_mirror)
    if not r.get("buildid") and not r.get("branches"):
        # Anonymous PICS shows no depots/branches for PRERELEASE apps (measured: Iris 5539290 returns only
        # "common"). The publisher API is then the authoritative answer, when the game has a key.
        try:
            kp = cfg().key_for(game)
            betas = (partner.body(partner.run(kp, [partner.make_request(
                "ISteamApps", "GetAppBetas", 1, {"appid": appid})])[0]) or {}).get("response", {}).get("betas", {})
            b = betas.get(branch) or betas.get("public" if branch == "default" else branch)
            r.update({"buildid": str(b["BuildID"]) if b else None, "branches": sorted(betas),
                      "source": f"publisher API ISteamApps/GetAppBetas via {kp.name} (anonymous PICS has no "
                                "depots for this app, e.g. prerelease)"})
        except Exception as e:  # noqa: BLE001
            r["publisher_fallback_error"] = str(e)[:200]
    if expect_buildid:
        r["expected"] = str(expect_buildid)
        r["is_live"] = str(r.get("buildid")) == str(expect_buildid)
    return r


def _builds_reqs(appid: int, count: int) -> list[dict]:
    return [partner.make_request("ISteamApps", "GetAppBetas", 1, {"appid": appid}),
            partner.make_request("ISteamApps", "GetAppBuilds", 1, {"appid": appid, "count": count})]


@mcp.tool(annotations=RO)
def builds_status(game: str, count: int = 10) -> dict:
    """Publisher view of builds (one SSH round trip on remote keys): every branch with its live build,
    description, password flag and last update, plus the last N uploaded builds with descriptions and times."""
    appid = _app(game)
    kp = cfg().key_for(game)
    betas_r, builds_r = partner.run(kp, _builds_reqs(appid, count))
    betas = (partner.body(betas_r) or {}).get("response", {})
    builds = (partner.body(builds_r) or {}).get("response", {})
    br = {}
    for name, b in (betas.get("betas") or {}).items():
        br[name] = {"buildid": str(b.get("BuildID")), "description": b.get("Description"),
                    "password": bool(b.get("ReqPassword"))}
    bl = []
    for bid, b in sorted((builds.get("builds") or {}).items(), key=lambda kv: -int(kv[0])):
        bl.append({"buildid": bid, "description": b.get("Description"), "created": _iso(b.get("CreationTime")),
                   "account": b.get("AccountIDCreator"), "live_on": [n for n, x in br.items() if x["buildid"] == bid]})
    return {"appid": appid, "key_profile": kp.name, "branches": br, "builds": bl}


@mcp.tool(annotations=WRITE)
def build_set_live(game: str, buildid: str, branch: str, description: str = "", steamid: str | None = None,
                   confirm: bool = False) -> dict:
    """ISteamApps/SetAppBuildLive: put an uploaded build on a branch. Beta branches only, unless the config
    sets protect_default_branch false. Refuses rollbacks below the branch's live build only when
    the build is not in the recent list. confirm=true is required. HTTP 201 = Steam waits for the Steam
    mobile app confirmation of `steamid`'s account."""
    _need_write("build_set_live")
    c = cfg()
    if branch.lower() in ("default", "public") and c.protect_default_branch:
        raise PermissionError(c.promote_note)
    if not confirm:
        raise PermissionError("set confirm=true to set the build live (check builds_status first)")
    appid = _app(game)
    kp = c.key_for(game)
    p = {"appid": appid, "buildid": buildid, "betakey": branch}
    if description:
        p["description"] = description
    if steamid:
        p["steamid"] = steamid
    r = partner.run(kp, [partner.make_request("ISteamApps", "SetAppBuildLive", 2, p, "POST")])[0]
    b = r.get("body")
    result = (b or {}).get("response", {}).get("result") if isinstance(b, dict) else None
    ok = r.get("http") == 201 or (r.get("http") == 200 and result == 1)
    return {"ok": ok, "http": r.get("http"), "response": b,
            "note": "HTTP 201 = waiting for the Steam mobile app; Steam answers 200 with result!=1 on failure."}


@mcp.tool(annotations=WRITE)
def build_upload(script: str, account: str | None = None, preview: bool = False, confirm: bool = False) -> dict:
    """SteamPipe upload: run the builder steamcmd (config steamcmd.builder_exe, cached login of
    steamcmd.builder_account) with +run_app_build <app_build vdf>, DETACHED. Returns a job id; poll
    build_upload_status. Refuses a script whose SetLive is the default branch (when protected) and a builder
    steamcmd that is already running. preview=true checks the files without uploading."""
    if not preview:
        _need_write("build_upload")
        if not confirm:
            info = steamcmd.inspect_build_script(script)
            raise PermissionError(f"set confirm=true to upload app {info['appid']} ('{info['desc']}', "
                                  f"setlive '{info['setlive']}')")
    return steamcmd.upload(script, account, None, preview)


@mcp.tool(annotations=RO)
def build_upload_status(job: str | None = None, tail: int = 25) -> dict:
    """Status of a build_upload job (running/succeeded/failed, BuildID, log tail); no job = the last 10 jobs."""
    return steamcmd.upload_status(job, tail)


@mcp.tool(annotations=RO)
def build_script_inspect(script: str) -> dict:
    """Parse an app_build .vdf: app id, description, SetLive, content root, depots."""
    return steamcmd.inspect_build_script(script)


# =========================================================================== publisher: players & stats
def _pcall(game: str | None, iface: str, method: str, version: int, params: dict, http: str = "GET",
           profile: str | None = None) -> Any:
    kp = cfg().key_for(game, profile)
    return partner.body(partner.run(kp, [partner.make_request(iface, method, version, params, http)])[0])


@mcp.tool(annotations=RO)
def partner_key_coverage(profile: str | None = None, game: str | None = None) -> dict:
    """Which apps a publisher key may manage (ISteamApps/GetPartnerAppListForWebAPIKey). A key only covers the
    apps of its own Steamworks group."""
    b = _pcall(game, "ISteamApps", "GetPartnerAppListForWebAPIKey", 2, {}, profile=profile)
    return {"profile": profile or cfg().key_for(game).name, "apps": ((b or {}).get("applist") or {}).get("apps", b)}


@mcp.tool(annotations=RO)
def players_lookup(steamids: list[str] | None = None, vanity: str | None = None, game: str | None = None,
                   include_bans: bool = True) -> dict:
    """Player profiles (ISteamUser/GetPlayerSummaries) and bans (GetPlayerBans) for up to 100 SteamID64s, or a
    vanity name / profile URL resolved with ResolveVanityURL. Uses the game's key (or the default key)."""
    kp = cfg().key_for(game)
    ids = list(steamids or [])
    reqs = []
    if vanity:
        v = vanity.rstrip("/").split("/")[-1]
        if v.isdigit() and len(v) == 17:
            ids.append(v)
        else:
            reqs.append(partner.make_request("ISteamUser", "ResolveVanityURL", 1, {"vanityurl": v}))
    if reqs:
        r = partner.body(partner.run(kp, reqs)[0]) or {}
        sid = (r.get("response") or {}).get("steamid")
        if not sid:
            return {"error": f"vanity {vanity!r} not found", "response": r}
        ids.append(sid)
    if not ids:
        raise ValueError("pass steamids or vanity")
    reqs = [partner.make_request("ISteamUser", "GetPlayerSummaries", 2, {"steamids": ",".join(ids[:100])})]
    if include_bans:
        reqs.append(partner.make_request("ISteamUser", "GetPlayerBans", 1, {"steamids": ",".join(ids[:100])}))
    res = partner.run(kp, reqs)
    players = ((partner.body(res[0]) or {}).get("response") or {}).get("players", [])
    bans = {b["SteamId"]: b for b in (partner.body(res[1]) or {}).get("players", [])} if include_bans else {}
    for p in players:
        p["profile_visibility"] = {1: "private", 3: "public"}.get(p.get("communityvisibilitystate"), p.get("communityvisibilitystate"))
        p["created_iso"] = _iso(p.get("timecreated"))
        p["lastlogoff_iso"] = _iso(p.get("lastlogoff"))
        if p.get("steamid") in bans:
            p["bans"] = bans[p["steamid"]]
    return {"players": players}


@mcp.tool(annotations=RO)
def ownership_check(game: str, steamid: str) -> dict:
    """Does this SteamID own/have a license for the app (ISteamUser/CheckAppOwnership): owns, permanent,
    time acquired, owner if family-shared."""
    b = _pcall(game, "ISteamUser", "CheckAppOwnership", 3, {"steamid": steamid, "appid": _app(game)})
    return (b or {}).get("appownership", b)


@mcp.tool(annotations=RO)
def player_achievements(game: str, steamid: str) -> dict:
    """A player's achievements (unlocked + time) and stats for the game (GetPlayerAchievements + GetUserStatsForGame)."""
    kp = cfg().key_for(game)
    appid = _app(game)
    a, s = partner.run(kp, [
        partner.make_request("ISteamUserStats", "GetPlayerAchievements", 1, {"steamid": steamid, "appid": appid}),
        partner.make_request("ISteamUserStats", "GetUserStatsForGame", 2, {"steamid": steamid, "appid": appid})])
    ach = ((a.get("body") or {}).get("playerstats") or {}) if isinstance(a.get("body"), dict) else {"raw": a.get("body")}
    st = ((s.get("body") or {}).get("playerstats") or {}) if isinstance(s.get("body"), dict) else {"raw": s.get("body")}
    unlocked = [x for x in ach.get("achievements", []) if x.get("achieved")]
    return {"steamid": steamid, "appid": appid, "unlocked": len(unlocked), "total": len(ach.get("achievements", [])),
            "achievements": ach.get("achievements", []), "stats": st.get("stats", []),
            "error": ach.get("error") or st.get("error")}


@mcp.tool(annotations=RO)
def achievements_schema(game: str, lang: str = "english") -> dict:
    """Achievement and stat definitions (ISteamUserStats/GetSchemaForGame): api names, display names,
    descriptions, hidden flag, icons, stat defaults."""
    b = _pcall(game, "ISteamUserStats", "GetSchemaForGame", 2, {"appid": _app(game), "l": lang})
    return (b or {}).get("game", b)


@mcp.tool(annotations=WRITE)
def user_stats_set(game: str, steamid: str, values: dict, confirm: bool = False) -> dict:
    """Set stats / unlock achievements for a player (ISteamUserStats/SetUserStatsForGame), for achievements set
    'by official game server'. values = {api_name: value} (achievement 1 = unlock). confirm=true required."""
    _need_write("user_stats_set")
    if not confirm:
        raise PermissionError("set confirm=true to write player stats")
    p: dict = {"steamid": steamid, "appid": _app(game), "count": len(values)}
    for i, (k, v) in enumerate(values.items()):
        p[f"name[{i}]"] = k
        p[f"value[{i}]"] = v
    return {"response": _pcall(game, "ISteamUserStats", "SetUserStatsForGame", 1, p, "POST")}


@mcp.tool(annotations=RO)
def leaderboards(game: str, leaderboardid: int | None = None, data_request: str = "RequestGlobal",
                 range_start: int = 0, range_end: int = 25, steamid: str | None = None) -> Any:
    """Without leaderboardid: list the game's leaderboards (ISteamLeaderboards/GetLeaderboardsForGame).
    With it: entries (GetLeaderboardEntries) - data_request RequestGlobal | RequestAroundUser | RequestFriends."""
    appid = _app(game)
    if leaderboardid is None:
        return _pcall(game, "ISteamLeaderboards", "GetLeaderboardsForGame", 2, {"appid": appid})
    p = {"appid": appid, "leaderboardid": leaderboardid, "datarequest": data_request,
         "rangestart": range_start, "rangeend": range_end}
    if steamid:
        p["steamid"] = steamid
    return _pcall(game, "ISteamLeaderboards", "GetLeaderboardEntries", 1, p)


@mcp.tool(annotations=RO)
def player_owned_apps(steamid: str, game: str | None = None, profile: str | None = None) -> Any:
    """Every app of the key's publisher group this player owns (ISteamUser/GetPublisherAppOwnership): game,
    soundtrack, demo... with permanent/acquired time. Support: "I bought X but cannot play"."""
    kp = cfg().key_for(game, profile)
    m = partner.find_method(kp, "ISteamUser", "GetPublisherAppOwnership")
    b = partner.body(partner.run(kp, [partner.make_request("ISteamUser", "GetPublisherAppOwnership",
                                                           (m or {}).get("version", 3), {"steamid": steamid})])[0])
    return (b or {}).get("appownership", b)


# =========================================================================== financial
@mcp.tool(annotations=RO)
def sales_report(date_from: str, date_to: str | None = None, games: list[str] | None = None,
                 packageids: list[int] | None = None, group_by: str = "app", include_microtxn: bool = True,
                 include_rows: bool = False) -> dict:
    """Steam sales between two dates (YYYY-MM-DD, inclusive, max 93 days) from the Financial API
    (IPartnerFinancialsService/GetDetailedSales): gross/net USD, returns, tax, units, activations, grouped by
    app|package|date|country|platform|type. games filters by app (a game includes its related apps, e.g. the
    soundtrack). One API call per day: long ranges take a while."""
    appids = None
    if games:
        appids = []
        for g in games:
            gg = cfg().game(g)
            appids += gg.all_appids() if gg and ":" not in str(g) else [_app(g)]
    return financial.sales(date_from, date_to, appids, packageids, group_by, include_microtxn, include_rows)


@mcp.tool(annotations=RO)
def sales_changed_dates(highwatermark: int = 0) -> dict:
    """Dates whose financial data changed since a highwatermark (GetChangedDatesForPartner): what to re-read."""
    return financial.changed_dates(highwatermark)


# =========================================================================== generic publisher API
@mcp.tool(annotations=RO)
def partner_api_list(profile: str | None = None, game: str | None = None, filter: str | None = None,
                     refresh: bool = False) -> dict:
    """Every interface/method/parameter this publisher key may call (ISteamWebAPIUtil/GetSupportedAPIList,
    cached 24 h). filter = substring on 'Interface/Method'. Use with partner_api_call."""
    kp = cfg().key_for(game, profile)
    data = partner.api_list(kp, refresh)
    out = []
    f = (filter or "").lower()
    for i in data["apilist"]["interfaces"]:
        for m in i["methods"]:
            name = f"{i['name']}/{m['name']}"
            if f and f not in name.lower():
                continue
            out.append({"name": name, "version": m["version"], "http": m.get("httpmethod"),
                        "description": m.get("description", "")[:200],
                        "params": [f"{p['name']}:{p['type']}{'' if p.get('optional') else '*'}"
                                   for p in m.get("parameters", []) if p["name"] != "key"]})
    return {"profile": kp.name, "count": len(out), "methods": out, "legend": "* = required parameter"}


@mcp.tool(annotations=WRITE)
def partner_api_call(interface: str, method: str, params: dict | None = None, version: int | None = None,
                     http_method: str | None = None, game: str | None = None, profile: str | None = None,
                     allow_write: bool = False) -> Any:
    """Call ANY publisher Web API method with the game's key (or a named key profile). Version and HTTP method
    default to the key's API list. Lists in params become name[0], name[1]...; dicts are sent as JSON
    (use {"input_json": {...}} for service methods). POST methods need allow_write=true.
    SetAppBuildLive on the default branch follows build_set_live's rule."""
    c = cfg()
    kp = c.key_for(game, profile)
    m = partner.find_method(kp, interface, method)
    hm = (http_method or (m or {}).get("httpmethod") or "GET").upper()
    ver = version or (m or {}).get("version") or 1
    if hm != "GET":
        _need_write(f"{interface}/{method}")
        if not allow_write:
            raise PermissionError(f"{interface}/{method} is a {hm} (write) method: pass allow_write=true")
    if method.lower() == "setappbuildlive" and c.protect_default_branch:
        bk = str((params or {}).get("betakey", "")).lower()
        if bk in ("", "default", "public"):
            raise PermissionError(c.promote_note)
    res = partner.run(kp, [partner.make_request(interface, method, ver, params, hm)])[0]
    return {"request": f"{hm} {interface}/{method}/v{ver}", "profile": kp.name, "http": res.get("http"),
            "body": res.get("body"), **({"error": res["error"]} if res.get("error") else {})}


# =========================================================================== Steamworks website helpers
def _lock_path() -> Path:
    return cfg().browser_lock


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def steamworks_browser_lock(action: str = "status", owner: str | None = None, stale_minutes: int = 45) -> dict:
    """The shared lock for driving the logged-in Steamworks/community browser (one job at a time).
    action: status | acquire | release. Same file/JSON as the existing jobs ({owner, pid, started_utc});
    a lock older than stale_minutes is considered stale and taken over on acquire."""
    p = _lock_path()
    held = None
    if p.exists():
        try:
            held = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:  # noqa: BLE001
            held = {"owner": "?", "raw": p.read_text(encoding="utf-8", errors="replace")[:200]}
        held["age_min"] = round((time.time() - p.stat().st_mtime) / 60, 1)
    if action == "status":
        return {"locked": bool(held), "held": held, "path": str(p)}
    if not owner:
        raise ValueError("owner is required for acquire/release")
    if action == "acquire":
        if held and held.get("owner") != owner and held["age_min"] <= stale_minutes:
            return {"acquired": False, "held": held}
        stale = bool(held and held.get("owner") != owner)
        if held:
            p.unlink(missing_ok=True)  # stale or our own: replace it
        p.parent.mkdir(parents=True, exist_ok=True)
        try:  # atomic create, like Lock-SteamBrowser (FileMode.CreateNew): two jobs can never both win
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return {"acquired": False, "held": "taken by another job a moment ago; retry"}
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"owner": owner, "pid": os.getpid(),
                                 "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}))
        return {"acquired": True, "took_over_stale": stale, "path": str(p)}
    if action == "release":
        if held and held.get("owner") == owner:
            p.unlink(missing_ok=True)
            return {"released": True}
        return {"released": False, "held": held}
    raise ValueError("action must be status, acquire or release")


@mcp.tool(annotations=RO)
def steamworks_links(game: str) -> dict:
    """Steamworks / store / community URLs for a game (for the website jobs that have no API: store page,
    events, discounts, wishlists, UTM, builds, achievements, Deck review, reviews, discussions)."""
    appid = _app(game)
    g = cfg().game(game)
    si = g.store_item if g and g.store_item else None
    pg, pp, cm = "https://partner.steamgames.com", "https://partner.steampowered.com", web.COMMUNITY
    links = {
        "store_page": f"{web.STORE}/app/{appid}/",
        "app_admin": f"{pg}/apps/landing/{appid}",
        "builds": f"{pg}/apps/builds/{appid}",
        "depots": f"{pg}/apps/depots/{appid}",
        "achievements": f"{pg}/apps/achievements/{appid}",
        "steam_deck_review": f"{pg}/apps/hardwarecompatibility/{appid}",
        "utm_traffic": f"{pg}/apps/utmtrafficstats/{appid}",
        "store_traffic": f"{pg}/apps/navtrafficstats/{appid}",
        "wishlists": f"{pp}/app/wishlist/{appid}/",
        "sales": f"{pp}/app/details/{appid}/",
        "discounts": f"{pg}/promotion/discounts/dashboard/",
        "events_and_announcements": f"{cm}/games/{appid}/partnerevents/",
        "discussions": f"{cm}/app/{appid}/discussions/",
        "reviews": f"{web.STORE}/app/{appid}/#app_reviews_hash",
        "community_hub": f"{cm}/app/{appid}",
    }
    if si:
        links["store_page_admin"] = f"{pg}/admin/game/edit/{si}"
    return {"appid": appid, "store_item": si, "links": links}


# =========================================================================== overview
@mcp.tool(annotations=RO)
def game_snapshot(game: str, include_pics: bool = False, include_threads: bool = True) -> dict:
    """One-call health check of a game on Steam: players now, review summary + last 5 reviews, latest
    announcements, discussion threads waiting for a developer, and (include_pics) the live build per branch."""
    appid = _app(game)
    out: dict = {"appid": appid, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

    def safe(key, fn):
        try:
            out[key] = fn()
        except Exception as e:  # noqa: BLE001
            out[key] = {"error": str(e)[:300]}

    safe("players", lambda: store.players(appid)["player_count"])
    safe("reviews", lambda: (lambda r: {"summary": r["summary"], "latest": [
        {k: x[k] for k in ("voted_up", "created_iso", "language", "playtime_at_review_h", "developer_response")} |
        {"text": x["text"][:200]} for x in r["reviews"]]})(store.reviews(appid, num=5, text_limit=200)))
    safe("news", lambda: [{k: n[k] for k in ("title", "iso", "url")} for n in community.news(appid, 3)])
    if include_threads:
        safe("threads_waiting", lambda: [{k: t[k] for k in ("title", "url", "last_post_iso", "last_post_by")}
                                         for t in community.waiting(appid, max_fetch=6)])
    if include_pics:
        safe("pics", lambda: {"source": (p := steamcmd.pics(appid))["source"], "branches": {
            k: {"buildid": v.get("buildid"), "updated": v.get("timeupdated_iso")} for k, v in p["branches"].items()}})
    return out


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
