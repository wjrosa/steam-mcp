"""Sales through IPartnerFinancialsService (needs a key from a Steamworks group with the Financial API)."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

from . import config, partner


def _key() -> config.KeyProfile:
    cfg = config.get()
    name = cfg.financial_key
    if not name:
        raise partner.PartnerError("No Financial API key: set financial_key in the config (a key profile from a "
                                   "Steamworks group with the Financial API enabled), or STEAM_FINANCIAL_KEY.")
    return cfg.key_for(profile=name)


def changed_dates(highwatermark: int = 0) -> dict:
    kp = _key()
    b = partner.body(partner.run(kp, [partner.make_request("IPartnerFinancialsService", "GetChangedDatesForPartner", 1,
                                                           {"highwatermark": highwatermark})])[0])
    return (b or {}).get("response", b)


def _f(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def detailed_sales(day: str, max_pages: int = 50) -> tuple[list[dict], dict]:
    """All rows for one date (YYYY-MM-DD), following highwatermark_id paging. Returns (rows, names)."""
    kp = _key()
    rows: list[dict] = []
    names: dict = {"apps": {}, "packages": {}}
    hw = "0"
    for _ in range(max_pages):
        b = partner.body(partner.run(kp, [partner.make_request(
            "IPartnerFinancialsService", "GetDetailedSales", 1,
            {"date": day.replace("-", "/"), "highwatermark_id": hw})])[0])
        r = (b or {}).get("response", {})
        res = r.get("results") or []
        rows.extend(res)
        for a in r.get("app_info") or []:
            names["apps"][str(a.get("appid"))] = a.get("app_name")
        for p in r.get("package_info") or []:
            names["packages"][str(p.get("packageid"))] = p.get("package_name")
        mx = str(r.get("max_id") or "")
        if not res or not mx or mx == hw:
            break
        hw = mx
    return rows, names


def sales(date_from: str, date_to: str | None = None, appids: list[int] | None = None,
          packageids: list[int] | None = None, group_by: str = "app", include_microtxn: bool = True,
          include_rows: bool = False) -> dict:
    """Net/gross sales between two dates (inclusive), grouped by app|package|date|country|platform|type."""
    d0 = dt.date.fromisoformat(date_from)
    d1 = dt.date.fromisoformat(date_to) if date_to else d0
    if (d1 - d0).days > 92:
        raise ValueError("at most 93 days per call")
    want_apps = {str(a) for a in appids or []}
    want_pkgs = {str(p) for p in packageids or []}
    groups: dict = defaultdict(lambda: {"gross_usd": 0.0, "net_usd": 0.0, "returns_usd": 0.0, "tax_usd": 0.0,
                                        "units": 0, "returned_units": 0, "activations": 0, "rows": 0})
    names: dict = {"apps": {}, "packages": {}}
    kept = []
    day = d0
    while day <= d1:
        rows, nm = detailed_sales(day.isoformat())
        names["apps"].update(nm["apps"])
        names["packages"].update(nm["packages"])
        for x in rows:
            if not include_microtxn and str(x.get("line_item_type")) == "MicroTxn":
                continue
            ids = {str(x.get("primary_appid")), str(x.get("appid"))}
            if (want_apps or want_pkgs) and not (ids & want_apps or str(x.get("packageid")) in want_pkgs):
                continue
            key = {"app": str(x.get("primary_appid") or x.get("appid")), "package": str(x.get("packageid")),
                   "date": str(x.get("date")), "country": str(x.get("country_code")), "platform": str(x.get("platform")),
                   "type": str(x.get("line_item_type"))}.get(group_by, str(x.get("primary_appid")))
            g = groups[key]
            g["gross_usd"] += _f(x.get("gross_sales_usd"))
            g["net_usd"] += _f(x.get("net_sales_usd"))
            g["returns_usd"] += _f(x.get("gross_returns_usd"))
            g["tax_usd"] += _f(x.get("net_tax_usd"))
            g["units"] += int(_f(x.get("net_units_sold")))
            g["returned_units"] += int(_f(x.get("gross_units_returned")))
            g["activations"] += int(_f(x.get("gross_units_activated")))
            g["rows"] += 1
            if include_rows:
                kept.append(x)
        day += dt.timedelta(days=1)
    out_groups = {}
    for k, v in sorted(groups.items(), key=lambda kv: -kv[1]["net_usd"]):
        v = {**v, **{f: round(v[f], 2) for f in ("gross_usd", "net_usd", "returns_usd", "tax_usd")}}
        if group_by == "app":
            v["name"] = names["apps"].get(k)
        elif group_by == "package":
            v["name"] = names["packages"].get(k)
        out_groups[k] = v
    tot = {f: round(sum(g[f] for g in out_groups.values()), 2) for f in ("gross_usd", "net_usd", "returns_usd", "tax_usd")}
    tot["units"] = sum(g["units"] for g in out_groups.values())
    res = {"from": d0.isoformat(), "to": d1.isoformat(), "group_by": group_by, "totals": tot, "groups": out_groups,
           "note": "net_usd = after returns and taxes, before Valve's revenue share. MicroTxn rows are in-game purchases."}
    if include_rows:
        res["rows"] = kept[:2000]
    return res
