"""Publisher Web API (partner.steam-api.com) through a key profile.

Local profiles send the request from here. SSH profiles run the request ON the key's host, because
publisher keys are normally IP-allowlisted to a game server: a tiny bootstrap is passed on the
command line and the real script (with the requests) goes over stdin, so there is no command-line
length limit and nothing is written on the server. The key is read there and redacted from
everything that comes back. One SSH round trip can carry many requests (batch).
"""
from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from . import config, web

PARTNER = "https://partner.steam-api.com"
MARK = "STEAMMCP "


class PartnerError(Exception):
    pass


# --------------------------------------------------------------------------- request objects
def make_request(iface: str, method: str, version: int, params: dict | None = None,
                 http_method: str = "GET") -> dict:
    return {"url": f"{PARTNER}/{iface}/{method}/v{version}/", "method": http_method.upper(),
            "params": web.flatten_params(params), "name": f"{iface}/{method}/v{version}"}


def _decode(body: str) -> Any:
    try:
        return json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return body


# --------------------------------------------------------------------------- local transport
def _local_key(kp: config.KeyProfile) -> str:
    s = kp.spec
    key = None
    if s.get("env"):
        key = os.environ.get(s["env"])
    if not key and s.get("key_file"):
        p = Path(config.expand(s["key_file"]))
        if p.exists():
            key = p.read_text(encoding="utf-8-sig").strip()
    if not key and s.get("env_file"):
        key = config.read_env_file(Path(config.expand(s["env_file"])), s.get("env_key", "STEAM_WEB_API_KEY"))
    if not key:
        raise PartnerError(f"key profile {kp.name!r}: no key found ({kp.public()['source']})")
    return key.strip()


def _run_local(kp: config.KeyProfile, reqs: list[dict]) -> list[dict]:
    key = _local_key(kp)
    out = []
    for r in reqs:
        pairs = [("key", key), *r["params"]]
        try:
            if r["method"] == "GET":
                resp = web.request("GET", r["url"], params=pairs)
            else:
                resp = web.request("POST", r["url"], data=pairs)
            body = resp.text.replace(key, "<key>")
            out.append({"name": r["name"], "http": resp.status_code, "body": _decode(body)})
        except Exception as e:  # noqa: BLE001
            out.append({"name": r["name"], "http": 0, "error": str(e).replace(key, "<key>")})
    return out


# --------------------------------------------------------------------------- ssh transport
# The script arrives on stdin. Bound the read: when the local ssh dies mid-call (timeout, the client
# closing), the remote cmd.exe can keep the pipe open and an unbounded ReadToEnd waits forever.
# One box collected 132 such idle shells in 11 days (~6.6 GB of commit).
# ([Console]::In.ReadToEndAsync blocks like ReadToEnd in PowerShell 5.1, so read the raw stream.)
_PS_BOOT = ("$i=[Console]::OpenStandardInput(); $m=New-Object IO.MemoryStream; $b=New-Object byte[] 65536; "
            "while ($true) { $t=$i.ReadAsync($b,0,65536); if (-not $t.Wait(120000)) { exit 3 }; "
            "if ($t.Result -le 0) { break }; $m.Write($b,0,$t.Result) }; "
            "$s=[Text.Encoding]::UTF8.GetString($m.ToArray()).TrimStart([char]0xFEFF); & ([scriptblock]::Create($s))")

_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$job = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__JOB__')) | ConvertFrom-Json
$key = $null
function Emit($h) { 'STEAMMCP ' + ($h | ConvertTo-Json -Compress -Depth 6) }
try {
  if ($job.key_file) { $key = (Get-Content -LiteralPath $job.key_file -Raw).Trim() }
  else {
    $pat = '^\s*(export\s+)?' + [regex]::Escape($job.env_key) + '\s*='
    $line = Get-Content -LiteralPath $job.env_file | Where-Object { $_ -match $pat } | Select-Object -First 1
    if (-not $line) { Emit @{ ok = $false; error = "$($job.env_key) not found in $($job.env_file)" }; return }
    $key = ($line -replace $pat, '').Trim().Trim('"').Trim("'")
  }
  $results = @()
  foreach ($r in $job.requests) {
    $pairs = @('key=' + [uri]::EscapeDataString($key))
    foreach ($p in $r.params) { $pairs += [uri]::EscapeDataString([string]$p[0]) + '=' + [uri]::EscapeDataString([string]$p[1]) }
    $q = $pairs -join '&'
    $code = 0; $text = ''; $err = ''
    try {
      if ($r.method -eq 'GET') { $wr = [Net.HttpWebRequest]::Create($r.url + '?' + $q); $wr.Method = 'GET' }
      else {
        $wr = [Net.HttpWebRequest]::Create($r.url); $wr.Method = 'POST'
        $wr.ContentType = 'application/x-www-form-urlencoded'
        $b = [Text.Encoding]::UTF8.GetBytes($q); $wr.ContentLength = $b.Length
        $st = $wr.GetRequestStream(); $st.Write($b, 0, $b.Length); $st.Close()
      }
      $wr.Timeout = 90000; $wr.UserAgent = 'steam-mcp/0.1'
      try { $resp = $wr.GetResponse() } catch [Net.WebException] { $resp = $_.Exception.Response; if (-not $resp) { throw } }
      $code = [int]$resp.StatusCode
      $text = (New-Object IO.StreamReader($resp.GetResponseStream(), [Text.Encoding]::UTF8)).ReadToEnd()
      $resp.Close()
    } catch { $err = "$($_.Exception.Message)" }
    if ($key) { $text = $text.Replace($key, '<key>'); $err = $err.Replace($key, '<key>') }
    $results += @{ name = $r.name; http = $code; error = $err
                   body_b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($text)) }
  }
  Emit @{ ok = $true; results = $results }
} catch {
  $m = "$($_.Exception.Message)"; if ($key) { $m = $m.Replace($key, '<key>') }
  Emit @{ ok = $false; error = $m }
}
"""


def _sh_script(job: dict) -> str:
    q = shlex.quote
    if job.get("key_file"):
        read = f"KEY=$(tr -d '\\r\\n' < {q(job['key_file'])})"
    else:
        read = (f"KEY=$(grep -E '^[[:space:]]*(export[[:space:]]+)?{job['env_key']}[[:space:]]*=' {q(job['env_file'])}"
                " | head -n1 | cut -d= -f2- | tr -d '\\r' | sed -e 's/^[[:space:]\"'\\'']*//' -e 's/[[:space:]\"'\\'']*$//')")
    lines = ["set -u", read, 'if [ -z "$KEY" ]; then echo "STEAMMCP {\\"ok\\":false,\\"error\\":\\"key not found\\"}"; exit 0; fi',
             'red() { sed "s/$KEY/<key>/g"; }', 'printf "STEAMMCP_BEGIN\\n"']
    for r in job["requests"]:
        args = " ".join(f"--data-urlencode {q(k + '=' + v)}" for k, v in r["params"])
        get = "-G " if r["method"] == "GET" else ""
        lines.append(f"printf 'STEAMMCP_REQ %s\\n' {q(r['name'])}")
        lines.append(f"curl -sS -m 90 {get}-o /tmp/.steammcp.$$ -w 'STEAMMCP_HTTP %{{http_code}}\\n' "
                     f"--data-urlencode \"key=$KEY\" {args} {q(r['url'])} 2>&1 | red")
        lines.append("printf 'STEAMMCP_BODY '; red < /tmp/.steammcp.$$ | base64 | tr -d '\\n'; printf '\\n'; rm -f /tmp/.steammcp.$$")
    lines.append('printf "STEAMMCP_END\\n"')
    return "\n".join(lines) + "\n"


def _run_ssh(kp: config.KeyProfile, reqs: list[dict], timeout: int = 180) -> list[dict]:
    s = kp.spec
    host = s["ssh"]
    shell = s.get("shell", "powershell")
    job = {"env_file": s.get("env_file"), "env_key": s.get("env_key", "STEAM_WEB_API_KEY"),
           "key_file": s.get("key_file"), "requests": reqs}
    ssh = [s.get("ssh_exe", "ssh"), "-o", "ConnectTimeout=20", "-o", "BatchMode=yes", *s.get("ssh_args", []), host]
    if shell == "powershell":
        enc = base64.b64encode(_PS_BOOT.encode("utf-16-le")).decode()
        cmd = ssh + [f"powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {enc}"]
        stdin = _PS_SCRIPT.replace("__JOB__", base64.b64encode(json.dumps(job).encode()).decode())
    else:
        cmd = ssh + ["sh -s"]
        stdin = _sh_script(job)
    try:
        p = subprocess.run(cmd, input=stdin.encode("utf-8"), capture_output=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as e:
        raise PartnerError(f"ssh {host}: no answer in {timeout}s") from e
    except FileNotFoundError as e:
        raise PartnerError("ssh client not found") from e
    out = p.stdout.decode("utf-8", "replace")
    if shell == "powershell":
        line = next((ln for ln in reversed(out.splitlines()) if ln.startswith(MARK)), None)
        if not line:
            err = p.stderr.decode("utf-8", "replace").strip()[-600:]
            raise PartnerError(f"ssh {host}: no result (exit {p.returncode}). {err}")
        res = json.loads(line[len(MARK):])
        if not res.get("ok"):
            raise PartnerError(f"on {host}: {res.get('error')}")
        rows = res.get("results") or []
        if isinstance(rows, dict):
            rows = [rows]
        outl = []
        for row in rows:
            body = base64.b64decode(row.get("body_b64") or "").decode("utf-8", "replace")
            item = {"name": row.get("name"), "http": row.get("http"), "body": _decode(body)}
            if row.get("error"):
                item["error"] = row["error"]
            outl.append(item)
        return outl
    # sh
    if "STEAMMCP {" in out:
        raise PartnerError(f"on {host}: {out.split('STEAMMCP ', 1)[1].strip()}")
    outl, cur = [], None
    for ln in out.splitlines():
        if ln.startswith("STEAMMCP_REQ "):
            cur = {"name": ln[13:].strip(), "http": 0}
            outl.append(cur)
        elif ln.startswith("STEAMMCP_HTTP ") and cur is not None:
            cur["http"] = int(ln.split()[1] or 0)
        elif ln.startswith("STEAMMCP_BODY ") and cur is not None:
            cur["body"] = _decode(base64.b64decode(ln[14:].strip() or b"").decode("utf-8", "replace"))
        elif cur is not None and ln.strip() and not ln.startswith("STEAMMCP_"):
            cur["error"] = (cur.get("error", "") + ln.strip())[:400]
    if not outl:
        raise PartnerError(f"ssh {host}: no result (exit {p.returncode}) {p.stderr.decode('utf-8', 'replace')[-400:]}")
    return outl


# --------------------------------------------------------------------------- public entry points
def run(kp: config.KeyProfile, reqs: list[dict]) -> list[dict]:
    if not reqs:
        return []
    if not kp.remote:
        return _run_local(kp, reqs)
    read_only = all(r["method"] == "GET" for r in reqs)
    try:
        return _run_ssh(kp, reqs, timeout=75 if read_only else 150)
    except PartnerError as e:
        # an SSH session that hangs (seen once on the Dragona box: a 3 s call never answered) is retried
        # ONCE for reads only; a write is never re-sent blindly (it may have happened).
        if read_only and ("no answer" in str(e) or "no result" in str(e)):
            return _run_ssh(kp, reqs, timeout=75)
        raise


def call(kp: config.KeyProfile, iface: str, method: str, version: int | None = None, params: dict | None = None,
         http_method: str | None = None) -> dict:
    """One publisher call. Version/HTTP method default to what the key's API list says."""
    if version is None or http_method is None:
        m = find_method(kp, iface, method)
        if m:
            version = version or m["version"]
            http_method = http_method or m.get("httpmethod", "GET")
    res = run(kp, [make_request(iface, method, version or 1, params, http_method or "GET")])[0]
    return res


def body(res: dict) -> Any:
    """Body of a result or a clear error. Steam often answers HTTP 200 with {"response":{}} on bad input."""
    if res.get("error") and not res.get("body"):
        raise PartnerError(f"{res.get('name')}: {res['error']}")
    if res.get("http") == 403:
        raise PartnerError(f"{res.get('name')}: HTTP 403 - this key is not allowed for that app/method "
                           "(a publisher key only covers the apps of its own Steamworks group)")
    if res.get("http") and res["http"] >= 400:
        raise PartnerError(f"{res.get('name')}: HTTP {res['http']}: {str(res.get('body'))[:400]}")
    return res.get("body")


# --------------------------------------------------------------------------- API discovery
def api_list(kp: config.KeyProfile, refresh: bool = False, max_age_h: float = 24) -> dict:
    """ISteamWebAPIUtil/GetSupportedAPIList for this key (every interface/method/parameter it may call),
    cached on disk per key profile."""
    cfg = config.get()
    f = cfg.cache_dir / f"apilist-{kp.name}.json"
    if not refresh and f.exists() and time.time() - f.stat().st_mtime < max_age_h * 3600:
        return json.loads(f.read_text(encoding="utf-8"))
    res = run(kp, [make_request("ISteamWebAPIUtil", "GetSupportedAPIList", 1)])[0]
    data = body(res)
    if not isinstance(data, dict) or "apilist" not in data:
        raise PartnerError(f"GetSupportedAPIList returned no list: {str(data)[:300]}")
    f.write_text(json.dumps(data), encoding="utf-8")
    return data


def find_method(kp: config.KeyProfile, iface: str, method: str) -> dict | None:
    try:
        lst = api_list(kp)
    except Exception:  # noqa: BLE001 - discovery is best effort
        return None
    best = None
    for i in lst["apilist"]["interfaces"]:
        if i["name"].lower() != iface.lower():
            continue
        for m in i["methods"]:
            if m["name"].lower() == method.lower() and (best is None or m["version"] > best["version"]):
                best = m
    return best
