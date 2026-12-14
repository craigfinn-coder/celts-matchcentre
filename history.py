#!/usr/bin/env python3
"""
Celtic match history database -> docs/history/

Every Celtic match from 2015/16 to today, all competitions on the Sportmonks
plan, with goal times, cards, subs, Celtic's team sheet and team match stats.
This is the base for the Celtic stats features (stats packs, "hidden" stats,
records, Europe tracker).

Files:
  docs/history/seasons/<YYYY-YY>.json   one file per season (finished seasons are
                                        fetched once, then kept; the current
                                        season is refreshed every run)
  docs/history/summary.json             per-season counts and data checks

Set FORCE=1 to refetch every season. Set FIRST_SEASON to change the start year.
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.sportmonks.com/v3/football"
TOKEN = os.environ.get("SPORTMONKS_TOKEN", "").strip()
TEAM_ID = int(os.environ.get("TEAM_ID", "53"))  # Celtic
FIRST_SEASON = int(os.environ.get("FIRST_SEASON") or "2005")
FORCE = os.environ.get("FORCE", "") == "1"
OUT_DIR = "docs/history"
SEASON_DIR = os.path.join(OUT_DIR, "seasons")

FINISHED = {"FT", "AET", "FT_PEN", "AWARDED", "WO"}
VOID = {"POSTPONED", "CANCELLED", "ABANDONED", "SUSPENDED", "DELAYED", "TBA"}
INCLUDE = "participants;scores;state;league;venue;round;stage;events.type;statistics.type;lineups"
INCLUDE_LIGHT = "participants;scores;state;league;venue;round;stage;events.type"

GOAL_TYPES = {"goal", "owngoal", "own goal", "penalty"}
CARD_TYPES = {"yellowcard": "Y", "redcard": "R", "yellow/red card": "YR", "yellowred card": "YR", "yellowredcard": "YR"}


def log(msg):
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {msg}", flush=True)


def die(msg, code=1):
    log("ERROR: " + msg)
    sys.exit(code)


class ApiError(Exception):
    pass


def get(path, **params):
    if not TOKEN:
        die("SPORTMONKS_TOKEN is not set")
    params["api_token"] = TOKEN
    url = f"{API}/{path}?{urllib.parse.urlencode(params, safe=';:,.')}"
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            if e.code == 429:
                log(f"429 rate limited, sleeping 60s ({body})")
                time.sleep(60)
                continue
            if e.code in (500, 502, 503, 504):
                time.sleep(10 * (attempt + 1))
                continue
            raise ApiError(f"HTTP {e.code} for {path}: {body}")
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            log(f"network error {e!r}, retry")
            time.sleep(10 * (attempt + 1))
    raise ApiError(f"gave up on {path}")


def season_label(y):
    return f"{y}-{str(y + 1)[2:]}"


def current_season_start(now):
    return now.year if now.month >= 7 else now.year - 1


def fetch_season(y):
    """All Celtic fixtures between 1 Jul y and 30 Jun y+1. Falls back to a lighter include if refused."""
    start, end = f"{y}-07-01", f"{y + 1}-06-30"
    include = INCLUDE
    out, page = [], 1
    while True:
        try:
            data = get(f"fixtures/between/{start}/{end}/{TEAM_ID}", include=include, per_page=25, page=page)
        except ApiError as e:
            if include != INCLUDE_LIGHT:
                log(f"{season_label(y)}: full include refused ({e}); retrying with a lighter include")
                include, out, page = INCLUDE_LIGHT, [], 1
                continue
            raise
        out.extend(data.get("data") or [])
        pg = data.get("pagination") or {}
        if not pg.get("has_more"):
            break
        page += 1
        time.sleep(0.5)
    return out, include


def sides(fx):
    home = away = None
    for p in fx.get("participants", []) or []:
        loc = (p.get("meta") or {}).get("location")
        if loc == "home":
            home = p
        elif loc == "away":
            away = p
    return home, away


def score_parts(fx, home_id, away_id):
    by = {}
    for x in fx.get("scores", []) or []:
        d = x.get("description")
        g = (x.get("score") or {}).get("goals")
        by.setdefault(d, {})[x.get("participant_id")] = g
    def pair(d):
        s = by.get(d) or {}
        h, a = s.get(home_id), s.get(away_id)
        return None if h is None and a is None else [h, a]
    return {
        "ft": pair("CURRENT"),
        "ht": pair("1ST_HALF"),
        "90": pair("2ND_HALF"),
        "et": pair("EXTRA_TIME") or pair("ET"),
        "pens": pair("PENALTY_SHOOTOUT") or pair("PENALTIES"),
    }


def tname(e):
    return ((e.get("type") or {}).get("name") or str(e.get("type_id") or "")).strip()


def parse_result(r):
    try:
        h, a = str(r).replace(" ", "").split("-")
        return int(h), int(a)
    except Exception:
        return None


def build_events(fx, home_id, celtic_home):
    """Goals (ordered, with the running score), cards and subs, all from Celtic's point of view."""
    evs = sorted(fx.get("events", []) or [],
                 key=lambda e: (e.get("minute") or 0, e.get("extra_minute") or 0, e.get("sort_order") or 0, e.get("id") or 0))
    goals, cards, subs, other = [], [], [], []
    prev = (0, 0)
    for e in evs:
        t = tname(e)
        tl = t.lower()
        side_home = e.get("participant_id") == home_id
        mine = side_home == celtic_home
        base = {"m": e.get("minute"), "x": e.get("extra_minute"), "p": e.get("player_name"),
                "pid": e.get("player_id"), "team": "celtic" if mine else "opp"}
        if "shootout" in tl:
            other.append({**base, "type": t})
            continue
        if tl in GOAL_TYPES:
            res = parse_result(e.get("result"))
            # Who scored: trust the running score when it moves; fall back to the event's team.
            scorer = base["team"]
            if res and res != prev:
                home_scored = res[0] > prev[0]
                scorer = "celtic" if home_scored == celtic_home else "opp"
                prev = res
            elif res is None:
                if (scorer == "celtic") == celtic_home:
                    prev = (prev[0] + 1, prev[1])
                else:
                    prev = (prev[0], prev[1] + 1)
            cel, opp = (prev if celtic_home else (prev[1], prev[0]))
            goals.append({**base, "team": scorer, "kind": "pen" if tl == "penalty" else "og" if "own" in tl else "goal",
                          "assist": e.get("related_player_name"), "score": [cel, opp], "info": e.get("info")})
        elif tl in CARD_TYPES:
            cards.append({**base, "card": CARD_TYPES[tl], "info": e.get("info")})
        elif tl == "substitution":
            subs.append({**base, "off": e.get("related_player_name"), "off_id": e.get("related_player_id")})
        elif tl in ("missed penalty", "penalty missed", "var", "var card"):
            other.append({**base, "type": t, "info": e.get("info"), "addition": e.get("addition")})
    return goals, cards, subs, other


def team_stats(fx, celtic_id):
    out = {}
    for s in fx.get("statistics", []) or []:
        name = tname(s)
        side = "celtic" if s.get("participant_id") == celtic_id else "opp"
        v = (s.get("data") or {}).get("value")
        out.setdefault(name, {"celtic": None, "opp": None})[side] = v
    return out


def celtic_sheet(fx):
    xi, bench = [], []
    for l in fx.get("lineups", []) or []:
        if l.get("team_id") != TEAM_ID:
            continue
        row = {"p": l.get("player_name"), "pid": l.get("player_id"), "pos": l.get("position_id"),
               "no": l.get("jersey_number")}
        (xi if l.get("type_id") == 11 else bench).append(row)
    return {"xi": xi, "bench": bench} if (xi or bench) else None


def build_match(fx):
    home, away = sides(fx)
    if not home or not away:
        return None
    state = ((fx.get("state") or {}).get("state")) or ""
    celtic_home = home["id"] == TEAM_ID
    opp = away if celtic_home else home
    sc = score_parts(fx, home["id"], away["id"])

    def mine(pair):
        if not pair or pair[0] is None or pair[1] is None:
            return None
        return [pair[0], pair[1]] if celtic_home else [pair[1], pair[0]]

    ft = mine(sc["ft"])
    result = None
    if state in FINISHED and ft:
        result = "W" if ft[0] > ft[1] else "L" if ft[0] < ft[1] else "D"
    goals, cards, subs, other = build_events(fx, home["id"], celtic_home)
    rnd = (fx.get("round") or {}).get("name")
    stage = (fx.get("stage") or {}).get("name")
    return {
        "id": fx["id"],
        "date": (fx.get("starting_at") or "")[:10],
        "kickoff_utc": fx.get("starting_at"),
        "ts": fx.get("starting_at_timestamp"),
        "comp": (fx.get("league") or {}).get("name"),
        "comp_id": (fx.get("league") or {}).get("id"),
        "round": (f"Round {rnd}" if rnd and str(rnd).isdigit() else rnd),
        "stage": stage,
        "venue": (fx.get("venue") or {}).get("name"),
        "ha": "H" if celtic_home else "A",
        "home": home["name"], "away": away["name"],
        "opp": opp["name"], "opp_id": opp["id"],
        "state": state,
        "finished": state in FINISHED,
        "void": state in VOID,
        "score": ft,                 # [Celtic, opponent], full time (after extra time if played)
        "ht": mine(sc["ht"]),
        "et": mine(sc["et"]),
        "pens": mine(sc["pens"]),
        "result": result,            # W/D/L at full time (a shoot-out is still a D)
        "goals": goals,
        "cards": cards,
        "subs": subs,
        "other_events": other,
        "stats": team_stats(fx, TEAM_ID),
        "celtic_sheet": celtic_sheet(fx),
    }


def check_match(m):
    """Data checks: do the goal events add up to the final score?"""
    issues = []
    if not m["finished"] or not m["score"]:
        return issues
    cel = sum(1 for g in m["goals"] if g["team"] == "celtic")
    opp = sum(1 for g in m["goals"] if g["team"] == "opp")
    if [cel, opp] != m["score"]:
        issues.append(f"goal events {cel}-{opp} vs score {m['score'][0]}-{m['score'][1]}")
    if any(g["m"] is None for g in m["goals"]):
        issues.append("goal with no minute")
    return issues


def commit(paths, message):
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    subprocess.run(["git", "config", "user.name", "celts-bot"], check=True)
    subprocess.run(["git", "config", "user.email", "bot@celtsarehere.com"], check=True)
    subprocess.run(["git", "add", *paths], check=True)
    st = subprocess.run(["git", "status", "--porcelain", *paths], capture_output=True, text=True)
    if not st.stdout.strip():
        log("nothing to commit")
        return
    subprocess.run(["git", "commit", "-q", "-m", message], check=True)
    for _ in range(3):
        if subprocess.run(["git", "push", "-q"]).returncode == 0:
            log("pushed")
            return
        subprocess.run(["git", "pull", "--rebase", "-q"])
    die("push failed")


def main():
    now = datetime.now(timezone.utc)
    cur = current_season_start(now)
    os.makedirs(SEASON_DIR, exist_ok=True)
    summary = {"updated": now.isoformat(timespec="seconds"), "team_id": TEAM_ID, "seasons": {}}
    old_summary = {}
    sp = os.path.join(OUT_DIR, "summary.json")
    if os.path.exists(sp):
        try:
            old_summary = json.load(open(sp)).get("seasons", {})
        except Exception:
            old_summary = {}

    for y in range(FIRST_SEASON, cur + 1):
        label = season_label(y)
        path = os.path.join(SEASON_DIR, f"{label}.json")
        if os.path.exists(path) and y < cur and not FORCE and label in old_summary:
            summary["seasons"][label] = old_summary[label]
            log(f"{label}: kept (already fetched)")
            continue
        try:
            raw, include_used = fetch_season(y)
        except ApiError as e:
            log(f"{label}: FAILED {e}")
            summary["seasons"][label] = {"error": str(e)[:300]}
            continue
        matches = [m for m in (build_match(fx) for fx in raw) if m]
        matches.sort(key=lambda m: m["ts"] or 0)
        issues = {m["id"]: check_match(m) for m in matches}
        issues = {k: v for k, v in issues.items() if v}
        played = [m for m in matches if m["finished"]]
        comps = {}
        for m in played:
            comps[m["comp"]] = comps.get(m["comp"], 0) + 1
        info = {
            "matches": len(matches),
            "played": len(played),
            "by_competition": comps,
            "with_goal_events": sum(1 for m in played if m["goals"] or (m["score"] and sum(m["score"]) == 0)),
            "with_stats": sum(1 for m in played if m["stats"]),
            "with_team_sheet": sum(1 for m in played if m["celtic_sheet"]),
            "include": include_used,
            "issues": {str(k): v for k, v in issues.items()},
        }
        summary["seasons"][label] = info
        with open(path, "w") as f:
            json.dump({"season": label, "fetched": now.isoformat(timespec="seconds"), "matches": matches},
                      f, ensure_ascii=False, separators=(",", ":"))
        log(f"{label}: {len(played)} played, {info['with_goal_events']} with goals, "
            f"{info['with_stats']} with stats, {len(issues)} with issues; {comps}")
        time.sleep(1)

    with open(sp, "w") as f:
        json.dump(summary, f, indent=1, ensure_ascii=False)
    commit([OUT_DIR], "Update Celtic match history")


if __name__ == "__main__":
    main()
