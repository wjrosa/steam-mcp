"""steamcmd: forced PICS reads (what Steam is really serving) and SteamPipe uploads.

PICS reads use their OWN steamcmd install (config steamcmd.pics_dir, bootstrapped on first use), so
a read never fights an upload for the single-instance lock of the builder's steamcmd. If steamcmd
cannot run, the third-party mirror api.steamcmd.net is used and labelled (it can lag by hours).
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path

from . import config, vdf, web

STEAMCMD_ZIP = "https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip"
STEAMCMD_TGZ = "https://steamcdn-a.akamaihd.net/client/installer/steamcmd_linux.tar.gz"
MIRROR = "https://api.steamcmd.net/v1/info/{}"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class SteamCmdError(Exception):
    pass


# --------------------------------------------------------------------------- process helpers
def _exe_busy(exe: Path) -> list[int]:
    """PIDs of running processes whose image is exactly this steamcmd (one instance per install dir)."""
    target = str(exe.resolve()).lower()
    pids = []
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        try:
            out = subprocess.run(["tasklist", "/fi", f"imagename eq {exe.name}", "/fo", "csv", "/nh"],
                                 capture_output=True, text=True, timeout=20, creationflags=NOWIN).stdout
        except Exception:  # noqa: BLE001
            return []
        k32 = ctypes.windll.kernel32
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) < 2 or not parts[1].strip('"').isdigit():
                continue
            pid = int(parts[1].strip('"'))
            h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                continue
            try:
                buf = ctypes.create_unicode_buffer(1024)
                n = wintypes.DWORD(1024)
                if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) and buf.value.lower() == target:
                    pids.append(pid)
            finally:
                k32.CloseHandle(h)
    else:
        try:
            out = subprocess.run(["pgrep", "-f", str(exe)], capture_output=True, text=True, timeout=10).stdout
            pids = [int(x) for x in out.split()]
        except Exception:  # noqa: BLE001
            pass
    return pids


def pics_exe() -> Path:
    s = config.get().steamcmd
    if s.get("pics_exe"):
        return Path(s["pics_exe"])
    d = Path(s["pics_dir"])
    return d / ("steamcmd.exe" if os.name == "nt" else "steamcmd.sh")


PICS_NAME = "steammcp-pics.exe"


def ensure_pics_steamcmd() -> Path:
    """The PICS steamcmd, run under its own image name on Windows: release/upload scripts treat ANY
    'steamcmd' process as 'a peer is uploading, stop', so a read-only PICS check must not look like one."""
    exe = _ensure_base()
    if os.name != "nt" or config.get().steamcmd.get("pics_exe"):
        return exe
    alias = exe.parent / PICS_NAME
    if not alias.exists() or alias.stat().st_mtime < exe.stat().st_mtime:
        import shutil
        shutil.copy2(exe, alias)
    return alias


def _ensure_base() -> Path:
    exe = pics_exe()
    if exe.exists():
        return exe
    if config.get().steamcmd.get("pics_exe"):
        raise SteamCmdError(f"steamcmd.pics_exe {exe} does not exist")
    exe.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        r = web.request("GET", STEAMCMD_ZIP, follow=True)
        zipfile.ZipFile(io.BytesIO(r.content)).extractall(exe.parent)
    else:
        import tarfile
        r = web.request("GET", STEAMCMD_TGZ, follow=True)
        tarfile.open(fileobj=io.BytesIO(r.content), mode="r:gz").extractall(exe.parent)  # noqa: S202
    # first run self-updates (~40 MB); quit right away
    subprocess.run([str(exe), "+quit"], capture_output=True, timeout=600, creationflags=NOWIN)
    return exe


# --------------------------------------------------------------------------- PICS
def _branches(app: dict) -> dict:
    depots = vdf.ci_get(app, "depots", {}) or {}
    br = vdf.ci_get(depots, "branches", {}) or {}
    out = {}
    for name, b in br.items():
        if not isinstance(b, dict):
            continue
        row = {k: b[k] for k in b if not isinstance(b[k], dict)}
        for t in ("timeupdated", "timebuildupdated"):
            if row.get(t, "").isdigit():
                row[t + "_iso"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(row[t])))
        out[name] = row
    return out


def _summary(appid: int, app: dict, source: str, full: bool) -> dict:
    common = vdf.ci_get(app, "common", {}) or {}
    depots = vdf.ci_get(app, "depots", {}) or {}
    out = {
        "appid": appid, "source": source,
        "name": common.get("name"), "type": common.get("type"),
        "release_state": common.get("releasestate"), "steam_release_date": common.get("steam_release_date"),
        "review_percentage": common.get("review_percentage"), "review_score": common.get("review_score"),
        "branches": _branches(app),
        "depots": {k: {"name": v.get("name"), "manifests": {m: (x.get("gid") if isinstance(x, dict) else x)
                                                           for m, x in (vdf.ci_get(v, "manifests", {}) or {}).items()}}
                   for k, v in depots.items() if k.isdigit() and isinstance(v, dict)},
    }
    if full:
        out["raw"] = app
    return out


def pics(appid: int, full: bool = False, allow_mirror: bool = True) -> dict:
    """Forced PICS read of one app (+app_info_update 1). Falls back to the api.steamcmd.net mirror."""
    errors = []
    try:
        exe = ensure_pics_steamcmd()
        if _exe_busy(exe):
            raise SteamCmdError(f"the PICS steamcmd ({exe}) is busy")
        p = subprocess.run([str(exe), "+login", "anonymous", "+app_info_update", "1", "+app_info_print", str(appid),
                            "+quit"], capture_output=True, timeout=240, creationflags=NOWIN)
        text = p.stdout.decode("utf-8", "replace")
        app = vdf.find_block(text, str(appid))
        if app:
            return _summary(appid, app, "steamcmd PICS (forced, +app_info_update 1)", full)
        errors.append("steamcmd printed no app block (unknown app, or no access anonymously)")
    except Exception as e:  # noqa: BLE001
        errors.append(f"steamcmd: {e}")
    if not allow_mirror:
        raise SteamCmdError("; ".join(errors))
    d = web.get_json(MIRROR.format(appid))
    app = (d.get("data") or {}).get(str(appid))
    if not app:
        raise SteamCmdError("; ".join(errors) + f"; mirror has no data for {appid}")
    out = _summary(appid, app, "api.steamcmd.net mirror (third party, may lag by hours)", full)
    out["steamcmd_error"] = "; ".join(errors)
    return out


def live_build(appid: int, branch: str = "public", allow_mirror: bool = True) -> dict:
    s = pics(appid, allow_mirror=allow_mirror)
    b = s["branches"].get(branch) or s["branches"].get(branch.lower())
    return {"appid": appid, "branch": branch, "buildid": (b or {}).get("buildid"),
            "timeupdated_iso": (b or {}).get("timeupdated_iso"), "source": s["source"],
            "branches": sorted(s["branches"]), **({"steamcmd_error": s["steamcmd_error"]} if "steamcmd_error" in s else {})}


# --------------------------------------------------------------------------- uploads
def _jobs_dir() -> Path:
    d = config.get().cache_dir / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def inspect_build_script(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        raise SteamCmdError(f"{p} does not exist")
    text = p.read_text(encoding="utf-8-sig", errors="replace")
    data = vdf.loads(text)
    ab = vdf.ci_get(data, "AppBuild") or vdf.ci_get(data, "appbuild") or {}
    if not ab:
        raise SteamCmdError(f"{p} has no AppBuild block")
    return {"path": str(p), "appid": vdf.ci_get(ab, "AppID"), "desc": vdf.ci_get(ab, "Desc"),
            "setlive": vdf.ci_get(ab, "SetLive", ""), "preview": vdf.ci_get(ab, "Preview", "0"),
            "content_root": vdf.ci_get(ab, "ContentRoot"), "build_output": vdf.ci_get(ab, "BuildOutput"),
            "depots": vdf.ci_get(ab, "Depots", {})}


def upload(script: str, account: str | None = None, exe: str | None = None, preview: bool = False) -> dict:
    cfg = config.get()
    s = cfg.steamcmd
    exe_p = Path(exe or s.get("builder_exe") or "")
    if not exe_p.name or not exe_p.exists():
        raise SteamCmdError("no builder steamcmd: set steamcmd.builder_exe in the config (its cached login is used)")
    acct = account or s.get("builder_account")
    if not acct:
        raise SteamCmdError("no builder account: pass account or set steamcmd.builder_account")
    info = inspect_build_script(script)
    sl = (info["setlive"] or "").strip().lower()
    if sl in ("default", "public") and cfg.protect_default_branch:
        raise SteamCmdError(f"{script} sets the build live on '{info['setlive']}'. {cfg.promote_note}")
    busy = _exe_busy(exe_p)
    if busy:
        raise SteamCmdError(f"the builder steamcmd is already running (pid {busy}); one instance per install. Retry later.")
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    log = _jobs_dir() / f"{jid}.log"
    args = [str(exe_p), "+login", acct]
    if preview:
        args += ["+run_app_build", "-preview", str(Path(script).resolve())]
    else:
        args += ["+run_app_build", str(Path(script).resolve())]
    args += ["+quit"]
    flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | NOWIN) if os.name == "nt" else 0
    with open(log, "wb") as fh:
        proc = subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                cwd=str(exe_p.parent), creationflags=flags, start_new_session=os.name != "nt")
    meta = {"job": jid, "pid": proc.pid, "log": str(log), "script": info, "account": acct, "exe": str(exe_p),
            "started": time.time(), "preview": preview}
    (_jobs_dir() / f"{jid}.json").write_text(json.dumps(meta), encoding="utf-8")
    return {"job": jid, "pid": proc.pid, "log": str(log), "appid": info["appid"], "setlive": info["setlive"],
            "note": "Runs detached. Poll build_upload_status; a first login on a new machine may wait for Steam Guard."}


def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def upload_status(job: str | None = None, tail: int = 25) -> dict:
    d = _jobs_dir()
    if not job:
        jobs = sorted(d.glob("*.json"), reverse=True)[:10]
        return {"jobs": [json.loads(j.read_text(encoding="utf-8")) | {"running": _alive(json.loads(
            j.read_text(encoding="utf-8"))["pid"])} for j in jobs]}
    f = d / f"{job}.json"
    if not f.exists():
        raise SteamCmdError(f"unknown upload job {job}")
    meta = json.loads(f.read_text(encoding="utf-8"))
    text = Path(meta["log"]).read_text(encoding="utf-8", errors="replace") if Path(meta["log"]).exists() else ""
    running = _alive(meta["pid"])
    m = re.search(r"Successfully finished App(?:ID)?\s*(\d+)\s*build\s*\(BuildID\s*(\d+)\)", text, re.I)
    fail = re.search(r"(ERROR!.*|Failed.*|Login Failure.*|Invalid Password.*|Steam Guard.*)", text)
    status = "running" if running else ("succeeded" if m else "failed")
    return {"job": job, "status": status, "buildid": m.group(2) if m else None,
            "error": fail.group(1).strip() if (fail and not m) else None,
            "elapsed_s": int(time.time() - meta["started"]), "tail": text.splitlines()[-tail:], "log": meta["log"]}
