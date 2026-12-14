"""Probe: which seasons Sportmonks lists for Celtic's domestic competitions, and whether
an older season's fixtures can be reached on the current plan.
Writes docs/probe.json (no secrets). Safe to delete after use."""
import json, os, time, urllib.parse, urllib.request, urllib.error

TOKEN = os.environ["SPORTMONKS_TOKEN"]
BASE = "https://api.sportmonks.com/v3/football/"
LEAGUES = {501: "Premiership", 510: "League Cup", 507: "Scottish Cup"}


def get(path, **params):
    q = urllib.parse.urlencode(params)
    url = BASE + path + ("?" + q if q else "")
    req = urllib.request.Request(url, headers={"Authorization": TOKEN, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
        except Exception:
            body = {"raw": "unparseable"}
        return e.code, body
    except Exception as e:
        return 0, {"error": str(e)}


out = {"ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "leagues": {}}
for lid, name in LEAGUES.items():
    code, b = get(f"leagues/{lid}", include="seasons")
    e = {"name": name, "http": code}
    if code == 200:
        seasons = sorted((s.get("name") for s in (b["data"].get("seasons") or []) if s.get("name")))
        e["seasons_listed"] = len(seasons)
        e["oldest"] = seasons[0] if seasons else None
        e["newest"] = seasons[-1] if seasons else None
        e["all"] = seasons
    else:
        e["error"] = b.get("message") or b
    out["leagues"][str(lid)] = e

# Can we reach an old Premiership season's fixtures today (expect a plan restriction)?
code, b = get("fixtures/between/2019-08-01/2019-08-31/53")
out["reach_2019_fixtures"] = {"http": code, "count": len(b.get("data") or []) if code == 200 else None,
                              "message": b.get("message") if isinstance(b, dict) else None}

json.dump(out, open("docs/probe.json", "w"), indent=1)
print(json.dumps({k: (v if k != "leagues" else {i: {x: y for x, y in l.items() if x != "all"} for i, l in v.items()}) for k, v in out.items()}, indent=1))
