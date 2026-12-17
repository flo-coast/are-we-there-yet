# ui_export.py: every statistic of awty as tabs of blocks, for the in-game Nexus window (ui.txt)
# and the desktop app (ui.json). One source, so both always show the same numbers.
#
# A tab is {"name", "blocks": [...]}, a block one of
#   {"t": "head", "v": text}            {"t": "text", "v": text}
#   {"t": "kv", "r": [[key, value]]}    {"t": "bars", "r": [[label, fraction 0-1, value text]]}
#   {"t": "table", "h": [columns], "r": [[cells]]}
import collections, datetime as dt, json, os

import awty as g


def head(v):
    return {"t": "head", "v": v}


def text(v):
    return {"t": "text", "v": v}


def kv(rows):
    return {"t": "kv", "r": [[str(a), str(b)] for a, b in rows]}


def bars(rows, whole=None):
    whole = whole if whole is not None else (max((r[1] for r in rows), default=0) or 1)
    return {"t": "bars", "r": [[str(lbl), round(v / whole, 4) if whole else 0, txt] for lbl, v, txt in rows]}


def table(h, rows):
    return {"t": "table", "h": h, "r": [[str(c) for c in r] for r in rows]}


def everything(st):
    """the aggregates several tabs need"""
    a = {"mounts": collections.Counter(), "modes": collections.Counter(), "present": collections.Counter(),
         "moving": collections.Counter(), "ups": collections.Counter(), "hops": collections.Counter(),
         "moves": {}, "rides": {}, "maps": collections.Counter(), "swaps": 0, "air": 0, "combat_s": 0.0,
         "deaths": 0, "downs": 0, "airtime": collections.Counter(), "jump_max": {}}
    for c in st["chars"].values():
        a["mounts"].update(g.per_mount(c))
        a["modes"].update(c["modes"])
        a["maps"].update(c["maps"])
        for k, b in c["buckets"].items():
            a["present"][k.split("|")[0]] += b[2]
            a["moving"][k.split("|")[0]] += b[1]
        a["ups"].update(c.get("ups", {}))
        a["hops"].update(c.get("hops", {}))
        a["airtime"].update(c.get("airtime", {}))
        for m, v in c.get("jump_max", {}).items():
            a["jump_max"][m] = max(a["jump_max"].get(m, 0), v)
        a["swaps"] += c.get("swaps", 0)
        a["air"] += c.get("air_dismounts", 0)
        a["combat_s"] += c.get("combat_s", 0.0)
        a["deaths"] += c.get("deaths", 0)
        a["downs"] += c.get("downs", 0)
        for k, v in c.get("moves", {}).items():
            x = a["moves"].setdefault(k, {"n": 0, "m": 0.0, "combat": 0})
            for f in x:
                x[f] += v[f]
        for k, r in c.get("rides", {}).items():
            x = a["rides"].setdefault(k, {"n": 0, "s": 0.0, "max": 0.0})
            x["n"] += r["n"]
            x["s"] += r["s"]
            x["max"] = max(x["max"], r["max"])
    a["total"] = sum(a["mounts"].values())
    try:
        a["jumps"] = g.resolve_jumps(st)
    except Exception:
        a["jumps"] = []
    return a


def tab_now(st, a, live):
    b = []
    if live and live.get("playing"):
        b.append(head(live.get("char", "")))
        b.append(kv([("moving as", live.get("mount", "") + ("  (in combat)" if live.get("combat") else "")),
                     ("speed", f"{g.speed(live.get('speed', 0), 1)}  ({live.get('speed', 0) * 3.6:.0f} km/h)"),
                     ("this session", g.fmt(live.get("session_m", 0))),
                     ("map", st.get("map_names", {}).get(str(live.get("map_id")), ""))]))
    else:
        b.append(text("Not in game right now."))
    d = g.today()
    day = st.get("daily", {}).get(d, {})
    wps = [j for j in a["jumps"] if j["kind"] == "waypoint" and j["when"][:10] == d]
    b.append(head("Today"))
    b.append(kv([("distance", g.fmt(st["days"].get(d, 0))), ("played", g.hours(day.get("s", 0))),
                 ("mount-ups", day.get("ups", 0)), ("jumps", day.get("hops", 0)),
                 ("movement skills", sum(day.get("moves", {}).values())),
                 ("waypoints", f"{len(wps)}  ({g.coins(sum(w['cost'] for w in wps))})"),
                 ("last 7 days", g.fmt(g.week(st)))]))
    b.append(head("All time"))
    b.append(kv([("tracked since", st.get("since", "")[:10]), ("distance", f"{g.fmt(a['total'])}  ({g.fun(a['total'])})"),
                 ("teleported", g.fmt(sum(j["metres"] or 0 for j in a["jumps"])))]))
    return b


def tab_distance(st, a):
    b = [head("By mount")]
    b.append(bars([(k, m, g.fmt(m)) for k, m in a["mounts"].most_common()], a["total"]))
    b.append(head("By game mode"))
    b.append(bars([(k, m, g.fmt(m)) for k, m in a["modes"].most_common()], a["total"]))
    b.append(head("Characters"))
    rows = []
    for name, c in sorted(st["chars"].items(), key=lambda kv_: -g.total(kv_[1])):
        m = g.total(c)
        fav = g.per_mount(c).most_common(1)
        rows.append([name, g.fmt(m), g.hours(g.secs(c)), g.speed(m, g.secs(c, 1)), fav[0][0] if fav else "-",
                     g.fmt(c["climb"])])
    b.append(table(["character", "distance", "played", "avg moving", "favourite", "climbed"], rows))
    names = st.get("map_names", {})
    b.append(head("Most walked maps"))
    b.append(bars([(names.get(mid) or f"map {mid}", m, g.fmt(m)) for mid, m in a["maps"].most_common(12)]))
    est, left = g.estimates(st)
    b.append(head("Lifetime estimate"))
    if est is None:
        b.append(text(f"Unlocks after {g.ESTIMATE_DAYS} days of tracking, {left} to go."))
    else:
        grand = collections.Counter()
        rows = []
        for name, (m, split, basis) in sorted(est.items(), key=lambda kv_: -kv_[1][0]):
            grand.update(split)
            rows.append([name, g.fmt(m), basis])
        b.append(text(f"Account lifetime ≈ {g.fmt(sum(grand.values()))}"))
        b.append(table(["character", "lifetime (est.)", "basis"], rows))
    return b


def tab_mounts(st, a):
    allt = sum(a["present"].values()) or 1
    rows = []
    for m in sorted(a["present"], key=lambda k: -a["present"][k]):
        r = a["rides"].get(m)
        rows.append([m, a["ups"].get(m, "") if m in a["ups"] else "", g.hours(a["present"][m]),
                     f"{100 * a['present'][m] / allt:.0f}%", g.hours(r["s"] / r["n"]) if r and r["n"] else "",
                     g.hours(r["max"]) if r else "", g.fmt(a["mounts"][m]), a["hops"].get(m, "")])
    b = [table(["", "mount-ups", "time", "share", "avg ride", "longest", "distance", "jumps"], rows)]
    b.append(head("Time share"))
    b.append(bars([(m, a["present"][m], g.hours(a["present"][m])) for m in sorted(a["present"], key=lambda k: -a["present"][k])], allt))
    n = sum(a["ups"].values())
    days = [d for d in st.get("daily", {}).values() if d["s"] > 60]
    fav = a["ups"].most_common(1)
    b.append(kv([("mount-ups", n), ("favourite ride", f"{fav[0][0]} ({fav[0][1]}×)" if fav else "-"),
                 ("mount swaps in the saddle", a["swaps"]), ("jumped off in mid-air", a["air"]),
                 ("mount-ups per day played", f"{n / len(days):.1f}" if days else "-"),
                 ("jumps in total", sum(a["hops"].values())),
                 ("time in the air jumping", g.hours(sum(a["airtime"].values()))),
                 ("time falling", g.hours(sum(f.get("secs", 0) for f in st.get("falls", []))))]))
    if a["jump_max"]:
        b.append(head("Highest jumps"))
        b.append(table(["", "highest", "jumps", "air time"],
                       [[m, g.fmt(v), a["hops"].get(m, 0), g.hours(a["airtime"].get(m, 0))]
                        for m, v in sorted(a["jump_max"].items(), key=lambda kv_: -kv_[1])]))
    return b


def tab_travel(st, a):
    js = a["jumps"]
    if not js:
        return [text("No travel recorded yet.")]
    kinds = collections.defaultdict(list)
    for j in js:
        kinds[j["kind"]].append(j)
    rows = []
    for k, lst in sorted(kinds.items(), key=lambda kv_: -len(kv_[1])):
        dist = [j["metres"] for j in lst if j["metres"] is not None]
        loads = [j["gap"] for j in lst if k != "skill teleport"]
        rows.append([k, len(lst), g.fmt(sum(dist)), g.fmt(sum(dist) / len(dist)) if dist else "-",
                     f"{sum(loads) / len(loads):.1f} s" if loads else "-", g.hours(sum(loads)) if loads else "-"])
    b = [table(["how", "times", "distance", "average", "loading avg", "loading total"], rows)]
    wps = kinds.get("waypoint", [])
    if wps:
        cost = sum(w["cost"] for w in wps)
        far = max(wps, key=lambda w: w["metres"] or 0)
        b.append(head("Waypoints"))
        b.append(kv([("used", len(wps)), ("cost (estimated)", f"{g.coins(cost)}, average {g.coins(cost // len(wps))}"),
                     ("longest jump", f"{g.fmt(far['metres'] or 0)} to {far['dest']} ({g.coins(far['cost'])})")]))
    b.append(head("Most travelled to"))
    dest = collections.Counter(j["dest"] if j["kind"] == "waypoint" else j["map"] for j in js
                               if j["kind"] not in ("skill teleport", "other teleport"))
    b.append(bars([(d, n, f"{n}×") for d, n in dest.most_common(10)]))
    for k in ("pass, portal or tome", "map portal", "home instance", "instance"):
        if kinds.get(k):
            b.append(head(k))
            b.append(bars([(d, n, f"{n}×") for d, n in collections.Counter(j["dest"] for j in kinds[k]).most_common(8)]))
    loads = [j for j in js if j["kind"] != "skill teleport"]
    if loads:
        slow = max(loads, key=lambda j: j["gap"])
        tot = sum(j["metres"] or 0 for j in js)
        b.append(head("Loading screens and the big picture"))
        b.append(kv([("loading screens", len(loads)), ("time in loading screens", g.hours(sum(j["gap"] for j in loads))),
                     ("slowest", f"{slow['gap']:.0f} s ({slow['kind']} to {slow['dest']})"),
                     ("own power vs teleported", f"{g.fmt(a['total'])} vs {g.fmt(tot)}")]))
    return b


def tab_skills(st, a):
    mv = a["moves"]
    n = sum(v["n"] for v in mv.values())
    if not n:
        return [text("No movement skills seen yet: dodges, leaps, dashes and blinks show up here.")]
    rows = [[k, v["n"], g.fmt(v["m"]), g.fmt(v["m"] / v["n"]), f"{100 * v['combat'] / v['n']:.0f}%"]
            for k, v in sorted(mv.items(), key=lambda kv_: -kv_[1]["n"])]
    b = [table(["kind", "uses", "distance", "average", "in combat"], rows)]
    b.append(head("Most used"))
    b.append(bars([(k, v["n"], f"{v['n']}×") for k, v in sorted(mv.items(), key=lambda kv_: -kv_[1]["n"])]))
    moved = sum(v["m"] for v in mv.values())
    fights = sum(v["combat"] for v in mv.values())
    rec = st.get("records", {}).get("moves", {})
    kvs = [("carried you", g.fmt(moved))]
    if a["combat_s"] > 60:
        kvs.append(("per minute of fighting", f"{fights / (a['combat_s'] / 60):.1f}"))
    for k, r in rec.items():
        kvs.append((f"longest {k}", f"{g.fmt(r['m'])}  {r['char']}"))
    b.append(kv(kvs))
    rows = []
    for name, c in st["chars"].items():
        m = c.get("moves", {})
        if m:
            top = max(m.items(), key=lambda kv_: kv_[1]["n"])
            prof = c.get("prof") if isinstance(c.get("prof"), str) else st.get("api", {}).get(name, {}).get("prof", "")
            rows.append([name, prof or "", sum(v["n"] for v in m.values()), top[0]])
    if rows:
        b.append(head("By character"))
        b.append(table(["character", "profession", "uses", "most used"], sorted(rows, key=lambda r: -int(r[2]))))
    b.append(text("Read from movement, GW2 doesn't say which skill it was."))
    return b


def tab_speeds(st, a):
    agg = collections.defaultdict(lambda: [0.0, 0.0, 0.0])
    top = {}
    for c in st["chars"].values():
        for k, bk in c["buckets"].items():
            for i in range(3):
                agg[k][i] += bk[i]
        for k, v in c["top"].items():
            top[k] = max(top.get(k, 0), v)
    rows = []
    for m in sorted({k.split('|')[0] for k in agg}, key=lambda m: -(agg[m + '|calm'][0] + agg[m + '|combat'][0])):
        calm, fight = agg[m + "|calm"], agg[m + "|combat"]
        pres = calm[2] + fight[2]
        rows.append([m, g.speed(calm[0], calm[1]), g.speed(fight[0], fight[1]), g.speed(top.get(m, 0), 1),
                     f"{100 * (calm[1] + fight[1]) / pres:.0f}%" if pres else "-"])
    b = [table(["", "out of combat", "in combat", "top speed", "moving"], rows)]
    g.load_detect()
    for state, base in (("foot", g.DETECT["run_base"]), ("swim", g.DETECT["swim_base"])):
        hist = collections.Counter()
        for c in st["chars"].values():
            hist.update({float(k): v for k, v in c.get("speedhist", {}).get(state, {}).items()})
        tot = sum(hist.values())
        if tot < 5:
            continue
        avg = sum(k * v for k, v in hist.items()) / tot
        tiers = collections.Counter()
        for k, v in hist.items():
            if state == "swim":
                pct = round((k / base - 1) * 10) * 10
                tiers["base speed" if pct == 0 else f"{pct:+d}%"] += v
            else:
                tiers[g.tier(k, base)] += v
        b.append(head(f"Speed boosts {'on foot' if state == 'foot' else 'swimming'}: average {avg:.2f} m/s, "
                      f"{100 * (avg / base - 1):+.0f}%"))
        b.append(bars([(n, v, f"{100 * v / tot:.0f}%") for n, v in tiers.most_common()], tot))
    return b


def tab_falls(st, a):
    falls = st.get("falls", [])
    b = []
    if a["deaths"] or a["downs"]:
        b.append(kv([("deaths", a["deaths"]), ("downed", a["downs"])]))
    if not falls:
        return b + [text("No falls recorded yet.")]
    names = st.get("map_names", {})
    ground = [f for f in falls if f["end"] == "ground"]
    hurt = [f for f in ground if not f["no_damage"]]
    big = max(falls, key=lambda f: f["m"])
    b.append(kv([("falls", f"{len(falls)}, {g.fmt(sum(f['m'] for f in falls))} in total"),
                 ("time falling", g.hours(sum(f.get("secs", 0) for f in falls))),
                 ("landed on ground / water / caught", f"{len(ground)} / {sum(f['end'] == 'water' for f in falls)} / "
                                                       f"{sum(f['end'] == 'caught' for f in falls)}"),
                 ("deaths after a fall", sum(1 for f in falls if f.get("died"))),
                 ("biggest", f"{g.fmt(big['m'])}, {names.get(big['map']) or 'map ' + big['map']}")]))
    bands = [(5, "3-5 m"), (10, "5-10 m"), (20, "10-20 m"), (40, "20-40 m"), (80, "40-80 m"), (9e9, "80 m +")]
    cnt = collections.Counter(next(n for lim, n in bands if f["m"] < lim) for f in hurt)
    dead = collections.Counter(next(n for lim, n in bands if f["m"] < lim) for f in hurt if f.get("died"))
    if hurt:
        b.append(head("Ground landings where falls hurt"))
        b.append(bars([(n, cnt[n], f"{cnt[n]}" + (f"  ({dead[n]} died)" if dead[n] else "")) for _, n in bands if cnt[n]]))
    return b


def tab_days(st, a):
    daily = {d: v for d, v in st.get("daily", {}).items() if v["s"] > 60}
    if not daily:
        return [text("No full day tracked yet.")]
    dist = st.get("days", {})
    wp_by_day = collections.Counter(j["when"][:10] for j in a["jumps"] if j["kind"] == "waypoint")
    n = len(daily)
    best, now = g.streaks(daily)
    b = [kv([("days played", n), ("per day played", f"{g.hours(sum(v['s'] for v in daily.values()) / n)}, "
                                                    f"{g.fmt(sum(dist.get(d, 0) for d in daily) / n)}"),
             ("mount-ups per day", f"{sum(v['ups'] for v in daily.values()) / n:.0f}"),
             ("waypoints per day", f"{sum(wp_by_day.values()) / n:.1f}"),
             ("streak", f"{now} days now, best {best}")])]
    b.append(head("Top days"))
    rows = []
    for d in sorted(daily, key=lambda d: -dist.get(d, 0))[:10]:
        v = daily[d]
        rows.append([d, dt.date.fromisoformat(d).strftime("%a"), g.fmt(dist.get(d, 0)), g.hours(v["s"]), v["ups"],
                     wp_by_day.get(d, 0), ", ".join(v["chars"][:3])])
    b.append(table(["day", "", "distance", "played", "mount-ups", "waypoints", "characters"], rows))
    wd = collections.Counter()
    for d, v in daily.items():
        wd[dt.date.fromisoformat(d).weekday()] += v["s"]
    b.append(head("Weekdays"))
    b.append(bars([(nm, wd[i], g.hours(wd[i])) for i, nm in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])]))
    hrs = {int(k): v for k, v in st.get("hours", {}).items()}
    if hrs:
        b.append(head("Time of day"))
        b.append(bars([(f"{h:02d}:00", hrs.get(h, 0), g.hours(hrs.get(h, 0))) for h in range(24) if hrs.get(h)]))
    ss = [x for x in st.get("sessions", []) if x["s"] > 60]
    if ss:
        lo = max(ss, key=lambda x: x["s"])
        b.append(head("Sessions"))
        b.append(kv([("sessions", len(ss)), ("average", g.hours(sum(x["s"] for x in ss) / len(ss))),
                     ("longest", f"{g.hours(lo['s'])}, {lo['char']}, {lo['start'][:10]}, {g.fmt(lo['m'])}")]))
    return b


def tab_records(st, a):
    rec = st.get("records", {})
    rows = []
    days = st["days"]
    if days:
        d = max(days, key=days.get)
        rows.append(("best day", f"{g.fmt(days[d])}  {d}"))
    for k, label in (("session", "longest session"), ("stretch", "longest non-stop")):
        if k in rec:
            rows.append((label, f"{g.fmt(rec[k]['m'])}  {rec[k]['char']}"))
    best = max(((v, k, n) for n, c in st["chars"].items() for k, v in c["top"].items()), default=None)
    if best:
        rows.append(("fastest", f"{g.speed(best[0], 1)} ({best[0] * 3.6:.0f} km/h)  {best[2]} on {best[1]}"
                                f"{g.where_when(st, st['chars'][best[2]], best[1])}"))
    if "dive" in rec:
        rows.append(("deepest dive", f"{g.fmt(rec['dive']['m'])}  {rec['dive']['char']}"))
    climb = max(st["chars"].items(), key=lambda kv_: kv_[1]["climb"], default=None)
    if climb:
        rows.append(("most climbed", f"{g.fmt(climb[1]['climb'])}  {climb[0]}"))
    falls = st.get("falls", [])
    if falls:
        f = max(falls, key=lambda f: f["m"])
        rows.append(("biggest fall", f"{g.fmt(f['m'])}  {f['char']}"))
    for k, r in rec.get("moves", {}).items():
        rows.append((f"longest {k}", f"{g.fmt(r['m'])}  {r['char']}"))
    jm = max(((v, m, n) for n, c in st["chars"].items() for m, v in c.get("jump_max", {}).items()), default=None)
    if jm:
        rows.append(("highest jump", f"{g.fmt(jm[0])}  {jm[2]} on {jm[1]}"))
    wps = [j for j in a["jumps"] if j["kind"] == "waypoint"]
    if wps:
        far = max(wps, key=lambda w: w["metres"] or 0)
        rows.append(("longest waypoint jump", f"{g.fmt(far['metres'] or 0)}  to {far['dest']}"))
    out = [kv(rows)] if rows else [text("No records yet.")]
    sr = g.speed_records(st)
    if sr:
        out.append(head("Speed records"))
        out.append(table(["", "top speed", "km/h", "character", "where, when"],
                         [[m, g.speed(v, 1), f"{v * 3.6:.0f}", n, ww] for m, v, n, ww in sr]))
        out.append(text("Fastest full second. On foot and swimming without leaps, dashes, blinks and falls."))
    return out


def only_char(st, name):
    """a copy of the stats with one character's data only, for the desktop app's character filter"""
    out = dict(st)
    out["chars"] = {k: v for k, v in st["chars"].items() if k == name}
    c = out["chars"].get(name, {})
    out["days"] = dict(c.get("days", {}))
    for k in ("jumps", "falls", "sessions"):
        out[k] = [x for x in st.get(k, []) if x.get("char") == name]
    out["daily"] = {d: v for d, v in st.get("daily", {}).items() if name in v.get("chars", [])}
    rec = dict(st.get("records", {}))
    for k in list(rec):
        if isinstance(rec[k], dict) and rec[k].get("char") not in (None, name):
            rec.pop(k)
    rec["moves"] = {k: v for k, v in st.get("records", {}).get("moves", {}).items() if v.get("char") == name}
    out["records"] = rec
    return out


HOW = [('Distance', "Your position comes from MumbleLink ten times a second and the path between the points is added up. On foot and on ground mounts only the distance across the ground counts, so jumping on the spot or falling adds nothing. Flying, gliding and swimming count height too. Jumps faster than 130 m/s are teleports and don't count, neither does anything during a loading screen."), ('Mounts', "MumbleLink says which mount you're on. A mount-up is a change from none to a mount, a swap one mount to another, a mid-air dismount a fall or glide that starts within 2.5 s after getting off."), ('Gliding and swimming', 'With RealTime API in Nexus these come straight from the game. Without it, gliding is sinking at an even 2.6 to 3.1 m/s for two seconds, the fixed rate of the glider, and swimming is being more than 0.9 m below sea level or below a lake you marked.'), ('Speeds', 'Averages count only the time you actually move. Top speed is the fastest full second. On foot and swimming it leaves out movement skills, falls and the first seconds after getting off a mount, so it shows how fast you really run and swim.'), ('Speed boosts', 'Steady stretches on level ground are compared to the base run speed of 7.47 m/s (294 units/s). About +25% counts as a signet or trait, +33% as swiftness, +100% as superspeed, slower as slowed. Swimming is shown in 10% steps above the base.'), ('Waypoints', 'A loading screen or a jump of more than 25 m that lands within 20 m of a waypoint from the GW2 API. The distance is the straight line from where you stood. The cost uses the community formula from the GW2 wiki (level and distance), WvW and PvP are free. The addon gets your level from RealTime API, the Linux tracker from the GW2 API, and without either it assumes level 80. Loading time is how long MumbleLink stopped updating.'), ('Other travel', "Landing in your home instance, a map change that puts you within 150 m of where you were or at the map's edge (map portal), a map of the type instance, and everything else that changes the map is a pass, portal scroll or tome."), ('Movement skills', "GW2 doesn't say which skill you used. A blink is an instant jump of 4 to 45 m without a loading screen. A dodge, leap or dash is 0.15 to 1.5 s clearly faster than your speed of the two seconds before. Under 9.5 m counts as dodge-sized."), ('Jumps', 'A rise of 0.6 to 3.5 m on foot, up to 40 m on a mount, that comes back down. Air time runs from take-off to landing.'), ('Falls and deaths', 'A fall starts when you drop faster than 6 m/s on foot and is measured from where the drop began to where you land. With RealTime API, downs and deaths are exact. Without it, a death after a fall means you landed, never moved again and respawned on the same map.'), ('Days and sessions', 'Play time counts while a character is in a map. A session ends after three minutes away from the game.'), ('Lifetime estimate', 'After 30 days, your tracked pace per hour played times the played time the GW2 API reports for each character.')]


def tab_how():
    b = [text("Everything here is worked out from your position, which the game shares with overlays through "
              "MumbleLink. Nothing is read from the game's memory and nothing is uploaded.")]
    for h, t in HOW:
        b.append(head(h))
        b.append(text(t))
    return b


def build(st, live=None):
    a = everything(st)
    return [{"name": n, "blocks": f()} for n, f in (
        ("Now", lambda: tab_now(st, a, live)), ("Distance", lambda: tab_distance(st, a)),
        ("Mounts", lambda: tab_mounts(st, a)), ("Travel", lambda: tab_travel(st, a)),
        ("Skills", lambda: tab_skills(st, a)), ("Speeds", lambda: tab_speeds(st, a)),
        ("Falls", lambda: tab_falls(st, a)), ("Days", lambda: tab_days(st, a)),
        ("Records", lambda: tab_records(st, a)), ("How it works", tab_how))]


ASCII = {"×": "x", "≈": "~", "→": "->", "…": "...", "·": "-", "⚔": "", "█": "#"}


def clean(s):
    s = str(s).replace("\t", " ").replace("\n", " ")
    for k, v in ASCII.items():          # the game font has no glyphs for these
        s = s.replace(k, v)
    return s


def to_txt(tabs):
    """line format for the C++ addon: kind, tab, fields"""
    out = []
    for tab in tabs:
        out.append(f"TAB\t{clean(tab['name'])}")
        for b in tab["blocks"]:
            if b["t"] in ("head", "text"):
                out.append(f"{'H' if b['t'] == 'head' else 'T'}\t{clean(b['v'])}")
            elif b["t"] == "kv":
                out += [f"K\t{clean(k)}\t{clean(v)}" for k, v in b["r"]]
                out.append("KE")
            elif b["t"] == "bars":
                out += [f"B\t{clean(l)}\t{f:.4f}\t{clean(v)}" for l, f, v in b["r"]]
            elif b["t"] == "table":
                out.append("TH\t" + "\t".join(clean(c) for c in b["h"]))
                out += ["TR\t" + "\t".join(clean(c) for c in r) for r in b["r"]]
                out.append("TE")
    return "\n".join(out) + "\n"


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".part", "w", encoding="utf-8") as f:
        f.write(data)
    os.replace(path + ".part", path)
