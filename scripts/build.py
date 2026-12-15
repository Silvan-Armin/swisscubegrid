"""Rebuild Swiss Cube Grid from the latest WCA data.

1. Downloads Swiss rankings and competitor profiles from the wca-rest-api mirror.
2. Computes which cubers fit each category.
3. Keeps every existing puzzle (so past and current grids never change), replaces
   future puzzles that no longer have enough answers, and tops the list up so there
   are always at least a year of grids ahead.
4. Writes docs/index.html (the website).

Run: python3 scripts/build.py   (add --regenerate-future to redo all grids after tomorrow)
Uses only the Python standard library.
"""
import collections
import concurrent.futures as cf
import datetime as dt
import json
import math
import os
import pathlib
import random
import re
import sys
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
API = "https://raw.githubusercontent.com/robiningelbrecht/wca-rest-api/v1"
EVENTS = ["222", "333", "333bf", "333fm", "333mbf", "333oh", "444", "444bf", "555", "555bf",
          "666", "777", "clock", "minx", "pyram", "skewb", "sq1", "333ft", "magic", "mmagic", "333mbo"]
DAYS_AHEAD = 400
MIN_ANSWERS, MAX_ANSWERS = 3, 400
# A square with fewer than this many answers is 'very hard'; a grid may have at most one.
HARD_CELL, MAX_HARD_CELLS = 5, 1
NICHE_SHARE = 0.4
# Leaderboard: how many days ahead the valid answers are uploaded to the database.
UPLOAD_DAYS_AHEAD = 21
UPLOAD_FAILED = False
# Competitions that also served as Swiss Nationals for some events, although their WCA ID
# doesn't say so (e.g. Swiss FMC Nationals 2026 was held as part of FMC Europe 2026).
NATIONALS_ALSO = {
    "FMCEurope2026": {"333fm"},
}
# Fame bonuses for people everyone in the scene knows from running comps (Swiss comps only).
DELEGATE_BONUS, DELEGATE_PER_COMP = 150, 2
ORGANISER_MIN, ORGANISER_BONUS, ORGANISER_PER_COMP = 3, 75, 5
# Pass --regenerate-future to rebuild every grid after tomorrow (e.g. after adding categories).
REGENERATE_FUTURE = "--regenerate-future" in sys.argv

TICINO = {"TI", "Sonvico", "Genestrerio", "Cadro", "Lugano", "Mendrisio", "Carabbia", "Bellinzona", "Biasca",
          "Locarno", "Chiasso", "Ascona", "Massagno", "Agno", "Giubiasco"}
ROMANDIE = {"VD", "GE", "NE", "JU", "FR", "VS", "La Tour-de-Peilz", "Neuchâtel", "Écublens", "Ecublens", "Genève",
            "Saint-Maurice", "Blonay", "Montreux", "Lausanne", "Geneva", "Fribourg", "Sion", "Martigny", "Vevey",
            "Yverdon-les-Bains", "Nyon", "Morges", "Lonay", "Delémont", "Bulle", "Monthey", "La Chaux-de-Fonds"}


def get(path, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(f"{API}/{path}", timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except Exception as e:  # network hiccup
            err = e
        time.sleep(2 ** i)
    raise RuntimeError(f"failed to fetch {path}: {err}")


def fetch():
    jobs = [f"rank/CH/{t}/{e}.json" for t in ("single", "average") for e in EVENTS]
    with cf.ThreadPoolExecutor(16) as ex:
        ranks = list(ex.map(get, jobs))
    ids = sorted({i["personId"] for r in ranks if r for i in r["items"]})
    print(f"{len(ids)} Swiss competitor ids")
    with cf.ThreadPoolExecutor(24) as ex:
        people = [p for p in ex.map(lambda i: get(f"persons/{i}.json"), ids) if p and p["country"] == "CH"]
    people = [p for p in people if p["name"].strip().lower() != "anonymous"]  # WCA-anonymised profiles can't be guessed
    comps = get("competitions/CH.json")["items"]
    print(f"{len(people)} profiles, {len(comps)} Swiss competitions")
    if len(people) < 1000:
        raise RuntimeError("suspiciously few profiles, refusing to publish")
    return people, comps


def categories(comps, today, people):
    region = {}
    for c in comps:
        m = re.search(r"\((\w\w)\)", c["city"])
        k = m.group(1) if m else c["city"].strip()
        region[c["id"]] = "TI" if k in TICINO else "RO" if k in ROMANDIE else "DE"
    swiss = set(region)

    def evs(p): return {r["eventId"] for r in p["rank"]["singles"]}

    def best(p, kind, e):
        for r in p["rank"][kind]:
            if r["eventId"] == e:
                return r["best"]

    def years(p):
        return {int(m.group(0)) for c in p["competitionIds"] if (m := re.search(r"20\d\d", c))}

    def medals(p):
        m = p["medals"] if isinstance(p["medals"], dict) else {}
        return sum(m.get(k) or 0 for k in ("gold", "silver", "bronze"))

    def nrs(p):
        r = p["records"] if isinstance(p["records"], dict) else {}
        return sum(sum(v.values()) for v in r.values() if isinstance(v, dict))

    # Swiss Nationals are open to everyone, so rank each final among Swiss competitors only:
    # a Swiss cuber is on the national podium if fewer than 3 Swiss finished ahead of them.
    finals = collections.defaultdict(list)  # (comp, event) -> [(position, person id)]
    for p in people:
        res = p["results"] if isinstance(p["results"], dict) else {}
        for cid, by_event in res.items():
            nat_events = NATIONALS_ALSO.get(cid)
            if cid.startswith(("SwissNationals", "FMCSwissNationals")) or nat_events:
                for e, rounds in by_event.items():
                    if nat_events and e not in nat_events:
                        continue
                    for r in rounds:
                        if r["round"] == "Final" and r["position"] and (r["best"] or 0) > 0:
                            finals[(cid, e)].append((r["position"], p["id"]))
    national_podium = set()
    for entries in finals.values():
        for pos, pid in entries:
            if sum(other < pos for other, _ in entries) < 3:
                national_podium.add(pid)

    def natpod(p):
        return p["id"] in national_podium

    y = today.year
    C = []

    def add(cid, label, short, group, fn): C.append(dict(id=cid, l=label, s=short, g=group, fn=fn))

    for e, label, short in [("333bf", "Has a 3BLD result", "Blindfolded"), ("333fm", "Has an FMC result", "Fewest Moves"),
                            ("333oh", "Has a One-Handed result", "One-Handed"), ("minx", "Has a Megaminx result", "Megaminx"),
                            ("pyram", "Has a Pyraminx result", "Pyraminx"), ("clock", "Has a Clock result", "Clock"),
                            ("skewb", "Has a Skewb result", "Skewb"), ("sq1", "Has a Square-1 result", "Square-1"),
                            ("666", "Has a 6x6 result", "6x6"), ("777", "Has a 7x7 result", "7x7"),
                            ("444bf", "Has a 4BLD result", "4BLD"), ("333mbf", "Has a Multi-Blind result", "Multi-Blind")]:
        add("ev_" + e, label, short, "ev:" + e, lambda p, e=e: e in evs(p))
    add("sub10", "3x3 single under 10 s", "Sub-10 single", "333", lambda p: (best(p, "singles", "333") or 9e9) < 1000)
    add("sub8", "3x3 single under 8 s", "Sub-8 single", "333", lambda p: (best(p, "singles", "333") or 9e9) < 800)
    add("sub15a", "3x3 average under 15 s", "Sub-15 average", "333", lambda p: (best(p, "averages", "333") or 9e9) < 1500)
    add("slow", "3x3 single slower than 30 s", "30 s+ single", "333", lambda p: (best(p, "singles", "333") or 0) >= 3000)
    add("top3", "Swiss top 3 single in any event", "Swiss top 3", "rank", lambda p: any(r["rank"]["country"] <= 3 for r in p["rank"]["singles"]))
    add("top10", "Swiss top 10 single in any event", "Swiss top 10", "rank", lambda p: any(r["rank"]["country"] <= 10 for r in p["rank"]["singles"]))
    add("nr", "Has set a Swiss national record (NR)", "Set an NR", "rank", lambda p: nrs(p) > 0)
    add("gold", "Has won a gold medal", "Gold medal", "med", lambda p: ((p["medals"] or {}).get("gold") or 0) > 0 if isinstance(p["medals"], dict) else False)
    add("pod10", "10 or more podiums", "10+ podiums", "med", lambda p: medals(p) >= 10)
    add("nopod", "Never finished on a podium", "No podiums", "med", lambda p: medals(p) == 0)
    add("natpod", "Podium at Swiss Nationals (among Swiss)", "Nationals podium", "med", natpod)
    add("nats", "Competed at Swiss Nationals", "Swiss Nationals", "champ", lambda p: any(c.startswith("SwissNationals") for c in p["championshipIds"]))
    add("euro", "Went to a European Championship", "Euros", "champ", lambda p: any(c.startswith("Euro") for c in p["championshipIds"]))
    add("wc", "Went to a World Championship", "Worlds", "champ", lambda p: any(re.match(r"WC\d", c) for c in p["championshipIds"]))
    add("abroad", "Competed outside Switzerland", "Abroad", "geo", lambda p: any(c not in swiss for c in p["competitionIds"]))
    add("ti", "Competed in Ticino", "Ticino", "geo", lambda p: any(region.get(c) == "TI" for c in p["competitionIds"]))
    add("ro", "Competed in Romandie", "Romandie", "geo", lambda p: any(region.get(c) == "RO" for c in p["competitionIds"]))
    add("c50", "50 or more competitions", "50+ comps", "n", lambda p: p["numberOfCompetitions"] >= 50)
    add("c20", "20 or more competitions", "20+ comps", "n", lambda p: p["numberOfCompetitions"] >= 20)
    add("c5", "5 or fewer competitions", "≤5 comps", "n", lambda p: p["numberOfCompetitions"] <= 5)
    add("ev12", "Results in 12+ different events", "12+ events", "n", lambda p: len(evs(p)) >= 12)
    add("old", "First competed in 2013 or earlier", "Debut ≤2013", "year", lambda p: int(p["id"][:4]) <= 2013)
    add("new", f"First competed in {y - 3} or later", f"Debut {y - 3}+", "year", lambda p: int(p["id"][:4]) >= y - 3)
    add("active", f"Competed in {y - 1} or {y}", f"Active {y - 1}–{str(y)[2:]}", "act", lambda p: bool(years(p) & {y - 1, y}))
    add("gone", "Last competed before 2020", "Retired pre-2020", "act", lambda p: max(years(p) or {0}) < 2020)

    # --- Average targets in specific events (times in centiseconds, FMC mean x100) ---
    for e, limit, label, short in [
        ("222", 400, "2x2 average under 4 s", "Sub-4 2x2 avg"),
        ("444", 3600, "4x4 average under 36 s", "Sub-36 4x4 avg"),
        ("444", 6000, "4x4 average under 1:00", "Sub-1:00 4x4 avg"),
        ("555", 7000, "5x5 average under 1:10", "Sub-1:10 5x5 avg"),
        ("666", 15000, "6x6 mean under 2:30", "Sub-2:30 6x6 mean"),
        ("333oh", 2000, "One-Handed average under 20 s", "Sub-20 OH avg"),
        ("pyram", 500, "Pyraminx average under 5 s", "Sub-5 Pyra avg"),
        ("skewb", 600, "Skewb average under 6 s", "Sub-6 Skewb avg"),
        ("clock", 1000, "Clock average under 10 s", "Sub-10 Clock avg"),
        ("sq1", 2000, "Square-1 average under 20 s", "Sub-20 Sq-1 avg"),
        ("minx", 9000, "Megaminx average under 1:30", "Sub-1:30 Mega avg"),
        ("333fm", 3500, "FMC mean under 35 moves", "Sub-35 FMC mean"),
    ]:
        add(f"avg_{e}_{limit}", label, short, "ev:" + e, lambda p, e=e, limit=limit: (best(p, "averages", e) or 9e9) < limit)
    add("bld_sub60", "3BLD single under 1:00", "Sub-1:00 3BLD", "ev:333bf", lambda p: (best(p, "singles", "333bf") or 9e9) < 6000)

    # --- Podiums in a specific event (top 3 in a final) ---
    def podium(p, e, top=3):
        res = p["results"] if isinstance(p["results"], dict) else {}
        return any(r["round"] == "Final" and r["position"] and r["position"] <= top and (r["best"] or 0) > 0
                   for by_event in res.values() for r in by_event.get(e, []))
    for e, name in [("333", "3x3"), ("222", "2x2"), ("444", "4x4"), ("333oh", "One-Handed"), ("333bf", "3BLD"),
                    ("pyram", "Pyraminx"), ("skewb", "Skewb"), ("clock", "Clock"), ("sq1", "Square-1"), ("minx", "Megaminx")]:
        add(f"pod_{e}", f"Podium in a {name} final", f"{name} podium", "ev:" + e, lambda p, e=e: podium(p, e))
    add("win_333", "Won a 3x3 final", "Won 3x3", "ev:333", lambda p: podium(p, "333", 1))

    # --- Niche ones: rarer trivia, used about once every few days ---
    def niche(cid, label, short, group, fn): add(cid, label, short, group, fn); C[-1]["niche"] = True
    niche("retired_ev", "Has a result in a retired event (Feet, Magic…)", "Retired event", "ev:old",
          lambda p: bool(evs(p) & {"333ft", "magic", "mmagic", "333mbo"}))
    niche("ev_555bf", "Has a 5BLD result", "5BLD", "ev:555bf", lambda p: "555bf" in evs(p))
    niche("three_regions", "Competed in all 3 language regions", "All 3 language regions", "geo",
          lambda p: {"DE", "RO", "TI"} <= {region.get(c) for c in p["competitionIds"]})
    niche("one_comp", "Only ever went to 1 competition", "One and done", "n", lambda p: p["numberOfCompetitions"] == 1)
    niche("wc2", "Went to 2+ World Championships", "2+ Worlds", "champ",
          lambda p: sum(bool(re.match(r"WC\d", c)) for c in p["championshipIds"]) >= 2)
    niche("nats5", "Went to Swiss Nationals 5+ times", "5+ Nationals", "champ",
          lambda p: sum(c.startswith("SwissNationals") for c in p["championshipIds"]) >= 5)
    niche("all_ev", "Results in 15+ different events", "15+ events", "n", lambda p: len(evs(p)) >= 15)
    niche("fmc25", "FMC single of 25 moves or fewer", "FMC ≤25", "ev:333fm", lambda p: (best(p, "singles", "333fm") or 99) <= 25)
    niche("sub15_222", "2x2 single under 1.5 s", "Sub-1.5 2x2", "ev:222", lambda p: (best(p, "singles", "222") or 9e9) < 150)
    niche("clock_sub4", "Clock single under 4 s", "Sub-4 Clock", "ev:clock", lambda p: (best(p, "singles", "clock") or 9e9) < 400)
    niche("dnf_final", "Got a DNF average in a final", "DNF'd a final", "dnf",
          lambda p: any(r["round"] == "Final" and r.get("average") == -1
                        for by_event in (p["results"] if isinstance(p["results"], dict) else {}).values()
                        for rs in by_event.values() for r in rs))
    niche("gold_no_nr", "Won gold but never set an NR", "Gold, no NR", "med",
          lambda p: medals(p) and nrs(p) == 0 and isinstance(p["medals"], dict) and (p["medals"].get("gold") or 0) > 0)
    return C, medals, nrs


def main():
    today = dt.date.today()
    people, comps = fetch()
    people.sort(key=lambda p: p["id"])
    C, medals, nrs = categories(comps, today, people)
    sets = {c["id"]: {i for i, p in enumerate(people) if c["fn"](p)} for c in C}
    for c in C:
        print(f"  {c['id']:10} {len(sets[c['id']])}")
    groups = {c["id"]: c["g"] for c in C}

    def valid(q):
        if any(k not in sets for k in q) or len({groups[k] for k in q}) < 6:
            return False
        sizes = [len(sets[a] & sets[b]) for a in q[:3] for b in q[3:]]
        return all(MIN_ANSWERS <= n <= MAX_ANSWERS for n in sizes) and sum(n < HARD_CELL for n in sizes) <= MAX_HARD_CELLS

    # Fame: how well known a cuber is in the Swiss scene. Used to score answers (rarer = more points).
    def key(name): return re.sub(r"\s*\(.*?\)", "", name).strip().casefold()
    delegated = collections.Counter(key(d["name"]) for c in comps if not c.get("isCanceled") for d in c["wcaDelegates"])
    organised = collections.Counter(key(o["name"]) for c in comps if not c.get("isCanceled") for o in c.get("organisers") or [])

    def fame(p):
        score = (p["numberOfCompetitions"] + 3 * medals(p) + 5 * nrs(p) + 2 * p["numberOfChampionships"])
        n = key(p["name"])
        if delegated[n]:                      # WCA delegate at Swiss comps
            score += DELEGATE_BONUS + DELEGATE_PER_COMP * delegated[n]
        if organised[n] >= ORGANISER_MIN:     # frequent organiser of Swiss comps
            score += ORGANISER_BONUS + ORGANISER_PER_COMP * organised[n]
        return score

    # Event prominence: how strongly someone is tied to one event (results, podiums, rankings).
    # A square about an event scores answers mainly on this, so the Multi-Blind world-class solver
    # is "well known" for Multi-Blind even if they went to few comps overall.
    def event_prominence(p, e):
        res = p["results"] if isinstance(p["results"], dict) else {}
        champs = set(p["championshipIds"])
        rounds = podiums = champ_podiums = 0
        for cid, by_event in res.items():
            for r in by_event.get(e, []):
                rounds += 1
                if r["round"] == "Final" and r["position"] and r["position"] <= 3 and (r["best"] or 0) > 0:
                    podiums += 1
                    champ_podiums += cid in champs
        score = 3 * rounds + 15 * podiums + 60 * champ_podiums
        ranks = [r["rank"] for kind in ("singles", "averages") for r in p["rank"][kind] if r["eventId"] == e]
        if ranks:
            score += 12 * max(0, 11 - min(r["country"] for r in ranks))
            world = min(r["world"] for r in ranks)
            score += 300 if world <= 10 else 150 if world <= 100 else 0
        return score

    def category_event(cid):
        fixed = {"sub10": "333", "sub8": "333", "sub15a": "333", "win_333": "333", "bld_sub60": "333bf",
                 "fmc25": "333fm", "sub15_222": "222", "clock_sub4": "clock"}
        if cid in fixed:
            return fixed[cid]
        m = re.match(r"(?:ev|avg|pod)_([a-z0-9]+?)(?:_\d+)?$", cid)
        return m.group(1) if m else None

    ranked = sorted(people, key=fame, reverse=True)
    print("most famous:", ", ".join(f"{p['name']} ({fame(p)})" for p in ranked[:12]))

    pf = ROOT / "data" / "puzzles.json"
    saved = json.loads(pf.read_text())
    start = dt.date.fromisoformat(saved["start"])
    puz = saved["puzzles"]
    today_idx = (today - start).days
    keep_until = today_idx + 2  # never touch past, today's or tomorrow's grid (time zones)
    used = collections.Counter(k for q in puz for k in q)
    seen = {tuple(sorted(q[:3]) + sorted(q[3:])) for q in puz}
    rng = random.Random(f"{today.isoformat()}-scg")
    ids = [c["id"] for c in C]

    niche_ids = {c["id"] for c in C if c.get("niche")}

    def fresh():
        # About 40% of days get exactly one niche category, the rest get none.
        want_niche = rng.random() < NICHE_SHARE
        for _ in range(200000):
            w = [1 / (1 + used[k]) ** 2 for k in ids]
            q = []
            if want_niche:
                q.append(rng.choices(sorted(niche_ids), [1 / (1 + used[k]) ** 2 for k in sorted(niche_ids)])[0])
            while len(q) < 6:
                k = rng.choices(ids, w)[0]
                if k not in q and k not in niche_ids:
                    q.append(k)
            rng.shuffle(q)
            key = tuple(sorted(q[:3]) + sorted(q[3:]))
            if key in seen or not valid(q):
                continue
            sizes = [len(sets[a] & sets[b]) for a in q[:3] for b in q[3:]]
            if sum(n <= 12 for n in sizes) < 2 or sum(n >= 40 for n in sizes) < 2:
                continue
            seen.add(key)
            used.update(q)
            return q
        raise RuntimeError("could not generate a valid puzzle")

    if REGENERATE_FUTURE:
        puz = puz[:max(0, keep_until)]
        used = collections.Counter(k for q in puz for k in q)
        seen = {tuple(sorted(q[:3]) + sorted(q[3:])) for q in puz}
    replaced = 0
    for i in range(max(0, keep_until), len(puz)):
        if not valid(puz[i]):
            puz[i] = fresh()
            replaced += 1
    added = 0
    while len(puz) < today_idx + DAYS_AHEAD:
        puz.append(fresh())
        added += 1
    print(f"puzzles: {len(puz)} total, {replaced} future ones replaced, {added} added")
    pf.write_text('{"start":"%s","puzzles":[\n%s\n]}\n' % (saved["start"], ",\n".join(json.dumps(q) for q in puz)))

    # Categories used by puzzles that are no longer defined (e.g. past grids) fall back to an empty set.
    all_ids = ids + sorted({k for q in puz for k in q} - set(ids))
    index = {k: n for n, k in enumerate(all_ids)}
    meta = {c["id"]: c for c in C}
    out = dict(
        start=saved["start"],
        updated=today.isoformat(),
        people=[[p["name"], p["id"], fame(p)] for p in people],
        cats=[dict(id=k, l=meta[k]["l"] if k in meta else k, s=meta[k]["s"] if k in meta else k) for k in all_ids],
        sets=[sorted(sets.get(k, ())) for k in all_ids],
        # Per-category prominence, same order as sets (empty list = category has no event focus).
        prom=[[event_prominence(people[i], category_event(k)) for i in sorted(sets.get(k, ()))] if category_event(k) else [] for k in all_ids],
        puz=[[index[k] for k in q] for q in puz],
    )
    data = json.dumps(out, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    config = json.loads((ROOT / "data" / "config.json").read_text())
    html = (ROOT / "scripts" / "template.html").read_text().replace("__DATA__", data) \
        .replace("__LEADERBOARD__", json.dumps({"url": config.get("supabase_url", ""), "key": config.get("supabase_publishable_key", "")}))
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "index.html").write_text(html)
    print(f"wrote docs/index.html ({len(html) // 1024} KB)")

    # Leaderboard: upload every valid answer and its points for the coming days, so the database
    # can check submitted picks and work out scores itself.
    first, last = max(0, today_idx - 1), today_idx + UPLOAD_DAYS_AHEAD
    rows = [{"day": d, "cell": k, "person_id": out["people"][i][1], "points": pts}
            for d in range(first, last + 1) for k, cell in enumerate(answer_points(out, d)) for i, pts in cell.items()]
    upload_answers(rows, first, last)


def answer_points(out, day):
    """Points for every valid answer in each of the 9 cells of a day's grid.
    Must match cellAnswers/ptsFor in scripts/template.html exactly."""
    people, sets = out["people"], out["sets"]
    prom = [dict(zip(sets[k], a)) if a else None for k, a in enumerate(out["prom"])]
    q = out["puz"][day % len(out["puz"])]
    cells = []
    for k in range(9):
        r, c = q[k // 3], q[3 + k % 3]
        in_c = set(sets[c])
        ans = [i for i in sets[r] if i in in_c]

        def known(i):
            ev = (prom[r].get(i, 0) if prom[r] else 0) + (prom[c].get(i, 0) if prom[c] else 0)
            return ev + (0.15 if (prom[r] or prom[c]) else 1) * people[i][2]
        K = {i: known(i) for i in ans}
        ans.sort(key=lambda i: -K[i])  # order within ties does not affect points
        n = len(ans)
        floor = max(10, 90 - 25 * math.log(n)) if n else 10
        pts = {}
        for pos, i in enumerate(ans):
            lo = pos
            while lo > 0 and K[ans[lo - 1]] == K[i]:
                lo -= 1
            pts[i] = 100 if n < 2 else math.floor(floor + (100 - floor) * lo / (n - 1) + 0.5)
        cells.append(pts)
    return cells


def upload_answers(rows, first, last):
    url, key = os.environ.get("SUPABASE_URL", "").rstrip("/"), os.environ.get("SUPABASE_SECRET_KEY", "")
    if not url or not key:
        print("leaderboard: SUPABASE_URL / SUPABASE_SECRET_KEY not set, skipping answer upload")
        return
    headers = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("ey"):  # legacy service_role JWT
        headers["Authorization"] = f"Bearer {key}"

    def call(method, path, body=None, extra=None):
        req = urllib.request.Request(f"{url}/rest/v1/{path}", method=method, headers={**headers, **(extra or {})},
                                     data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status

    try:
        call("DELETE", f"answers?day=gte.{first}&day=lte.{last}")
        for i in range(0, len(rows), 1000):
            call("POST", "answers", rows[i:i + 1000], {"Prefer": "return=minimal"})
    except (urllib.error.URLError, OSError) as e:  # HTTPError is a URLError
        code = getattr(e, "code", None)
        detail = e.read().decode(errors="replace")[:300] if hasattr(e, "read") else str(e)
        hint = " (table missing: run supabase/setup.sql in the Supabase SQL Editor)" if code == 404 else \
               " (check the SUPABASE_SECRET_KEY secret)" if code in (401, 403) else \
               " (check the SUPABASE_URL secret)" if code is None else ""
        # Don't block the weekly game update; flag it in the Actions log instead.
        print(f"::error::leaderboard upload failed: HTTP {code}{hint}: {detail}")
        global UPLOAD_FAILED
        UPLOAD_FAILED = True
        return
    print(f"leaderboard: uploaded {len(rows)} answers for days {first}-{last}")


if __name__ == "__main__":
    main()
    if UPLOAD_FAILED:
        sys.exit(2)
