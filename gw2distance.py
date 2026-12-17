#!/usr/bin/env python3
# gw2-distance: counts how far your GW2 characters move. Reads only MumbleLink (the official overlay
# interface), never touches the game. Under Proton the link is a Wine file mapping inside Gw2-64.exe,
# found via /proc/<pid>/maps and read via /proc/<pid>/mem (allowed for the same user).
#
#   gw2-distance daemon        collect (runs as a user service, idles while GW2 isn't running)
#   gw2-distance [summary]     overall, today, mounts, game modes, speeds, characters
#   gw2-distance chars|maps|speeds|records|estimate [--now]|live
#   --units game               show game units (1 unit = 1 inch) instead of metres
import collections, datetime as dt, json, math, os, signal, struct, sys, threading, time
import tomllib, urllib.request

HOME = os.path.expanduser("~")
DATA = os.environ.get("GW2D_DATA", f"{HOME}/.local/share/gw2-distance/stats.json")
LIVE = os.environ.get("GW2D_LIVE", f"/run/user/{os.getuid()}/gw2-distance/live.json")
CONFIGS = [f"{HOME}/.config/gw2-distance/config.toml", f"{HOME}/.config/gw2-touchbar/config.toml"]
API = "https://api.guildwars2.com/v2"
NAME = "Guild Wars 2".encode("utf-16-le")
MOUNTS = {0: "foot", 1: "jackal", 2: "griffon", 3: "springer", 4: "skimmer", 5: "raptor",
          6: "roller beetle", 7: "warclaw", 8: "skyscale", 9: "skiff", 10: "siege turtle"}
MODES = {2: "pvp", 4: "instance", 5: "open world", 6: "pvp", 7: "open world", 8: "pvp", 9: "wvw",
         10: "wvw", 11: "wvw", 12: "wvw", 13: "wvw", 14: "wvw", 15: "wvw", 16: "instance", 18: "wvw"}
RATE = 0.1            # seconds between samples
TELEPORT = 130.0      # m/s; anything faster is a waypoint, portal or respawn, not movement
MOVING = 0.3          # m/s; slower counts as standing
ESTIMATE_DAYS = 30
UNIT = 1.0            # metres per shown unit, set by --units
UNIT_NAME = "m"


# ---------------------------------------------------------------- MumbleLink

def gw2_pid():
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                if open(f"/proc/{p}/comm").read().strip().lower() == "gw2-64.exe":
                    return int(p)
            except OSError:
                pass
    return None


def find_link(pid):
    try:
        maps = open(f"/proc/{pid}/maps").read().splitlines()
        mem = open(f"/proc/{pid}/mem", "rb", buffering=0)
    except OSError:
        return None, None
    for line in maps:
        rng, perms = line.split()[:2]
        a, b = (int(x, 16) for x in rng.split("-"))
        if "r" in perms and "wine-mapping" in line and 4096 <= b - a <= 65536:
            try:
                mem.seek(a + 44)
                if mem.read(len(NAME)) == NAME:
                    return mem, a
            except OSError:
                pass
    mem.close()
    return None, None


def parse(buf):
    ctx = 1108
    tick = struct.unpack_from("<I", buf, 4)[0]
    pos = struct.unpack_from("<3f", buf, 8)            # avatar position, metres (y is up)
    map_id, map_type = struct.unpack_from("<II", buf, ctx + 28)
    ui = struct.unpack_from("<I", buf, ctx + 48)[0]
    try:
        ident = json.loads(buf[592:1104].decode("utf-16-le").split("\0")[0] or "{}")
    except ValueError:
        ident = {}
    return dict(tick=tick, pos=pos, map_id=ident.get("map_id", map_id), map_type=map_type,
                combat=bool(ui & 0x40), mount=MOUNTS.get(buf[ctx + 84], "mount %d" % buf[ctx + 84]),
                char=ident.get("name", ""), prof=ident.get("profession", 0),
                commander=bool(ident.get("commander")))


class Link:
    def __init__(self):
        self.mem = self.addr = None
        self.tick, self.tick_at = None, 0.0

    def read(self):
        """state dict while a character is in a map, None otherwise; .mem is None while GW2 is gone"""
        if self.mem is None:
            pid = gw2_pid()
            if pid:
                self.mem, self.addr = find_link(pid)
            if self.mem is None:
                return None
        try:
            self.mem.seek(self.addr)
            buf = self.mem.read(1364)
        except OSError:
            self.mem.close()
            self.mem = None
            return None
        if len(buf) < 1364:
            return None
        s = parse(buf)
        now = time.monotonic()
        if s["tick"] != self.tick:
            self.tick, self.tick_at = s["tick"], now
        if now - self.tick_at > 1.5 or not s["char"]:        # loading screen, character select
            return None
        return s


# ---------------------------------------------------------------- storage

def today():
    return dt.date.today().isoformat()


def now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


def load():
    try:
        return json.load(open(DATA))
    except (OSError, ValueError):
        return {"version": 1, "since": now_iso(), "chars": {}, "days": {}, "map_names": {},
                "api": {}, "records": {}}


def save(st):
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    with open(DATA + ".part", "w") as f:
        json.dump(st, f, indent=1)
    os.replace(DATA + ".part", DATA)


def new_char(prof):
    return {"first": now_iso(), "last": now_iso(), "prof": prof, "buckets": {}, "maps": {},
            "modes": {}, "top": {}, "climb": 0.0, "descent": 0.0, "commander": 0.0, "days": {}}


def bucket(c, mount, combat):
    """[metres, seconds moving, seconds present] for one mount + combat state"""
    return c["buckets"].setdefault(f"{mount}|{'combat' if combat else 'calm'}", [0.0, 0.0, 0.0])


def api_key():
    for p in CONFIGS:
        try:
            d = tomllib.load(open(p, "rb"))
            k = (d.get("api_key") or d.get("settings", {}).get("api_key") or "").strip()
            if k:
                return k
        except (OSError, ValueError):
            pass
    return ""


def api_get(path, key=None):
    req = urllib.request.Request(f"{API}/{path}", headers={"User-Agent": "gw2-distance"})
    if key:
        req.add_header("Authorization", "Bearer " + key)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


# ---------------------------------------------------------------- collector

class Collector:
    def __init__(self):
        self.st = load()
        self.lock = threading.Lock()
        self.link = Link()
        self.prev = None                    # (char, map_id, pos, t)
        self.window = collections.deque()   # (t, metres) of the last second, for top speed
        self.stretch = 0.0                  # metres since the last stop
        self.still_since = None
        self.session = {"start": None, "m": 0.0, "char": ""}
        self.dirty_at = time.monotonic()

    def api_loop(self):
        while True:
            key = api_key()
            if key:
                try:
                    chars = api_get("characters?ids=all", key)
                    with self.lock:
                        self.st["api"] = {c["name"]: {"age": c.get("age", 0), "created": c.get("created", ""),
                                                      "prof": c.get("profession", ""), "level": c.get("level")}
                                          for c in chars}
                        self.st["api_at"] = now_iso()
                except Exception as e:
                    print("api:", type(e).__name__, getattr(e, "code", ""), flush=True)
            for mid in list(self.pending_maps()):
                try:
                    name = api_get(f"maps/{mid}").get("name", "")
                    with self.lock:
                        self.st["map_names"][mid] = name
                except Exception:
                    pass
            time.sleep(600 if not self.pending_maps() else 30)

    def pending_maps(self):
        with self.lock:
            seen = {m for c in self.st["chars"].values() for m in c["maps"]}
            return seen - set(self.st["map_names"])

    def step(self, s, t):
        c = self.st["chars"].get(s["char"])
        if c is None:
            c = self.st["chars"][s["char"]] = new_char(s["prof"])
        c["last"] = now_iso()
        here = (s["char"], s["map_id"])
        if self.session["char"] != s["char"]:
            self.session = {"start": t, "m": 0.0, "char": s["char"]}
        if not self.prev or self.prev[0] != here or t - self.prev[2] > 1.0:
            self.prev, self.window, self.stretch = (here, s["pos"], t), collections.deque(), 0.0
            return 0.0
        _, p0, t0 = self.prev
        self.prev = (here, s["pos"], t)
        gap = t - t0
        dx, dy, dz = (a - b for a, b in zip(s["pos"], p0))
        d = math.sqrt(dx * dx + dy * dy + dz * dz)
        b = bucket(c, s["mount"], s["combat"])
        b[2] += gap
        if d / gap > TELEPORT:
            self.window.clear()
            return 0.0
        moving = d / gap > MOVING
        if not moving:
            if self.still_since is None:
                self.still_since = t
            if t - self.still_since > 5:
                self.stretch = 0.0
            d = 0.0
        else:
            self.still_since = None
            b[1] += gap
        if d:
            b[0] += d
            mid = str(s["map_id"])
            c["maps"][mid] = c["maps"].get(mid, 0.0) + d
            mode = MODES.get(s["map_type"], "other")
            c["modes"][mode] = c["modes"].get(mode, 0.0) + d
            c["days"][today()] = c["days"].get(today(), 0.0) + d
            self.st["days"][today()] = self.st["days"].get(today(), 0.0) + d
            if dy > 0:
                c["climb"] += dy
            else:
                c["descent"] -= dy
            if s["commander"]:
                c["commander"] += d
            self.stretch += d
            self.session["m"] += d
        self.window.append((t, d))
        while self.window and t - self.window[0][0] > 1.0:
            self.window.popleft()
        span = t - self.window[0][0] if self.window else 0
        if span >= 0.8:
            v = sum(x for _, x in list(self.window)[1:]) / span    # first entry is before the span
            if v > c["top"].get(s["mount"], 0.0):
                c["top"][s["mount"]] = round(v, 2)
        rec = self.st["records"]
        if self.stretch > rec.get("stretch", {}).get("m", 0):
            rec["stretch"] = {"m": round(self.stretch, 1), "char": s["char"], "when": now_iso()}
        if self.session["m"] > rec.get("session", {}).get("m", 0):
            rec["session"] = {"m": round(self.session["m"], 1), "char": s["char"], "when": now_iso()}
        return d / gap

    def write_live(self, s, v):
        try:
            os.makedirs(os.path.dirname(LIVE), exist_ok=True)
            out = {"t": time.time(), "playing": bool(s)}
            if s:
                out.update(char=s["char"], mount=s["mount"], combat=s["combat"], speed=round(v, 2),
                           session_m=round(self.session["m"], 1), today_m=round(self.st["days"].get(today(), 0), 1))
            with open(LIVE + ".part", "w") as f:
                json.dump(out, f)
            os.replace(LIVE + ".part", LIVE)
        except OSError:
            pass

    def run(self):
        threading.Thread(target=self.api_loop, daemon=True).start()
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        last_live, speeds = 0.0, collections.deque(maxlen=10)
        while not stop.is_set():
            s = self.link.read()
            t = time.monotonic()
            if s is None:
                self.prev = None
                if self.session["char"]:
                    self.session = {"start": None, "m": 0.0, "char": ""}
                if t - last_live > 5:
                    self.write_live(None, 0)
                    last_live = t
                stop.wait(5 if self.link.mem is None else 0.5)
                continue
            with self.lock:
                speeds.append(self.step(s, t))
            if t - last_live > 1:
                self.write_live(s, sum(speeds) / len(speeds))
                last_live = t
            if t - self.dirty_at > 30:
                with self.lock:
                    save(self.st)
                self.dirty_at = t
            stop.wait(RATE)
        with self.lock:
            save(self.st)
        self.write_live(None, 0)


# ---------------------------------------------------------------- reports

def fmt(m):
    v = m / UNIT
    if UNIT_NAME == "units":
        return f"{v:,.0f} u" if v < 100000 else f"{v / 1e6:,.2f} Mu"
    return f"{v:,.0f} m" if v < 1000 else f"{v / 1000:,.1f} km"


def speed(m, s):
    if s < 1:
        return "-"
    return f"{m / s / UNIT:.1f} u/s" if UNIT_NAME == "units" else f"{m / s:.1f} m/s"


def total(c):
    return sum(b[0] for b in c["buckets"].values())


def per_mount(c):
    out = collections.Counter()
    for k, b in c["buckets"].items():
        out[k.split("|")[0]] += b[0]
    return out


def secs(c, idx=2):
    return sum(b[idx] for b in c["buckets"].values())


def hours(s):
    return f"{s / 3600:.1f} h"


def week(st):
    start = dt.date.today() - dt.timedelta(days=6)
    return sum(m for d, m in st["days"].items() if d >= start.isoformat())


def bar(part, whole, width=20):
    n = round(width * part / whole) if whole else 0
    return "█" * n + "·" * (width - n)


def fun(m):
    """distance as something real-world"""
    if m >= 42195:
        return f"{m / 42195:.1f} marathons"
    if m >= 8848:
        return f"{m / 8848:.1f} × the height of Everest"
    return f"{m / 100:.0f} sprints of 100 m"


def estimates(st, early=False):
    """{char: (lifetime metres, per-mount Counter, basis)} or (None, days left)"""
    since = dt.datetime.fromisoformat(st.get("since", now_iso()))
    days = (dt.datetime.now() - since).days
    if days < ESTIMATE_DAYS and not early:
        return None, ESTIMATE_DAYS - days
    chars, api = st["chars"], st.get("api", {})
    acct_m = sum(total(c) for c in chars.values())
    acct_s = sum(secs(c) for c in chars.values())
    acct_mounts = collections.Counter()
    for c in chars.values():
        acct_mounts.update(per_mount(c))
    out = {}
    for name in sorted(set(chars) | set(api)):
        c, a = chars.get(name), api.get(name)
        tracked, tracked_s = (total(c), secs(c)) if c else (0.0, 0.0)
        if c and tracked_s >= 3600:
            rate, mounts, basis = tracked / tracked_s, per_mount(c), "own pace"
        elif acct_s >= 3600:
            rate, mounts, basis = acct_m / acct_s, acct_mounts, "account pace"
        else:
            continue
        if not a:
            out[name] = (tracked, per_mount(c) if c else collections.Counter(), "tracked only, no API data")
            continue
        past = rate * max(a["age"] - tracked_s, 0)
        msum = sum(mounts.values()) or 1
        split = collections.Counter({k: past * v / msum for k, v in mounts.items()})
        if c:
            split.update(per_mount(c))
        out[name] = (past + tracked, split, basis)
    return out, 0


def cmd_summary(st, args):
    chars = st["chars"]
    if not chars:
        print("Nothing tracked yet. Is the daemon running?  systemctl --user status gw2-distance")
        return
    all_m = sum(total(c) for c in chars.values())
    mounts = collections.Counter()
    modes = collections.Counter()
    for c in chars.values():
        mounts.update(per_mount(c))
        modes.update(c["modes"])
    print(f"Tracked since {st['since'][:10]}: {fmt(all_m)}  ({fun(all_m)})")
    print(f"Today {fmt(st['days'].get(today(), 0))}   last 7 days {fmt(week(st))}\n")
    print("By mount")
    for k, m in mounts.most_common():
        print(f"  {k:<14} {fmt(m):>10}  {bar(m, all_m)}")
    print("\nBy game mode")
    for k, m in modes.most_common():
        print(f"  {k:<14} {fmt(m):>10}  {bar(m, all_m)}")
    print()
    cmd_chars(st, args, brief=True)
    est, left = estimates(st)
    if est is None:
        print(f"\nLifetime estimates unlock in {left} days (gw2-distance estimate --now for a preview).")


def cmd_chars(st, args, brief=False):
    rows = sorted(st["chars"].items(), key=lambda kv: -total(kv[1]))
    print(f"{'Character':<22} {'distance':>10} {'played':>8} {'avg moving':>11}  favourite")
    for name, c in rows:
        m = total(c)
        fav = per_mount(c).most_common(1)
        print(f"{name:<22} {fmt(m):>10} {hours(secs(c)):>8} {speed(m, secs(c, 1)):>11}  "
              f"{fav[0][0] if fav else '-'}")
        if not brief:
            for k, v in per_mount(c).most_common():
                print(f"    {k:<14} {fmt(v):>10}")
            print(f"    climbed {fmt(c['climb'])}, descended {fmt(c['descent'])}"
                  + (f", as commander {fmt(c['commander'])}" if c["commander"] else ""))


def cmd_speeds(st, args):
    agg = collections.defaultdict(lambda: [0.0, 0.0, 0.0])
    top = {}
    for c in st["chars"].values():
        for k, b in c["buckets"].items():
            for i in range(3):
                agg[k][i] += b[i]
        for k, v in c["top"].items():
            top[k] = max(top.get(k, 0), v)
    print(f"{'mount':<14} {'out of combat':>14} {'in combat':>11} {'top speed':>10} {'moving':>8}")
    for mount in sorted({k.split('|')[0] for k in agg}, key=lambda m: -(agg[m + '|calm'][0] + agg[m + '|combat'][0])):
        calm, fight = agg[mount + "|calm"], agg[mount + "|combat"]
        moving = calm[1] + fight[1]
        present = calm[2] + fight[2]
        print(f"{mount:<14} {speed(calm[0], calm[1]):>14} {speed(fight[0], fight[1]):>11} "
              f"{speed(top.get(mount, 0), 1):>10} {100 * moving / present if present else 0:>7.0f}%")
    print("\nspeeds are averages while moving; 'moving' = share of the time spent not standing still")


def cmd_maps(st, args):
    maps = collections.Counter()
    for c in st["chars"].values():
        maps.update(c["maps"])
    names = st.get("map_names", {})
    for mid, m in maps.most_common(int(args[0]) if args and args[0].isdigit() else 20):
        print(f"  {names.get(mid) or 'map ' + mid:<40} {fmt(m):>10}")


def cmd_records(st, args):
    rec = st.get("records", {})
    days = st["days"]
    if days:
        d = max(days, key=days.get)
        print(f"Best day             {fmt(days[d]):>10}  {d}")
    if "session" in rec:
        r = rec["session"]
        print(f"Longest session      {fmt(r['m']):>10}  {r['char']}, {r['when'][:10]}")
    if "stretch" in rec:
        r = rec["stretch"]
        print(f"Longest non-stop     {fmt(r['m']):>10}  {r['char']}, {r['when'][:10]}")
    best = max(((v, k, n) for n, c in st["chars"].items() for k, v in c["top"].items()), default=None)
    if best:
        print(f"Fastest              {speed(best[0], 1):>10}  {best[2]} on {best[1]}")
    climb = max(st["chars"].items(), key=lambda kv: kv[1]["climb"], default=None)
    if climb:
        print(f"Most climbed         {fmt(climb[1]['climb']):>10}  {climb[0]}")


def cmd_estimate(st, args):
    est, left = estimates(st, early="--now" in args)
    if est is None:
        print(f"Estimates need {ESTIMATE_DAYS} days of tracking, {left} to go. --now shows a rough preview.")
        return
    if "--now" in args:
        print("PREVIEW: based on less than a month of tracking, expect big swings.\n")
    if not st.get("api"):
        print("No API data yet (needs an API key with the 'characters' permission).\n")
    grand = collections.Counter()
    print(f"{'Character':<22} {'lifetime (est.)':>16}  basis")
    for name, (m, split, basis) in sorted(est.items(), key=lambda kv: -kv[1][0]):
        grand.update(split)
        print(f"{name:<22} {fmt(m):>16}  {basis}")
    g = sum(grand.values())
    print(f"\nAccount lifetime ≈ {fmt(g)}  ({fun(g)})")
    for k, m in grand.most_common():
        print(f"  {k:<14} {fmt(m):>10}")
    print("\nPast distance = your tracked pace × played time from the API. Mount shares assume you always "
          "played like now, so older characters get mount distance from before mounts existed.")


def cmd_live(st, args):
    try:
        while True:
            try:
                d = json.load(open(LIVE))
            except (OSError, ValueError):
                d = {}
            if not d.get("playing") or time.time() - d.get("t", 0) > 10:
                line = "not in game"
            else:
                line = (f"{d['char']}  {d['mount']}{' ⚔' if d['combat'] else ''}  "
                        f"{speed(d['speed'], 1)}  session {fmt(d['session_m'])}  today {fmt(d['today_m'])}")
            print("\r\033[K" + line, end="", flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        print()


def main():
    global UNIT, UNIT_NAME
    args = sys.argv[1:]
    if "--units" in args:
        i = args.index("--units")
        if i + 1 < len(args) and args[i + 1] == "game":
            UNIT, UNIT_NAME = 0.0254, "units"
        del args[i:i + 2]
    cmd = args.pop(0) if args else "summary"
    if cmd == "daemon":
        Collector().run()
        return
    fn = {"summary": cmd_summary, "chars": cmd_chars, "speeds": cmd_speeds, "maps": cmd_maps,
          "records": cmd_records, "estimate": cmd_estimate, "live": cmd_live}.get(cmd)
    if not fn:
        print(open(__file__).read().split("\nimport")[0].replace("# ", "").replace("#", ""))
        sys.exit(1)
    fn(load(), args)


if __name__ == "__main__":
    main()
