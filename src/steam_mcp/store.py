"""Store, reviews, players, achievements: public reads."""
from __future__ import annotations

import json
import time

from . import web

FILTERS = {"helpful": 0, "recent": 1, "updated": 2, "funny": 3}
REVIEW_TYPES = {"all": 0, "positive": 1, "negative": 2}
PURCHASE_TYPES = {"steam": 0, "all": 1, "non_steam": 2}


def app_details(appid: int, cc: str = "us", lang: str = "english", filters: str | None = None) -> dict:
    p = {"appids": appid, "cc": cc, "l": lang}
    if filters:
        p["filters"] = filters
    d = web.get_json(f"{web.STORE}/api/appdetails", params=p)
    e = d.get(str(appid)) or {}
    if not e.get("success"):
        return {"appid": appid, "success": False, "note": "no store data (unreleased/hidden app or wrong region)"}
    return e["data"]


def package_details(packageid: int, cc: str = "us") -> dict:
    d = web.get_json(f"{web.STORE}/api/packagedetails", params={"packageids": packageid, "cc": cc})
    e = d.get(str(packageid)) or {}
    return e.get("data") if e.get("success") else {"packageid": packageid, "success": False}


def search(term: str, cc: str = "us", lang: str = "english") -> list[dict]:
    d = web.get_json(f"{web.STORE}/api/storesearch/", params={"term": term, "cc": cc, "l": lang})
    return [{"appid": i.get("id"), "name": i.get("name"), "type": i.get("type"), "price": i.get("price"),
             "metascore": i.get("metascore"), "platforms": i.get("platforms")} for i in d.get("items", [])]


def store_items(appids: list[int], cc: str = "US", lang: str = "english") -> list[dict]:
    """IStoreBrowseService/GetItems: basic info, release, platforms, review summary, tags, assets."""
    inp = {"ids": [{"appid": int(a)} for a in appids], "context": {"language": lang, "country_code": cc},
           "data_request": {"include_basic_info": True, "include_release": True, "include_platforms": True,
                            "include_reviews": True, "include_tag_count": 20, "include_assets": True,
                            "include_ratings": True}}
    d = web.api("IStoreBrowseService", "GetItems", 1, {"input_json": json.dumps(inp)})
    return (d.get("response") or {}).get("store_items", [])


def reviews(appid: int, filter: str = "recent", languages: list[str] | None = None, review_type: str = "all",
            purchase_type: str = "all", num: int = 20, cursor: str | None = None, day_range: int | None = None,
            date_from: int | None = None, date_to: int | None = None, include_offtopic: bool = False,
            unanswered_only: bool = False, max_pages: int = 1, text_limit: int = 1500) -> dict:
    """IUserReviewsService/GetAppReviews (the store /appreviews endpoint is retired)."""
    params: dict = {"appid": appid, "filter": FILTERS.get(filter, filter), "review_type": REVIEW_TYPES.get(review_type, review_type),
                    "purchase_type": PURCHASE_TYPES.get(purchase_type, purchase_type),
                    "num_per_page": max(1, min(100, num)), "cursor": cursor or "*"}
    langs = languages or ["all"]
    for i, l in enumerate(langs):
        params[f"languages[{i}]"] = l
    if day_range is not None:
        params["day_range"] = day_range
    if date_from and date_to:
        params["date_range_start"], params["date_range_end"] = date_from, date_to
    if include_offtopic:
        params["filter_offtopic_activity"] = "false"
    summary, out, cur = None, [], params["cursor"]
    for _ in range(max(1, max_pages)):
        params["cursor"] = cur
        d = web.api("IUserReviewsService", "GetAppReviews", 1, params).get("response", {})
        if summary is None:
            summary = d.get("query_summary")
        rows = d.get("reviews") or []
        for r in rows:
            a = r.get("author") or {}
            item = {"id": r.get("recommendationid"), "voted_up": r.get("voted_up"), "language": r.get("language"),
                    "created": r.get("timestamp_created"),
                    "created_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r.get("timestamp_created") or 0)),
                    "updated": r.get("timestamp_updated"), "votes_up": r.get("votes_up"), "votes_funny": r.get("votes_funny"),
                    "comments": r.get("comment_count"), "steam_purchase": r.get("steam_purchase"),
                    "free": r.get("received_for_free"), "early_access": r.get("written_during_early_access"),
                    "refunded": r.get("refunded"), "deck": r.get("primarily_steam_deck"),
                    "author_steamid": a.get("steamid"), "playtime_at_review_h": round((a.get("playtime_at_review") or 0) / 60, 1),
                    "playtime_total_h": round((a.get("playtime_forever") or 0) / 60, 1),
                    "text": (r.get("review") or "")[:text_limit],
                    "developer_response": r.get("developer_response"), "dev_responded": r.get("timestamp_dev_responded"),
                    "url": f"https://steamcommunity.com/profiles/{a.get('steamid')}/recommended/{appid}/"}
            if r.get("hardware"):
                item["hardware"] = r["hardware"]
            if unanswered_only and item["developer_response"]:
                continue
            out.append(item)
        nxt = d.get("cursor")
        if not rows or not nxt or nxt == cur:
            cur = nxt
            break
        cur = nxt
    return {"appid": appid, "summary": summary, "count": len(out), "next_cursor": cur, "reviews": out}


def players(appid: int) -> dict:
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        d = web.api("ISteamUserStats", "GetNumberOfCurrentPlayers", 1, {"appid": appid}).get("response", {})
    except web.SteamHTTPError as e:
        if e.status == 404 and '"result":42' in e.body:
            return {"appid": appid, "player_count": None, "result": 42, "at": at,
                    "note": "no player data (unreleased, or not launched through Steam yet)"}
        raise
    return {"appid": appid, "player_count": d.get("player_count"), "result": d.get("result"), "at": at}


def achievements_global(appid: int) -> list[dict]:
    d = web.api("ISteamUserStats", "GetGlobalAchievementPercentagesForApp", 2, {"gameid": appid})
    return (d.get("achievementpercentages") or {}).get("achievements", [])


def steamspy(appid: int) -> dict:
    """Third-party estimates (owners range, CCU yesterday, playtime). Not Valve data."""
    d = web.get_json("https://steamspy.com/api.php", params={"request": "appdetails", "appid": appid})
    d["_source"] = "steamspy.com estimates (third party)"
    return d
