"""Community hub (discussions) and news/events reads. All public, no login.

Steam has NO write API for discussions or announcements: posting is a browser job (the
Steamworks/community session of a developer account). These readers tell the agent WHAT to answer.
"""
from __future__ import annotations

import html
import re
import time

from . import web

EVENTS = "https://store.steampowered.com/events/ajaxgetpartnereventspageable/"
NEWS = "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"


def _text(fragment: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    s = re.sub(r"</(p|div|li|blockquote)>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ")
    return re.sub(r"\n{3,}", "\n\n", "\n".join(ln.strip() for ln in s.splitlines())).strip()


def _iso(ts: int | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None


def discussions(appid: int, forum_url: str | None = None, page: int = 1) -> list[dict]:
    """Topics of an app's General discussions (or any forum URL), newest activity first."""
    url = forum_url or f"{web.COMMUNITY}/app/{appid}/discussions/"
    page_html = web.get_text(url, params={"l": "english", "fp": page})
    if not re.search(r"forum_topics|forum_topic_overlay|apphub_", page_html):
        raise web.SteamHTTPError(200, url, "unexpected page (no forum topics)")
    out = []
    for chunk in page_html.split('class="forum_topic ')[1:]:
        flags = chunk.split('"', 1)[0]
        m = re.search(r'data-gidforumtopic="(\d+)"', chunk)
        u = re.search(r'class="forum_topic_overlay" href="([^"]+)"', chunk)
        if not (m and u):
            continue
        ts = re.search(r'forum_topic_lastpost"[^>]*data-timestamp="(\d+)"', chunk)
        rc = re.search(r"forum_icon_Comments\.png\">\s*([\d,]+)", chunk)
        name = re.search(r'class="forum_topic_name[^"]*">(.*?)</div>', chunk, re.S)
        op = re.search(r'class="forum_topic_op">(.*?)</div>', chunk, re.S)
        tip = html.unescape(re.search(r'data-tooltip-forum="([^"]*)"', chunk).group(1)) if 'data-tooltip-forum' in chunk else ""
        last_by = re.search(r"Last post:\s*<span class=\"topic_hover_data\">(.*?)</span>", tip)
        preview = re.search(r'topic_hover_text">(.*?)</div>', tip, re.S)
        t = int(ts.group(1)) if ts else None
        out.append({
            "topic_id": m.group(1), "url": u.group(1), "title": _text(name.group(1)) if name else "",
            "author": _text(op.group(1)) if op else "", "replies": int(rc.group(1).replace(",", "")) if rc else 0,
            "last_post_ts": t, "last_post_iso": _iso(t), "last_post_by": _text(last_by.group(1)) if last_by else None,
            "locked": "locked" in flags, "sticky": "sticky" in flags, "preview": _text(preview.group(1))[:300] if preview else "",
        })
    return out


def topic(url: str, page: int | None = None) -> dict:
    """One discussion thread: opening post and the replies on the requested page (15 per page; default = last)."""
    base = url.split("?")[0]
    first = web.get_text(base, params={"l": "english"})
    title = re.search(r'class="topic" id="forum_op_topic_\d+">(.*?)</div>', first, re.S)
    op_body = re.search(r'class="content" id="forum_op_content_\d+">(.*?)</div>\s*<div class="forum_op_footer', first, re.S)
    op_author = re.search(r'class="hoverunderline forum_op_author[^"]*"[^>]*>(.*?)<span', first, re.S)
    op_ts = re.search(r'forum_op_header.*?data-timestamp="(\d+)"', first, re.S)
    total = re.search(r'id="commentthread_ForumTopic_\d+_\d+_\d+_pagetotal">([\d,]+)<', first)
    n_replies = int(total.group(1).replace(",", "")) if total else None
    locked = bool(re.search(r"forum_topic_locked|This topic has been locked", first))
    pages = max(1, -(-(n_replies or 0) // 15))
    want = page or pages
    doc = first if want == 1 else web.get_text(base, params={"l": "english", "ctp": want})
    posts = []
    for c in doc.split('class="commentthread_comment ')[1:]:
        cid = re.search(r'id="comment_(\d+)"', c)
        author = re.search(r"commentthread_author_link[^>]*>\s*<bdi>(.*?)<span", c, re.S)
        prof = re.search(r'commentthread_author_link[^"]*" href="([^"]+)"', c)
        ts = re.search(r'commentthread_comment_timestamp"[^>]*data-timestamp="(\d+)"', c)
        body = re.search(r'commentthread_comment_text" id="comment_content_\d+">(.*?)</div>', c, re.S)
        t = int(ts.group(1)) if ts else None
        posts.append({"comment_id": cid.group(1) if cid else None, "author": _text(author.group(1)) if author else "",
                      "profile": prof.group(1) if prof else None,
                      "developer": bool(re.search(r"commentthread_author_developer|commentthread_workshop_authorbadge", c)),
                      "ts": t, "iso": _iso(t), "text": _text(body.group(1)) if body else ""})
    t0 = int(op_ts.group(1)) if op_ts else None
    return {"url": base, "title": _text(title.group(1)) if title else "", "locked": locked,
            "op": {"author": _text(op_author.group(1)) if op_author else "", "ts": t0, "iso": _iso(t0),
                   "text": _text(op_body.group(1)) if op_body else ""},
            "replies_total": n_replies, "page": want, "pages": pages, "posts": posts,
            "last_post_is_developer": posts[-1]["developer"] if posts else False}


def waiting(appid: int, grace_minutes: int = 30, max_age_days: int = 14, max_fetch: int = 10,
            since: dict | None = None) -> list[dict]:
    """Threads waiting for a developer answer: last post by a player, older than the grace period,
    not locked. `since` maps topic_id -> last handled timestamp (cursor) to skip handled threads."""
    now = int(time.time())
    out, fetched = [], 0
    for t in discussions(appid):
        ts = t["last_post_ts"] or 0
        if t["locked"] or ts < now - max_age_days * 86400 or ts > now - grace_minutes * 60:
            continue
        if since and int(since.get(t["topic_id"], 0) or 0) >= ts:
            continue
        if fetched >= max_fetch:
            break
        fetched += 1
        try:
            th = topic(t["url"])
        except Exception:  # noqa: BLE001
            continue
        if th["locked"]:
            continue
        last_dev = th["posts"][-1]["developer"] if th["posts"] else False
        if last_dev:
            continue
        last = th["posts"][-1] if th["posts"] else {"author": th["op"]["author"], "text": th["op"]["text"]}
        out.append({**t, "last_post_by": last["author"], "last_text": last["text"][:600], "op_text": th["op"]["text"][:600]})
    return sorted(out, key=lambda x: x["last_post_ts"] or 0)


def news(appid: int, count: int = 10, source: str = "events") -> list[dict]:
    """Published announcements. 'events' = the store's own events feed (what the Steam page shows; the
    news API is known to miss some posts); falls back to ISteamNews/GetNewsForApp."""
    if source == "events":
        try:
            d = web.get_json(EVENTS, params={"clan_accountid": 0, "appid": appid, "offset": 0, "count": count,
                                             "l": "english"})
            out = []
            for ev in d.get("events") or []:
                b = ev.get("announcement_body") or {}
                if str(ev.get("published")) != "1" or str(ev.get("hidden")) == "1":
                    continue
                ts = int(b.get("posttime") or ev.get("rtime32_start_time") or 0)
                out.append({"gid": str(b.get("gid") or ""), "event_gid": str(ev.get("gid") or ""),
                            "title": b.get("headline") or ev.get("event_name") or "", "date": ts, "iso": _iso(ts),
                            "event_type": ev.get("event_type"), "unlisted": str(ev.get("unlisted")) == "1",
                            "url": f"{web.COMMUNITY}/games/{appid}/announcements/detail/{b.get('gid')}",
                            "body": (b.get("body") or "")[:4000], "source": "store events feed"})
            return out
        except Exception:  # noqa: BLE001
            pass
    d = web.get_json(NEWS, params={"appid": appid, "count": count, "maxlength": 0})
    return [{"gid": n.get("gid"), "title": n.get("title"), "date": n.get("date"), "iso": _iso(n.get("date")),
             "url": n.get("url"), "feed": n.get("feedlabel"), "author": n.get("author"),
             "body": (n.get("contents") or "")[:4000], "source": "ISteamNews/GetNewsForApp"}
            for n in (d.get("appnews") or {}).get("newsitems", [])]
