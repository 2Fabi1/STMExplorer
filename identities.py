#!/usr/bin/env python3
"""
Match exchange players with United Ladder players, so the site's "Merge" leaderboard can combine the two.

An exchange name ("Neko98") and a game login ("zickman13") usually look nothing alike, so the match is made from the
results themselves: two accounts that hold the *same exact time* on several tracks are almost certainly the same person.
A shared time counts for more the rarer it is (a time that equals the STM is shared by many players and counts for
little). A similar name only adds a bit. Each exchange player is matched to at most one login and vice versa.

identity-overrides.csv (columns: exchange,login) fixes mistakes:
    Neko98,zickman13     force this pair
    SomeName,            (empty login) never match this exchange name

    python identities.py        # print the matches found in the committed snapshots
"""
import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).parent
OVERRIDES = HERE / "identity-overrides.csv"

# acceptance thresholds (see accept())
MIN_SCORE = 3.0        # shared-time score needed with no help from the names
MIN_SCORE_NAMED = 1.0  # ... when the names also look alike
STRONG = 8.0           # so much shared that the runner-up does not matter


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _collect(data: list) -> tuple[dict, dict]:
    """(exchange players, United Ladder players), each {key: {"name", "nick", "t": {track: best-known time}}}.
    Keys match the page: lower-cased exchange name, lower-cased login."""
    players = {"tmx": {}, "ul": {}}
    for d in data:
        src = d.get("source") or "tmx"
        for p in d["players"]:
            key = str(p["id"]).lower() if src == "ul" else p["name"].lower()
            m = players[src].setdefault(key, {"name": p["name"], "nick": p.get("nick"), "t": {}})
            m["t"].update(p["times"])
            m["t"].update(p.get("miss") or {})
    return players["tmx"], players["ul"]


def _name_bonus(ex: dict, ul_key: str, ul: dict) -> float:
    """Similar names: equal -> 2, one inside the other -> 1. Compares the exchange name with the login and nickname."""
    e = _norm(ex["name"])
    if len(e) < 3:
        return 0.0
    best = 0.0
    for other in (_norm(ul_key), _norm(ul.get("nick"))):
        if not other:
            continue
        if other == e:
            return 2.0
        if (len(e) >= 4 and e in other) or (len(other) >= 4 and other in e):
            best = 1.0
    return best


def load_overrides(path: Path = OVERRIDES) -> tuple[dict, set]:
    """-> ({exchange key: login key} forced pairs, {exchange keys that must stay unmatched})"""
    forced, blocked = {}, set()
    if Path(path).exists():
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                ex, login = (r.get("exchange") or "").strip().lower(), (r.get("login") or "").strip().lower()
                if ex and login:
                    forced[ex] = login
                elif ex:
                    blocked.add(ex)
    return forced, blocked


def read_matches(*paths: Path) -> list[dict]:
    """The pairs saved by the last build (merge-matches.csv); the first of `paths` that exists is used."""
    for path in paths:
        if path and Path(path).exists():
            with open(path, encoding="utf-8-sig", newline="") as f:
                return [{"exchange": (r.get("exchange_name") or "").lower(), "login": (r.get("ul_login") or "").lower(),
                         "name": r.get("exchange_name") or "", "score": float(r.get("score") or 0), "how": r.get("how") or "auto"}
                        for r in csv.DictReader(f) if r.get("exchange_name") and r.get("ul_login")]
    return []


def match(data: list, overrides: Path = OVERRIDES, previous: list | None = None) -> list[dict]:
    """Matches as [{"exchange": key, "login": key, "name", "score", "how", "present"}], strongest first.

    `previous` are the pairs saved by the last build: they are kept as they are (sticky), even if the data moves on or one
    account disappears from the data ("present" says whether both accounts are in the data right now). Only accounts that
    are not paired yet are matched afresh. identity-overrides.csv always wins: a forced pair replaces whatever the
    accounts were paired with, and a blocked exchange name loses its pair."""
    tmx, ul = _collect(data)
    forced, blocked = load_overrides(overrides)

    # how common is each exact (track, time) on each side; rare shared times are the strong evidence
    tcount, ucount = Counter(), Counter()
    for p in tmx.values():
        tcount.update(p["t"].items())
    for p in ul.values():
        ucount.update(p["t"].items())
    by_result = defaultdict(list)
    for k, p in ul.items():
        for kv in p["t"].items():
            by_result[kv].append(k)

    score = defaultdict(float)
    for k, p in tmx.items():
        for kv in p["t"].items():
            for u in by_result.get(kv, ()):
                score[(k, u)] += 1.0 / (tcount[kv] * ucount[kv])

    best_for_ex, best_for_ul = defaultdict(list), defaultdict(list)
    for (k, u), s in score.items():
        best_for_ex[k].append((s, u))
        best_for_ul[u].append((s, k))

    def runner_up(k, u, s):   # strongest competing candidate on either side
        a = max((x for x, v in best_for_ex[k] if v != u), default=0.0)
        b = max((x for x, v in best_for_ul[u] if v != k), default=0.0)
        return max(a, b)

    def runner_up_total(k, u):   # strongest competing pair (including name similarity) on either side
        a = max((x + _name_bonus(tmx[k], v, ul[v]) for x, v in best_for_ex[k] if v != u), default=0.0)
        b = max((x + _name_bonus(tmx[w], u, ul[u]) for x, w in best_for_ul[u] if w != k), default=0.0)
        return max(a, b)

    def accept(k, u, s):
        bonus = _name_bonus(tmx[k], u, ul[u])
        if s >= STRONG:
            return True
        if s >= MIN_SCORE and s >= 2 * runner_up(k, u, s):
            return True
        # similar names plus at least a little shared evidence; an equal name needs less of a lead than a partial one
        lead = 1.1 if bonus >= 2.0 else 1.5
        return bonus >= 1.0 and s >= MIN_SCORE_NAMED and s + bonus >= 2.5 and s + bonus >= lead * runner_up_total(k, u)

    out, used_t, used_u = [], set(), set()
    for ex, login in forced.items():                      # 1. manual pairs always win
        if ex in tmx and login in ul:
            out.append({"exchange": ex, "login": login, "name": tmx[ex]["name"], "score": round(score.get((ex, login), 0.0), 2), "how": "manual"})
            used_t.add(ex)
            used_u.add(login)
    for r in previous or []:                              # 2. keep the pairs found before (manual ones come from the overrides)
        ex, login = r["exchange"], r["login"]
        if r["how"] == "manual" or ex in used_t or login in used_u or ex in blocked or ex in forced:
            continue
        out.append({"exchange": ex, "login": login, "name": tmx[ex]["name"] if ex in tmx else r["name"],
                    "score": round(score.get((ex, login), r["score"]), 2), "how": r["how"]})
        used_t.add(ex)
        used_u.add(login)
    ranked = sorted(((s + _name_bonus(tmx[k], u, ul[u]), s, k, u) for (k, u), s in score.items()), reverse=True)
    for total, s, k, u in ranked:                         # 3. match what is left
        if k in used_t or u in used_u or k in blocked or k not in tmx:
            continue
        if accept(k, u, s):
            out.append({"exchange": k, "login": u, "name": tmx[k]["name"], "score": round(s, 2), "how": "auto"})
            used_t.add(k)
            used_u.add(u)
    for m in out:
        m["present"] = m["exchange"] in tmx and m["login"] in ul
    return out


def main() -> None:
    import json
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    files = [HERE / f for f in ("nadeo.json", "star.json", "extension.json", "nadeo_ul.json", "star_ul.json", "extension_ul.json")]
    data = [json.loads(f.read_text(encoding="utf-8")) for f in files if f.exists()]
    links = match(data)
    for m in links:
        print(f'{m["name"]!r:34} <-> {m["login"]!r:28} score {m["score"]:>6}  {m["how"]}')
    print(f"{len(links)} matches")


if __name__ == "__main__":
    main()
