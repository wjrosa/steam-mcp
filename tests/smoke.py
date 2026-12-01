"""Read-only smoke test against live Steam: python tests/smoke.py [group ...]
Groups: public community pics partner financial. Needs STEAM_MCP_CONFIG for partner/financial."""
import json
import os
import sys
import time

from steam_mcp import server as s

GAME = "dragona"
SID = os.environ.get("STEAM_MCP_TEST_STEAMID", "76561197960287930")  # default: Gabe's public test id
VANITY = os.environ.get("STEAM_MCP_TEST_VANITY", "gabelogannewell")
groups = set(sys.argv[1:]) or {"public", "community", "pics"}
fails = 0


def run(name, fn, show=300):
    global fails
    t = time.time()
    try:
        r = fn()
        print(f"OK   {name} ({time.time() - t:.1f}s): {json.dumps(r, default=str, ensure_ascii=False)[:show]}")
        return r
    except Exception as e:  # noqa: BLE001
        fails += 1
        print(f"FAIL {name} ({time.time() - t:.1f}s): {type(e).__name__}: {e}")


if "public" in groups:
    run("players_current", lambda: s.players_current(["edda", "dragona", "iris", "deadshotz"]))
    run("reviews_summary", lambda: s.reviews_summary(["edda", "dragona", "bernadette"]))
    run("reviews_list", lambda: s.reviews_list("edda", num=3, since_days=30, text_limit=80))
    run("reviews_unanswered", lambda: s.reviews_list("edda", num=50, unanswered_only=True, text_limit=60)["count"])
    run("store_app_details", lambda: {k: v for k, v in s.store_app_details("dragona", filters="basic").items()
                                      if k in ("name", "type", "is_free")})
    run("store_items", lambda: s.store_items(["edda", "dragona"]))
    run("store_package", lambda: s.store_package(1121936))
    run("store_search", lambda: s.store_search("Legend of Edda")[:2])
    run("achievements_global", lambda: s.achievements_global_percentages("edda")[:3])
    run("steamspy", lambda: {k: v for k, v in s.steamspy_estimates("edda").items() if k in ("name", "owners", "ccu")})
    run("public_api_call", lambda: s.public_api_call("ISteamNews", "GetNewsForApp", 2, {"appid": 2241570, "count": 1, "maxlength": 80}))
    run("steamworks_links", lambda: s.steamworks_links("dragona"))
if "community" in groups:
    run("news_list", lambda: s.news_list("edda", 3), 400)
    run("discussions_list", lambda: s.discussions_list("edda")[:2], 500)
    d = s.discussions_list("edda")
    if d:
        run("discussion_read", lambda: s.discussion_read(d[0]["url"]), 600)
    run("discussions_waiting", lambda: s.discussions_waiting("edda", max_fetch=4), 600)
    run("game_snapshot", lambda: s.game_snapshot("dragona", include_threads=False), 800)
if "pics" in groups:
    run("pics_live_build", lambda: s.pics_live_build("dragona"), 500)
    run("pics_app_info", lambda: list(s.pics_app_info("edda")["branches"]), 500)
if "partner" in groups:
    for g in ("edda", "dragona", "iris"):
        run(f"builds_status {g}", lambda g=g: s.builds_status(g, 3), 600)
    run("partner_key_coverage", lambda: s.partner_key_coverage(game="dragona"), 600)
    run("partner_api_list", lambda: s.partner_api_list(game="dragona", filter="ISteamApps")["methods"][:4], 600)
    run("achievements_schema", lambda: len((s.achievements_schema("dragona").get("availableGameStats") or {}).get("achievements", [])))
    run("players_lookup", lambda: s.players_lookup(vanity=VANITY, game="edda"), 500)
    run("ownership_check", lambda: s.ownership_check("edda", SID), 400)
    run("leaderboards", lambda: s.leaderboards("dragona"), 300)
    run("player_owned_apps", lambda: s.player_owned_apps(SID, "dragona"), 300)
    run("partner_api_call GET", lambda: s.partner_api_call("ISteamApps", "GetAppDepotVersions", {"appid": 2668250}, game="dragona"), 400)
    for bad in (lambda: s.build_set_live("dragona", "1", "public", confirm=True),
                lambda: s.partner_api_call("ISteamApps", "SetAppBuildLive", {"appid": 2668250, "buildid": 1}, game="dragona",
                                           allow_write=True),
                lambda: s.partner_api_call("ISteamUserStats", "SetUserStatsForGame", {"appid": 2668250}, game="dragona")):
        try:
            bad()
            fails += 1
            print("FAIL safety: a write went through")
        except PermissionError as e:
            print(f"OK   safety refused: {str(e)[:120]}")
if "financial" in groups:
    run("sales_report", lambda: s.sales_report("2026-11-23", "2026-11-29", group_by="app"), 900)
print("FAILURES:", fails)
sys.exit(1 if fails else 0)
