"""Rebuild Swiss Cube Grid from the latest WCA data.

1. Downloads Swiss rankings and competitor profiles from the wca-rest-api mirror.
2. Computes which cubers fit each category.
3. Keeps every existing puzzle (so past and current grids never change), replaces
   future puzzles that no longer have enough answers, and tops the list up so there
   are always at least a year of grids ahead.
4. Writes docs/index.html (the website).

Run: python3 scripts/build.py
Uses only the Python standard library.
"""
import collections
import concurrent.futures as cf
import datetime as dt
import json
import pathlib
import random
import re
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
API = "https://raw.githubusercontent.com/robiningelbrecht/wca-rest-api/v1"
EVENTS = ["222", "333", "333bf", "333fm", "333mbf", "333oh", "444", "444bf", "555", "555bf",
          "666", "777", "clock", "minx", "pyram", "skewb", "sq1", "333ft", "magic", "mmagic", "333mbo"]
DAYS_AHEAD = 400
MIN_ANSWERS, MAX_ANSWERS = 2, 400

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
    comps = get("competitions/CH.json")["items"]
    print(f"{len(people)} profiles, {len(comps)} Swiss competitions")
    if len(people) < 1000:
        raise RuntimeError("suspiciously few profiles, refusing to publish")
    return people, comps


def categories(comps, today):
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

    def natpod(p):
        res = p["results"] if isinstance(p["results"], dict) else {}
        for cid, by_event in res.items():
            if cid.startswith(("SwissNationals", "FMCSwissNationals")):
                for rounds in by_event.values():
                    for r in rounds:
                        if r["round"] in ("Final", "Combined Final") and r["position"] and r["position"] <= 3 and (r["best"] or 0) > 0:
                            return True
        return False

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
    add("top3", "Top 3 in Switzerland in any event (single)", "Swiss top 3", "rank", lambda p: any(r["rank"]["country"] <= 3 for r in p["rank"]["singles"]))
    add("top10", "Top 10 in Switzerland in any event (single)", "Swiss top 10", "rank", lambda p: any(r["rank"]["country"] <= 10 for r in p["rank"]["singles"]))
    add("nr", "Has set a Swiss national record", "Set an NR", "rank", lambda p: nrs(p) > 0)
    add("gold", "Has won a gold medal", "Gold medal", "med", lambda p: ((p["medals"] or {}).get("gold") or 0) > 0 if isinstance(p["medals"], dict) else False)
    add("pod10", "10 or more podiums", "10+ podiums", "med", lambda p: medals(p) >= 10)
    add("nopod", "Never finished on a podium", "No podiums", "med", lambda p: medals(p) == 0)
    add("natpod", "Podium at Swiss Nationals", "Nationals podium", "med", natpod)
    add("nats", "Competed at Swiss Nationals", "Swiss Nationals", "champ", lambda p: any(c.startswith("SwissNationals") for c in p["championshipIds"]))
    add("euro", "Competed at a European Championship", "Euros", "champ", lambda p: any(c.startswith("Euro") for c in p["championshipIds"]))
    add("wc", "Competed at a World Championship", "Worlds", "champ", lambda p: any(re.match(r"WC\d", c) for c in p["championshipIds"]))
    add("abroad", "Competed outside Switzerland", "Abroad", "geo", lambda p: any(c not in swiss for c in p["competitionIds"]))
    add("ti", "Competed in Ticino", "Ticino", "geo", lambda p: any(region.get(c) == "TI" for c in p["competitionIds"]))
    add("ro", "Competed in Romandie", "Romandie", "geo", lambda p: any(region.get(c) == "RO" for c in p["competitionIds"]))
    add("c50", "50 or more competitions", "50+ comps", "n", lambda p: p["numberOfCompetitions"] >= 50)
    add("c20", "20 or more competitions", "20+ comps", "n", lambda p: p["numberOfCompetitions"] >= 20)
    add("c5", "5 or fewer competitions", "≤5 comps", "n", lambda p: p["numberOfCompetitions"] <= 5)
    add("ev12", "Results in 12+ different events", "12+ events", "n", lambda p: len(evs(p)) >= 12)
    add("old", "WCA ID from 2013 or earlier", "Debut ≤2013", "year", lambda p: int(p["id"][:4]) <= 2013)
    add("new", f"WCA ID from {y - 3} or later", f"Debut {y - 3}+", "year", lambda p: int(p["id"][:4]) >= y - 3)
    add("active", f"Competed in {y - 1} or {y}", f"Active {y - 1}–{str(y)[2:]}", "act", lambda p: bool(years(p) & {y - 1, y}))
    add("gone", "Last competed before 2020", "Retired pre-2020", "act", lambda p: max(years(p) or {0}) < 2020)
    return C, medals, nrs


def main():
    today = dt.date.today()
    people, comps = fetch()
    people.sort(key=lambda p: p["id"])
    C, medals, nrs = categories(comps, today)
    sets = {c["id"]: {i for i, p in enumerate(people) if c["fn"](p)} for c in C}
    for c in C:
        print(f"  {c['id']:10} {len(sets[c['id']])}")
    groups = {c["id"]: c["g"] for c in C}

    def valid(q):
        if any(k not in sets for k in q) or len({groups[k] for k in q}) < 6:
            return False
        return all(MIN_ANSWERS <= len(sets[a] & sets[b]) <= MAX_ANSWERS for a in q[:3] for b in q[3:])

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

    def fresh():
        for _ in range(200000):
            w = [1 / (1 + used[k]) ** 2 for k in ids]
            q = []
            while len(q) < 6:
                k = rng.choices(ids, w)[0]
                if k not in q:
                    q.append(k)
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
        people=[[p["name"], p["id"], p["numberOfCompetitions"] + 2 * medals(p) + 3 * nrs(p) + 4 * p["numberOfChampionships"]] for p in people],
        cats=[dict(id=k, l=meta[k]["l"] if k in meta else k, s=meta[k]["s"] if k in meta else k) for k in all_ids],
        sets=[sorted(sets.get(k, ())) for k in all_ids],
        puz=[[index[k] for k in q] for q in puz],
    )
    data = json.dumps(out, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    html = (ROOT / "scripts" / "template.html").read_text().replace("__DATA__", data)
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "index.html").write_text(html)
    print(f"wrote docs/index.html ({len(html) // 1024} KB)")


if __name__ == "__main__":
    main()
