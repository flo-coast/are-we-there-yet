#!/usr/bin/env python3
# Are We There Yet? (awty): counts how far your GW2 characters move. Reads only MumbleLink (the official overlay
# interface), never touches the game. Under Proton the link is a Wine file mapping inside Gw2-64.exe,
# found via /proc/<pid>/maps and read via /proc/<pid>/mem (allowed for the same user).
#
#   awty daemon        collect (runs as a user service, idles while GW2 isn't running)
#   awty [summary]     overall, today, mounts, game modes, speeds, characters
#   awty chars|maps|speeds|records|estimate [--now]|live
#   awty waypoints     waypoint uses, teleported distance, estimated costs
#   awty travel        every teleport by kind: waypoints, passes/portals/tomes, home instance, borders
#   awty mounts        mount-ups, ride times, swaps, mid-air dismounts
#   awty days          per-day averages, top days, weekdays, time of day, streaks, sessions
#   awty skills        movement skills: blinks, dodges, leaps and dashes
#   awty falls         falls by height, landings, deaths after a fall
#   awty heatmap [map name|id|all] [--kind foot,mount,glide,swim] [--open]
#   awty probe         live view of the glide/swim detection, for tuning [detect] in config.toml
#   awty water here [radius]|none|reset|list    lakes above sea level, maps without sea
#   --units game               show game units (1 unit = 1 inch) instead of metres
import collections, datetime as dt, json, math, os, signal, struct, sys, threading, time
import tomllib, urllib.request

HOME = os.path.expanduser("~")
DATA = os.environ.get("AWTY_DATA", f"{HOME}/.local/share/awty/stats.json")
LIVE = os.environ.get("AWTY_LIVE", f"/run/user/{os.getuid()}/awty/live.json")
CONFIGS = [f"{HOME}/.config/awty/config.toml", f"{HOME}/.config/gw2-touchbar/config.toml"]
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
VERSION = "0.9.0-beta"
UNIT = 1.0            # metres per shown unit, set by --units
UNIT_NAME = "m"
HEAT = os.path.join(os.path.dirname(DATA), "heat.json")
WATER = f"{HOME}/.config/awty/water.json"
CACHE = f"{HOME}/.cache/awty"
PICS = f"{HOME}/Pictures/awty"
CELL = 10.0           # heatmap cell, metres
# Glide and swim are guessed from movement, MumbleLink has no flag for them. Tune in config.toml
# [detect] after watching `awty probe` in game.
DETECT = dict(
    half_window=1.0,          # seconds before and after a sample that decide its state
    glide_min_h=4.0,          # m/s forward; glide 7.5-9.9 (slower when braking), so this only rules out standing
    glide_sink_min=2.6,       # m/s down; gliding sinks at a fixed 2.87 whatever the forward speed
    glide_sink_max=3.1,       # m/s down
    glide_sink_std=0.2,       # spread of 0.5 s sink speeds; glide 0.10-0.20, slopes mostly 0.26+
    updraft_rise=4.0,         # m/s up for 2 s on foot = updraft or ley line (uphill running stays below)
    sea_level=0.0,            # y of the open water surface in most maps
    swim_below=0.9,           # metres below the surface = swimming
    run_base=7.47,            # m/s, GW2's 294 units/s on foot
    swim_base=7.47,           # m/s without swim-speed infusion (assumed, set yours after a swim without it)
)
AIRBORNE = {"glide", "swim", "griffon", "skyscale", "skimmer", "skiff"}   # height is part of moving there
NO_FALL_DAMAGE = {"1596"}   # maps without fall damage (home instances); add more in config.toml [falls] maps
FALL_START = 6.0            # m/s down = falling, gliding sinks at 2.9
FALL_MIN = 3.0              # metres; smaller drops are steps and hops
TIERS = [(0.9, "slowed"), (1.1, "normal"), (1.29, "+25%"), (1.42, "swiftness +33%"), (1.85, "other boost"),
         (9e9, "superspeed")]


def steady_speed(win, flat):
    """mean 3D speed over the window if it held steady (and was level ground when flat), else None"""
    ch, j = [], 0
    for k in range(len(win)):
        while j < len(win) and win[j][0] < win[k][0] + 0.5:
            j += 1
        if j < len(win):
            a, b = win[k][1]["pos"], win[j][1]["pos"]
            ch.append((math.dist(a, b) / (win[j][0] - win[k][0]), (b[1] - a[1]) / (win[j][0] - win[k][0])))
    if len(ch) < 8:
        return None
    v = sum(c[0] for c in ch) / len(ch)
    sd = math.sqrt(sum((c[0] - v) ** 2 for c in ch) / len(ch))
    if v < 1.0 or sd > 0.08 * v or (flat and abs(sum(c[1] for c in ch) / len(ch)) > 0.5):
        return None
    return v


def tier(v, base):
    r = v / base
    return next(name for lim, name in TIERS if r < lim)


def load_detect():
    for p in CONFIGS[:1]:
        try:
            DETECT.update({k: float(v) for k, v in tomllib.load(open(p, "rb")).get("detect", {}).items()
                           if k in DETECT})
        except (OSError, ValueError):
            pass


def load_water():
    """{map id: [[x, z, surface y, radius], ...]} or a map id: "none" (no sea in that map)"""
    try:
        return json.load(open(WATER))
    except (OSError, ValueError):
        return {}


def surface(water, map_id, x, z):
    spots = water.get(str(map_id))
    if spots == "none":
        spots, sea = [], None
    else:
        sea = DETECT["sea_level"]
    best = None
    for sx, sz, sy, r in spots or []:
        dd = math.hypot(x - sx, z - sz)
        if dd <= r and (best is None or dd < best[0]):
            best = (dd, sy)
    return best[1] if best else sea


def classify(win, i, water):
    """state of win[i]: its mount, or swim / glide / foot, from the samples around it"""
    s = win[i][1]
    if s["mount"] != "foot":
        return s["mount"]
    rt = s.get("rt")
    if rt is not None:                      # exact states from Raidcore's RTAPI via the Nexus addon
        return "swim" if rt & 24 else "glide" if rt & 32 else "foot"
    x, y, z = s["pos"]
    lvl = surface(water, s["map_id"], x, z)
    if lvl is not None and y < lvl - DETECT["swim_below"]:
        return "swim"
    if any(x[1]["mount"] != "foot" for x in win):
        return "foot"                       # mounting or dismounting, the momentum isn't wings
    vh, vz = [], []
    for (t0, a), (t1, b) in zip(win, win[1:]):
        gap = t1 - t0
        if gap <= 0 or a["mount"] != "foot":
            continue
        dx, dy, dz = (p - q for p, q in zip(b["pos"], a["pos"]))
        if math.sqrt(dx * dx + dy * dy + dz * dz) / gap > TELEPORT:
            return "foot"
        vh.append(math.hypot(dx, dz) / gap)
        vz.append(dy / gap)
    if len(vz) < 12:
        return "foot"
    mh, mz = sum(vh) / len(vh), sum(vz) / len(vz)
    # evenness over half-second pieces: single 0.1 s steps jitter with the game's frame timing
    chunks, j = [], 0
    for k in range(len(win)):
        while j < len(win) and win[j][0] < win[k][0] + 0.5:
            j += 1
        if j < len(win):
            chunks.append((win[j][1]["pos"][1] - win[k][1]["pos"][1]) / (win[j][0] - win[k][0]))
    if len(chunks) < 5:
        return "foot"
    cz = sum(chunks) / len(chunks)
    sd = math.sqrt(sum((v - cz) ** 2 for v in chunks) / len(chunks))
    if mh >= DETECT["glide_min_h"] and DETECT["glide_sink_min"] <= -mz <= DETECT["glide_sink_max"] \
            and sd <= DETECT["glide_sink_std"]:
        return "glide"
    if mz >= DETECT["updraft_rise"] and min(vz) > 0:
        return "glide"
    return "foot"


def heat_kind(state):
    return state if state in ("foot", "glide", "swim") else "mount"


# ---------------------------------------------------------------- MumbleLink

def game_dir():
    """the GW2 folder (for the Nexus addon's files): config game_dir, else the Steam libraries"""
    try:
        gd = tomllib.load(open(CONFIGS[0], "rb")).get("game_dir")
        if gd:
            return os.path.expanduser(gd)
    except (OSError, ValueError):
        pass
    libs = [f"{HOME}/.local/share/Steam", f"{HOME}/.steam/steam"]
    try:
        import re
        libs += re.findall(r'"path"\s+"([^"]+)"', open(f"{HOME}/.local/share/Steam/steamapps/libraryfolders.vdf").read())
    except OSError:
        pass
    for lib in libs:
        d = f"{lib}/steamapps/common/Guild Wars 2"
        if os.path.exists(f"{d}/Gw2-64.exe"):
            return d
    return None


def addon_dir():
    g = game_dir()
    return f"{g}/addons/awty" if g and os.path.isdir(f"{g}/addons") else None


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
    req = urllib.request.Request(f"{API}/{path}", headers={"User-Agent": "are-we-there-yet"})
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
        self.history = collections.deque()  # booked samples, the 'before' half of the window
        self.pending = collections.deque()  # (t, state) not yet booked, waiting for the samples after them
        self.heat = self.load_heat()
        self.heat_at = time.monotonic()
        self.water, self.water_mtime, self.water_at = {}, None, -99.0
        self.last_state = "foot"
        self.no_fall = set(NO_FALL_DAMAGE)
        try:
            self.no_fall |= {str(m) for m in tomllib.load(open(CONFIGS[0], "rb")).get("falls", {}).get("maps", [])}
        except (OSError, ValueError):
            pass
        self.seen = None                    # (char, map, map_type, pos, t) of the last raw sample
        self.fall = None                    # running fall: {top, t, char, map}
        self.sess_rec = None                # current entry of st["sessions"]
        self.ride = None                    # (mount, since)
        self.dismount_t = -99.0
        self.last_dismount = -99.0
        self.hopbuf = collections.deque()
        self.hop = None
        self.movebuf = collections.deque()
        self.burst = None
        self.skill_spans = collections.deque()  # (start, end) raw times of movement skills
        if not self.st.get("top_v2"):           # older top speeds on foot/swimming included leaps and falls
            for c in self.st["chars"].values():
                for m in ("foot", "swim"):
                    c["top"].pop(m, None)
            self.st["top_v2"] = True
        self.adir = addon_dir()
        self.rt_mtime, self.rt_flags, self.rt_prev = None, None, None
        self.ui_at = 0.0
        self.ui_thread = None
        self.fall_watch = None              # after a landing: {pos, rec, t}; a respawn while still = death

    @staticmethod
    def load_heat():
        try:
            return json.load(open(HEAT))
        except (OSError, ValueError):
            return {}

    def save_heat(self):
        os.makedirs(os.path.dirname(HEAT), exist_ok=True)
        with open(HEAT + ".part", "w") as f:
            json.dump(self.heat, f, separators=(",", ":"))
        os.replace(HEAT + ".part", HEAT)

    def check_water(self, t):
        if t - self.water_at < 10:
            return
        self.water_at = t
        try:
            m = os.path.getmtime(WATER)
        except OSError:
            m = None
        if m != self.water_mtime:
            self.water, self.water_mtime = load_water(), m

    def feed(self, s, t):
        """queue a raw sample, book every queued one whose surroundings are known; s None = flush"""
        if s is not None and self.pending:
            last = self.pending[-1][1]
            if (last["char"], last["map_id"]) != (s["char"], s["map_id"]):
                self.feed(None, t)
        if s is not None:
            self.pending.append((t, s))
        h = DETECT["half_window"]
        v = 0.0
        while self.pending and (s is None or t - self.pending[0][0] >= h):
            t0 = self.pending[0][0]
            win = [x for x in self.pending if x[0] <= t0 + h]
            past = [x for x in self.history if x[0] >= t0 - h]
            state = classify(past + win, len(past), self.water)
            whole = past + win
            t0, raw = self.pending.popleft()
            gap = t0 - self.history[-1][0] if self.history else 0.0
            self.history.append((t0, raw))
            self.last_state = state
            v = self.step(dict(raw, mount=state), t0)
            self.track_fall(state, raw, t0)
            if state in ("foot", "swim") and 0 < gap < 0.5:
                sv = steady_speed(whole, flat=state == "foot")
                if sv:
                    c = self.st["chars"][raw["char"]]
                    hist = c.setdefault("speedhist", {}).setdefault(state, {})
                    k = f"{round(sv * 4) / 4:.2f}"
                    hist[k] = round(hist.get(k, 0.0) + gap, 2)
        while self.history and self.history[0][0] < t - 2 * h - 1:
            self.history.popleft()
        if s is None:
            self.history.clear()
        return v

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
        if s["mount"] not in AIRBORNE:
            d = math.hypot(dx, dz)          # on the ground only distance across it counts: no jumps on the spot, no falls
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
            if self.sess_rec:
                self.sess_rec["m"] = round(self.sess_rec["m"] + d, 1)
            hk = heat_kind(s["mount"])
            cell = f"{int(s['pos'][0] // CELL)},{int(s['pos'][2] // CELL)}"
            cells = self.heat.setdefault(mid, {}).setdefault(hk, {})
            cells[cell] = round(cells.get(cell, 0.0) + d, 1)
            if s["mount"] == "swim":
                lvl = surface(self.water, s["map_id"], s["pos"][0], s["pos"][2]) or 0.0
                depth = lvl - s["pos"][1]
                if depth > self.st["records"].get("dive", {}).get("m", 0):
                    self.st["records"]["dive"] = {"m": round(depth, 1), "char": s["char"], "when": now_iso(),
                                                  "map": mid}
        self.window.append((t, d))
        while self.window and t - self.window[0][0] > 1.0:
            self.window.popleft()
        span = t - self.window[0][0] if self.window else 0
        if span >= 0.8:
            v = sum(x for _, x in list(self.window)[1:]) / span    # first entry is before the span
            m = s["mount"]
            clean = m not in ("foot", "swim") or not (self.fall or self.skill_near(t - 1.0, t) or t - self.last_dismount < 3)
            if clean and v > c["top"].get(m, 0.0):
                c["top"][m] = round(v, 2)
                c.setdefault("top_at", {})[m] = {"when": now_iso(), "map": str(s["map_id"])}
        rec = self.st["records"]
        if self.stretch > rec.get("stretch", {}).get("m", 0):
            rec["stretch"] = {"m": round(self.stretch, 1), "char": s["char"], "when": now_iso()}
        if self.session["m"] > rec.get("session", {}).get("m", 0):
            rec["session"] = {"m": round(self.session["m"], 1), "char": s["char"], "when": now_iso()}
        return d / gap

    def air_dismount(self, raw, t):
        if 0 <= t - self.dismount_t < 2.5:
            c = self.st["chars"][raw["char"]]
            c["air_dismounts"] = c.get("air_dismounts", 0) + 1
            self.dismount_t = -99.0

    def track_fall(self, state, raw, t):
        if state == "glide":
            self.air_dismount(raw, t)
        """falls from the booked samples: start at 6 m/s down, end on ground, in water, or caught by wings/mount"""
        recent = [x for x in self.history if x[0] >= t - 0.4]
        vz = 0.0
        if len(recent) >= 3 and recent[-1][0] > recent[0][0]:
            vz = (recent[-1][1]["pos"][1] - recent[0][1]["pos"][1]) / (recent[-1][0] - recent[0][0])
        y = raw["pos"][1]
        f = self.fall
        if f and (f["char"], f["map"]) != (raw["char"], raw["map_id"]):
            f = self.fall = None
        if f is None:
            if state == "foot" and vz < -FALL_START:
                top = max(x[1]["pos"][1] for x in self.history if x[0] >= t - 3)   # where the drop began
                self.fall = {"top": top, "t": t, "char": raw["char"], "map": raw["map_id"], "low": y}
                self.air_dismount(raw, t)
            return
        f["low"] = min(f["low"], y)
        if state == "foot" and vz < -5.0:
            return                              # still falling; slopes and stairs sink slower
        how = "ground" if state == "foot" else "water" if state == "swim" else "caught"
        h = f["top"] - (y if how != "caught" else f["low"])
        self.fall = None
        if h < FALL_MIN:
            return
        mid = str(raw["map_id"])
        rec = {"when": now_iso(), "char": raw["char"], "map": mid, "m": round(h, 1), "end": how,
               "secs": round(t - f["t"], 1), "no_damage": mid in self.no_fall}
        self.st.setdefault("falls", []).append(rec)
        if how == "ground" and not rec["no_damage"]:
            self.fall_watch = {"pos": raw["pos"], "rec": rec, "t": t, "moved": False}

    def note_activity(self, s, t, old):
        """play time per day and hour, sessions, mount-ups, ride times, from the raw samples"""
        c = self.st["chars"].get(s["char"])
        if c is None:
            c = self.st["chars"][s["char"]] = new_char(s["prof"])
        fresh = not old or old[0] != s["char"] or t - old[4] > 180
        gap = 0.0 if fresh else min(t - old[4], 1.0)
        now = dt.datetime.now()
        day = self.st.setdefault("daily", {}).setdefault(now.date().isoformat(), {"s": 0.0, "ups": 0, "chars": []})
        day["s"] = round(day["s"] + gap, 1)
        if s["char"] not in day["chars"]:
            day["chars"].append(s["char"])
        hours_ = self.st.setdefault("hours", {})
        hours_[str(now.hour)] = round(hours_.get(str(now.hour), 0.0) + gap, 1)
        if s["combat"]:
            c["combat_s"] = round(c.get("combat_s", 0.0) + gap, 1)
        if fresh or not self.sess_rec:
            self.sess_rec = {"start": now_iso(), "end": now_iso(), "char": s["char"], "s": 0.0, "m": 0.0,
                             "maps": []}
            self.st.setdefault("sessions", []).append(self.sess_rec)
            self.ride = None
        r = self.sess_rec
        r["end"], r["s"] = now_iso(), round(r["s"] + gap, 1)
        if str(s["map_id"]) not in r["maps"]:
            r["maps"].append(str(s["map_id"]))
        seen_maps = c.setdefault("maps_seen", [])
        if str(s["map_id"]) not in seen_maps:
            seen_maps.append(str(s["map_id"]))
        self.detect_hop(s, t, fresh, c, day)
        self.detect_moves(s, t, fresh, c, day)
        rt = s.get("rt")
        if rt is not None:
            p = self.rt_prev
            if p is not None and not fresh:
                if rt & 2 and not p & 2:
                    c["downs"] = c.get("downs", 0) + 1
                    day["downs"] = day.get("downs", 0) + 1
                if not rt & 3 and p & 3:        # alive or downed -> dead
                    c["deaths"] = c.get("deaths", 0) + 1
                    day["deaths"] = day.get("deaths", 0) + 1
                    w = self.fall_watch
                    if w and t - w["t"] < 5:
                        w["rec"]["died"] = True
                        self.fall_watch = None
            self.rt_prev = rt
        m = s["mount"]
        prev = self.ride[0] if self.ride else "foot"
        if m != prev:
            rides = c.setdefault("rides", {})
            if prev != "foot":                  # a ride ended: count, time, longest
                rr = rides.setdefault(prev, {"n": 0, "s": 0.0, "max": 0.0})
                dur = t - self.ride[1]
                rr["n"] += 1
                rr["s"] = round(rr["s"] + dur, 1)
                rr["max"] = round(max(rr["max"], dur), 1)
            if prev != "foot" and m != "foot":
                c["swaps"] = c.get("swaps", 0) + 1
            if m != "foot":
                c.setdefault("ups", {})[m] = c.get("ups", {}).get(m, 0) + 1
                day["ups"] += 1
            else:
                self.dismount_t = t
                self.last_dismount = t
            self.ride = (m, t) if m != "foot" else None

    def add_move(self, c, day, kind, m, combat, secs=0.0):
        mv = c.setdefault("moves", {}).setdefault(kind, {"n": 0, "m": 0.0, "combat": 0})
        mv["n"] += 1
        mv["m"] = round(mv["m"] + m, 1)
        mv["combat"] += int(combat)
        day.setdefault("moves", {})[kind] = day.get("moves", {}).get(kind, 0) + 1
        rec = self.st["records"].setdefault("moves", {})
        if m > rec.get(kind, {}).get("m", 0):
            rec[kind] = {"m": round(m, 1), "char": self.sess_rec["char"] if self.sess_rec else "", "when": now_iso(),
                         "secs": round(secs, 2)}

    def skill_near(self, a, b):
        """was a movement skill (or any speed burst) going on between raw times a and b?"""
        while self.skill_spans and self.skill_spans[0][1] < a - 10:
            self.skill_spans.popleft()
        return any(x0 <= b and x1 >= a for x0, x1 in self.skill_spans)

    def detect_moves(self, s, t, fresh, c, day):
        """movement skills on foot or swimming: blinks (instant 4-45 m) and bursts (dodge, leap, dash)"""
        mb = self.movebuf
        if fresh or s["mount"] != "foot" or (mb and mb[-1][2] != s["map_id"]):
            mb.clear()
            self.burst = None
            if s["mount"] != "foot":
                return
        if mb:
            pt, pp, _, _ = mb[-1]
            gap = t - pt
            d = math.dist(pp, s["pos"])
            if 0 < gap < 0.5 and 4 < d < 45 and d / gap > 60:
                self.add_move(c, day, "blink", d, s["combat"])
                self.skill_spans.append((t - 0.3, t + 0.3))
                mb.clear()                      # the jump isn't a speed for the burst check
                self.burst = None
        mb.append((t, s["pos"], s["map_id"], s["combat"]))
        while mb and t - mb[0][0] > 3.0:
            mb.popleft()
        recent = [x for x in mb if t - x[0] <= 0.25]
        if len(recent) < 2 or recent[-1][0] - recent[0][0] < 0.1:
            return
        a, b = recent[0], recent[-1]
        v = math.hypot(b[1][0] - a[1][0], b[1][2] - a[1][2]) / (b[0] - a[0])
        vz = (b[1][1] - a[1][1]) / (b[0] - a[0])
        span = [x for x in mb if 0.5 <= t - x[0] <= 2.5]     # average over 2 s: single steps jitter
        base = 0.0
        if len(span) >= 2 and span[-1][0] > span[0][0]:
            base = sum(math.hypot(q[1][0] - p[1][0], q[1][2] - p[1][2]) for p, q in zip(span, span[1:])) \
                / (span[-1][0] - span[0][0])
        limit = max(11.5, 1.4 * base)
        bu = self.burst
        if bu is None:
            if v > limit and vz > -5:
                self.burst = {"t": t, "pos": a[1], "limit": limit, "combat": s["combat"], "path": 0.0, "last": b[1]}
                self.skill_spans.append([t - 0.3, t + 2.0])     # closed properly when the burst ends
            return
        bu["path"] += math.dist(bu["last"], s["pos"])
        bu["last"] = s["pos"]
        bu["combat"] = bu["combat"] or s["combat"]
        if vz < -5 or t - bu["t"] > 1.5:
            self.burst = None                   # falling, or a lasting speed change (superspeed)
        elif v < bu["limit"]:
            dur = t - bu["t"]
            self.burst = None
            if self.skill_spans and isinstance(self.skill_spans[-1], list):
                self.skill_spans[-1][1] = t + 0.3
            if dur >= 0.15 and bu["path"] >= 3:
                self.add_move(c, day, "dodge-sized" if bu["path"] < 9.5 and dur <= 0.9 else "leap or dash",
                              bu["path"], bu["combat"], dur)

    def detect_hop(self, s, t, fresh, c, day):
        """jumps: a rise from level that peaks and comes down again (foot 0.6-3.5 m, mounts up to 40 m)"""
        hb = self.hopbuf
        if fresh or (hb and (hb[-1][2] != s["map_id"] or math.dist(hb[-1][1], s["pos"]) > 25)):
            hb.clear()
            self.hop = None
        hb.append((t, s["pos"], s["map_id"]))
        while hb and t - hb[0][0] > 0.7:
            hb.popleft()
        y = s["pos"][1]
        h = self.hop
        if h:
            h["apex"] = max(h["apex"], y)
            limit = 3.5 if h["mount"] == "foot" else 40.0
            if not h.get("counted"):
                if s["mount"] != h["mount"] or t - h["t"] > 4 or h["apex"] - h["y0"] > limit:
                    self.hop = None
                elif y < h["apex"] - 0.5:
                    if h["apex"] - h["y0"] >= 0.6:
                        m = h["mount"]
                        c.setdefault("hops", {})[m] = c.get("hops", {}).get(m, 0) + 1
                        day["hops"] = day.get("hops", 0) + 1
                        high = round(h["apex"] - h["y0"], 2)
                        if high > c.setdefault("jump_max", {}).get(m, 0):
                            c["jump_max"][m] = high
                        h["counted"] = True     # now wait for the landing, for the air time
                    else:
                        self.hop = None
            else:
                landed = abs(y - h["lasty"]) < 0.02 or y <= h["y0"] + 0.1
                if landed or s["mount"] != h["mount"] or t - h["t"] > 4:
                    air = c.setdefault("airtime", {})
                    air[h["mount"]] = round(air.get(h["mount"], 0.0) + (t - h["t"]), 2)
                    self.hop = None
            if self.hop:
                h["lasty"] = y
            return
        old = [x for x in hb if t - x[0] >= 0.25]
        mid = [x for x in hb if 0.1 <= t - x[0] < 0.25]
        if not old or not mid:
            return
        before = (mid[-1][1][1] - old[0][1][1]) / max(mid[-1][0] - old[0][0], 0.05)
        now_v = (y - mid[-1][1][1]) / max(t - mid[-1][0], 0.05)
        lvl = surface(self.water, s["map_id"], s["pos"][0], s["pos"][2])
        if before <= 0.8 and now_v > 2.5 and (lvl is None or y > lvl - 0.5):
            self.hop = {"t": t, "y0": mid[-1][1][1], "apex": y, "mount": s["mount"], "lasty": y}

    def read_rt(self):
        """character state flags the Nexus addon writes from RTAPI, or None (no addon, no RTAPI, stale)"""
        if not self.adir:
            return None
        p = f"{self.adir}/rt.txt"
        try:
            m = os.path.getmtime(p)
        except OSError:
            return None
        if time.time() - m > 0.6:
            return None
        if m != self.rt_mtime:
            self.rt_mtime = m
            try:
                parts = open(p).read().split()
                self.rt_flags = int(parts[0]) if parts and parts[0] != "-" else None
            except (OSError, ValueError):
                self.rt_flags = None
        return self.rt_flags

    def write_ui(self, live):
        """all statistics for the in-game window and the desktop app"""
        try:
            here = os.path.dirname(os.path.abspath(__file__))
            if here not in sys.path:
                sys.path.insert(0, here)    # python -I leaves the script's folder out
            import ui_export
            with self.lock:
                st = json.loads(json.dumps(self.st))
            tabs = ui_export.build(st, live)
            ui_export.write(os.path.join(os.path.dirname(DATA), "ui.json"),
                            json.dumps({"t": time.time(), "live": live, "tabs": tabs}))
            if self.adir:
                ui_export.write(f"{self.adir}/ui.txt", ui_export.to_txt(tabs))
        except Exception as e:
            print("ui:", type(e).__name__, e, flush=True)

    def note_jump(self, s, t):
        """log map changes and in-map jumps; `waypoints` decides later which of them were waypoints"""
        old, self.seen = self.seen, (s["char"], s["map_id"], s["map_type"], s["pos"], t)
        self.note_activity(s, t, old)
        w = self.fall_watch
        if w:
            if s["char"] != w["rec"]["char"] or t - w["t"] > 900:
                self.fall_watch = w = None
            elif s["mount"] != "foot":
                self.fall_watch = w = None      # mounted up: alive
            elif str(s["map_id"]) == w["rec"]["map"] and math.dist(s["pos"], w["pos"]) <= 1.5:
                pass                            # lying still: dead, downed, or just standing
            elif old and old[1] == s["map_id"] and math.dist(old[3], s["pos"]) < 25 and t - old[4] < 1:
                self.fall_watch = w = None      # walked away: survived
        if w and old and old[1] != s["map_id"]:
            self.fall_watch = w = None          # left the map (portal, login): not a respawn
        if w and old and math.dist(old[3], s["pos"]) > 25:
            w["rec"]["died"] = True             # respawned at a waypoint of this map without moving first
            self.fall_watch = None
        if not old or old[0] != s["char"] or t - old[4] > 180:
            return
        gap = t - old[4]
        d = math.dist(old[3], s["pos"])
        if old[1] == s["map_id"] and not (d > 25 and (gap > 1.0 or d / max(gap, 0.01) > TELEPORT)):
            return
        self.st.setdefault("jumps", []).append({
            "when": now_iso(), "char": s["char"], "gap": round(gap, 1),
            "from": [old[1], *(round(v, 1) for v in old[3])], "to": [s["map_id"], *(round(v, 1) for v in s["pos"])]})

    def write_live(self, s, v):
        try:
            os.makedirs(os.path.dirname(LIVE), exist_ok=True)
            out = {"t": time.time(), "playing": bool(s)}
            if s:
                out.update(char=s["char"], map_id=s["map_id"], mount=self.last_state, combat=s["combat"], speed=round(v, 2),
                           session_m=round(self.session["m"], 1), today_m=round(self.st["days"].get(today(), 0), 1))
            with open(LIVE + ".part", "w") as f:
                json.dump(out, f)
            os.replace(LIVE + ".part", LIVE)
            if self.adir:
                os.makedirs(self.adir, exist_ok=True)
                line = "\t".join(str(x) for x in (
                    out.get("char", ""), out.get("mount", ""), int(out.get("combat", False)),
                    f"{out.get('speed', 0):.1f}", fmt(out.get("session_m", 0)), fmt(out.get("today_m", 0)))) \
                    if s else "-"
                with open(f"{self.adir}/live.txt.part", "w", encoding="utf-8") as f:
                    f.write(line + "\n")
                os.replace(f"{self.adir}/live.txt.part", f"{self.adir}/live.txt")
        except OSError:
            pass

    def run(self):
        load_detect()
        threading.Thread(target=self.api_loop, daemon=True).start()
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        last_live, speeds = 0.0, collections.deque()
        while not stop.is_set():
            s = self.link.read()
            t = time.monotonic()
            if s is None:
                if self.pending:
                    with self.lock:
                        self.feed(None, t)
                self.prev = None
                if self.session["char"] and self.link.mem is None:     # GW2 closed, not a loading screen
                    self.session = {"start": None, "m": 0.0, "char": ""}
                if t - last_live > 5:
                    self.write_live(None, 0)
                    last_live = t
                if self.link.mem is None:
                    self.seen = None
                stop.wait(5 if self.link.mem is None else 0.5)
                continue
            self.check_water(t)
            s["rt"] = self.read_rt()
            with self.lock:
                self.note_jump(s, t)
            with self.lock:
                self.feed(s, t)
            if speeds and (speeds[-1][2] != s["map_id"] or math.dist(speeds[-1][1], s["pos"]) > 25):
                speeds.clear()                  # teleport or new map: no speed across it
            speeds.append((t, s["pos"], s["map_id"]))
            while speeds and t - speeds[0][0] > 0.5:
                speeds.popleft()
            if t - last_live >= 0.2:            # live speed over the last half second, 5 times a second
                v = 0.0
                if len(speeds) > 1 and speeds[-1][0] > speeds[0][0]:
                    v = sum(math.dist(a[1], b[1]) for a, b in zip(speeds, list(speeds)[1:])) / (speeds[-1][0] - speeds[0][0])
                self.write_live(s, v)
                last_live = t
            if t - self.ui_at > 3 and not (self.ui_thread and self.ui_thread.is_alive()):
                self.ui_at = t
                try:
                    live = json.load(open(LIVE))
                except (OSError, ValueError):
                    live = None
                self.ui_thread = threading.Thread(target=self.write_ui, args=(live,), daemon=True)
                self.ui_thread.start()
            if t - self.dirty_at > 30:
                with self.lock:
                    save(self.st)
                self.dirty_at = t
            if t - self.heat_at > 120:
                with self.lock:
                    self.save_heat()
                self.heat_at = t
            stop.wait(RATE)
        with self.lock:
            self.feed(None, time.monotonic())
            save(self.st)
            self.save_heat()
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
    return f"{s / 3600:.1f} h" if s >= 3600 else f"{s / 60:.0f} min" if s >= 60 else f"{s:.0f} s"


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
        print("Nothing tracked yet. Is the daemon running?  systemctl --user status awty")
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
        print(f"\nLifetime estimates unlock in {left} days (awty estimate --now for a preview).")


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
    load_detect()
    for state, base in (("foot", DETECT["run_base"]), ("swim", DETECT["swim_base"])):
        hist = collections.Counter()
        for c in st["chars"].values():
            hist.update({float(k): v for k, v in c.get("speedhist", {}).get(state, {}).items()})
        tot = sum(hist.values())
        if tot < 5:
            continue
        avg = sum(k * v for k, v in hist.items()) / tot
        print(f"\nSpeed boosts {'on foot' if state == 'foot' else 'swimming'}  ({hours(tot)} of steady movement, "
              f"average {avg:.2f} m/s = {100 * (avg / base - 1):+.0f}% over base {base:.2f})")
        tiers = collections.Counter()
        for k, v in hist.items():
            if state == "swim":           # infusions come in many sizes, so plain steps of 10%
                pct = round((k / base - 1) * 10) * 10
                tiers["base speed" if pct == 0 else f"{pct:+d}%"] += v
            else:
                tiers[tier(k, base)] += v
        order = [n for _, n in TIERS] if state == "foot" else sorted(tiers, key=lambda n: 0 if n == "base speed" else int(n[:-1]))
        for name in order:
            if tiers[name]:
                print(f"  {name:<16} {100 * tiers[name] / tot:5.1f}%  {bar(tiers[name], tot)}")
    print("\nBoosts are read from speed, GW2 doesn't report buffs. Only steady stretches count"
          " (level ground on foot), so jumps, slopes and turns don't skew it.")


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
        print(f"Fastest              {speed(best[0], 1):>10}  {best[0] * 3.6:.0f} km/h, {best[2]} on {best[1]}"
              f"{where_when(st, st['chars'][best[2]], best[1])}")
    if "dive" in rec:
        r = rec["dive"]
        print(f"Deepest dive         {fmt(r['m']):>10}  {r['char']}, {st.get('map_names', {}).get(r['map'], 'map ' + r['map'])}")
    climb = max(st["chars"].items(), key=lambda kv: kv[1]["climb"], default=None)
    if climb:
        print(f"Most climbed         {fmt(climb[1]['climb']):>10}  {climb[0]}")


def where_when(st, c, mount):
    at = c.get("top_at", {}).get(mount)
    if not at:
        return ""
    return f", {st.get('map_names', {}).get(at['map']) or 'map ' + at['map']}, {at['when'][:16].replace('T', ' ')}"


def speed_records(st):
    """[(mount, m/s, character, where/when)] best per mount over all characters"""
    best = {}
    for n, c in st["chars"].items():
        for m, v in c["top"].items():
            if v > best.get(m, (0,))[0]:
                best[m] = (v, n)
    return [(m, v, n, where_when(st, st["chars"][n], m).lstrip(", ")) for m, (v, n) in
            sorted(best.items(), key=lambda kv: -kv[1][0])]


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


# ---------------------------------------------------------------- heatmap

BASE_ZOOM = {1: 7, 2: 6}          # zoom level whose pixels are the continent coordinates
COLORS = {"foot": (255, 176, 0), "mount": (255, 70, 230), "glide": (60, 225, 255), "swim": (70, 110, 255)}


def cached_json(path, url):
    try:
        return json.load(open(path))
    except (OSError, ValueError):
        d = api_get(url)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(d, open(path, "w"))
        return d


def tile(cont, floor, z, x, y):
    from PIL import Image
    p = f"{CACHE}/tiles/{cont}/{floor}/{z}/{x}_{y}.jpg"
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        try:
            req = urllib.request.Request(f"https://tiles.guildwars2.com/{cont}/{floor}/{z}/{x}/{y}.jpg",
                                         headers={"User-Agent": "are-we-there-yet"})
            with urllib.request.urlopen(req, timeout=15) as r:
                open(p, "wb").write(r.read())
        except Exception:
            return None
    try:
        return Image.open(p).convert("RGB")
    except OSError:
        return None


def render_heat(mid, heat, kinds, name):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    info = cached_json(f"{CACHE}/maps/{mid}.json", f"maps/{mid}")
    cont = info["continent_id"]
    (mx0, my0), (mx1, my1) = info["map_rect"]
    (cx0, cy0), (cx1, cy1) = info["continent_rect"]
    base = BASE_ZOOM.get(cont, 7)
    z = base
    while z > 0 and (cx1 - cx0) / 2 ** (base - z) > 2600:
        z -= 1
    f = 2 ** (base - z)                                   # continent units per output pixel
    w, h = int((cx1 - cx0) / f), int((cy1 - cy0) / f)
    img = Image.new("RGB", (w, h), (20, 20, 24))
    tx0, ty0 = int(cx0 / f // 256), int(cy0 / f // 256)
    tx1, ty1 = int(cx1 / f // 256), int(cy1 / f // 256)
    got = 0
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            t = tile(cont, info.get("default_floor", 1), z, tx, ty)
            if t:
                img.paste(t, (int(tx * 256 - cx0 / f), int(ty * 256 - cy0 / f)))
                got += 1
    img = Image.blend(img, Image.new("RGB", img.size, (0, 0, 0)), 0.45)
    sx = (cx1 - cx0) / (mx1 - mx0) / f                    # output px per map inch
    sy = (cy1 - cy0) / (my1 - my0) / f
    r = max(2, CELL / 0.0254 * sx * 0.75)
    top = max((v for k in kinds for v in heat.get(k, {}).values()), default=1)
    totals = {}
    for k in kinds:
        cells = heat.get(k, {})
        totals[k] = sum(cells.values())
        if not cells:
            continue
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        dr = ImageDraw.Draw(layer)
        for key, m in cells.items():
            gx, gz = map(int, key.split(","))
            ix = ((gx + 0.5) * CELL / 0.0254 - mx0) * sx
            iy = (my1 - (gz + 0.5) * CELL / 0.0254) * sy
            a = int(90 + 165 * math.log1p(m) / math.log1p(top))
            dr.ellipse((ix - r, iy - r, ix + r, iy + r), fill=COLORS[k] + (a,))
        glow = layer.filter(ImageFilter.GaussianBlur(r * 1.5))
        img.paste(glow, (0, 0), glow)
        img.paste(layer, (0, 0), layer)
    dr = ImageDraw.Draw(img)
    fs = max(16, w // 70)
    font, big = ImageFont.load_default(size=fs), ImageFont.load_default(size=int(fs * 1.4))
    y = 14
    dr.text((16, y), name, fill=(255, 255, 255), font=big, stroke_width=2, stroke_fill=(0, 0, 0))
    y += int(fs * 1.4) + 8
    for k in kinds:
        if totals.get(k):
            dr.rectangle((16, y + fs * 0.2, 16 + fs * 0.7, y + fs * 0.9), fill=COLORS[k])
            dr.text((16 + fs, y), f"{k}  {fmt(totals[k])}", fill=(240, 240, 240), font=font,
                    stroke_width=2, stroke_fill=(0, 0, 0))
            y += fs + 6
    os.makedirs(PICS, exist_ok=True)
    out = os.path.join(PICS, "heat-" + "".join(ch if ch.isalnum() else "-" for ch in name).strip("-").lower() + ".png")
    img.save(out)
    return out, got


def cmd_heatmap(st, args):
    heat = Collector.load_heat()
    if not heat:
        print("No heat data yet, play a bit with the daemon running.")
        return
    kinds = list(COLORS)
    if "--kind" in args:
        i = args.index("--kind")
        kinds = [k for k in args[i + 1].split(",") if k in COLORS]
        del args[i:i + 2]
    opn = "--open" in args
    args = [a for a in args if a != "--open"]
    names = st.get("map_names", {})
    size = {m: sum(sum(c.values()) for c in kk.values()) for m, kk in heat.items()}
    if args and args[0] == "all":
        pick = sorted(size, key=size.get, reverse=True)
    elif args:
        q = " ".join(args).lower()
        pick = [m for m in heat if m == q or q in names.get(m, "").lower()]
    else:
        try:
            live = json.load(open(LIVE))
        except (OSError, ValueError):
            live = {}
        cur = str(live.get("map_id", "")) if live.get("playing") else ""
        pick = [cur] if cur in heat else [max(size, key=size.get)]
    if not pick:
        print("No heat data for that map. Maps with data:")
        for m in sorted(size, key=size.get, reverse=True):
            print(f"  {names.get(m) or m:<40} {fmt(size[m]):>10}")
        return
    outs = []
    for m in pick:
        name = names.get(m) or f"map {m}"
        try:
            out, got = render_heat(m, heat[m], kinds, name)
        except Exception as e:
            print(f"{name}: failed ({type(e).__name__}: {e})")
            continue
        outs.append(out)
        print(f"{name:<40} {out}" + ("" if got else "   (no map tiles, offline?)"))
    if opn and outs:
        import subprocess
        subprocess.Popen(["gwenview", outs[0]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- in-game helpers

def cmd_probe(st, args):
    """live view of what the detection sees, for tuning [detect]"""
    load_detect()
    link, win = Link(), collections.deque()
    water = load_water()
    h = DETECT["half_window"]
    print("y = height, h/v = horizontal/vertical speed over 2 s, sd = how even the sinking is. Ctrl+C ends.")
    try:
        while True:
            s = link.read()
            t = time.monotonic()
            if s is None:
                print("\r\033[Knot in a map", end="", flush=True)
                win.clear()
                time.sleep(1)
                continue
            if win and win[-1][1]["map_id"] != s["map_id"]:
                win.clear()
            win.append((t, s))
            while t - win[0][0] > 2 * h:
                win.popleft()
            mid = min(range(len(win)), key=lambda i: abs(win[i][0] - (t - h)))
            state = classify(list(win), mid, water)
            vs = [(b[1]["pos"][1] - a[1]["pos"][1]) / (b[0] - a[0]) for a, b in zip(win, list(win)[1:])]
            hs = [math.hypot(b[1]["pos"][0] - a[1]["pos"][0], b[1]["pos"][2] - a[1]["pos"][2]) / (b[0] - a[0])
                  for a, b in zip(win, list(win)[1:])]
            mz = sum(vs) / len(vs) if vs else 0
            sd = math.sqrt(sum((v - mz) ** 2 for v in vs) / len(vs)) if vs else 0
            lvl = surface(water, s["map_id"], s["pos"][0], s["pos"][2])
            print(f"\r\033[K{state:<13} y {s['pos'][1]:7.1f}  surface {'-' if lvl is None else f'{lvl:.1f}'}"
                  f"  h {sum(hs) / len(hs) if hs else 0:5.1f}  v {mz:+5.1f}  sd {sd:4.2f}", end="", flush=True)
            time.sleep(RATE)
    except KeyboardInterrupt:
        print()


def cmd_water(st, args):
    """water here [radius m] | water none | water reset | water list"""
    water = load_water()
    sub = args[0] if args else "list"
    if sub == "list":
        names = st.get("map_names", {})
        if not water:
            print("Only the default sea level is used. In game: stand with your feet at the waterline of a lake "
                  "and run `awty water here 300`.")
        for m, spots in water.items():
            print(f"{names.get(m) or 'map ' + m}: " + ("no sea" if spots == "none" else
                  ", ".join(f"surface {y:.1f} within {r:.0f} m" for _, _, y, r in spots)))
        return
    s = Link().read()
    if s is None:
        print("GW2 needs to run with a character in a map.")
        return
    m = str(s["map_id"])
    if sub == "here":
        r = float(args[1]) if len(args) > 1 else 300.0
        spots = water.get(m)
        spots = [] if spots in (None, "none") else spots
        spots.append([round(s["pos"][0], 1), round(s["pos"][2], 1), round(s["pos"][1], 2), r])
        water[m] = spots
        print(f"water surface {s['pos'][1]:.1f} within {r:.0f} m saved for this map")
    elif sub == "none":
        water[m] = "none"
        print("this map has no sea now, only spots added with `water here` count")
    elif sub == "reset":
        water.pop(m, None)
        print("this map uses the default sea level again")
    else:
        print(cmd_water.__doc__)
        return
    os.makedirs(os.path.dirname(WATER), exist_ok=True)
    json.dump(water, open(WATER, "w"), indent=1)


# ---------------------------------------------------------------- waypoints

WP_RADIUS = 20.0                   # metres; you land this close to the waypoint
INCH = 0.0254


def map_info(mid):
    return cached_json(f"{CACHE}/maps/{mid}.json", f"maps/{mid}")


def map_waypoints(mid):
    info = map_info(mid)
    url = (f"continents/{info['continent_id']}/floors/{info.get('default_floor', 1)}/regions/"
           f"{info['region_id']}/maps/{mid}")
    d = cached_json(f"{CACHE}/poi/{mid}.json", url)
    return [(p.get("name", "?"), p["coord"]) for p in d.get("points_of_interest", {}).values()
            if p.get("type") == "waypoint"]


def to_continent(info, x, z):
    (mx0, my0), (mx1, my1) = info["map_rect"]
    (cx0, cy0), (cx1, cy1) = info["continent_rect"]
    return (cx0 + (x / INCH - mx0) / (mx1 - mx0) * (cx1 - cx0),
            cy0 + (my1 - z / INCH) / (my1 - my0) * (cy1 - cy0))


def wp_cost(level, inches):
    """copper, the community fit from the GW2 wiki: C1 * (0.78 + max(0, 0.0003/24 * (d - 14400))) + C2"""
    level = level or 80
    c1 = 0.5823 * level + 3.4177
    c2 = max(0.0, 2 * level - 60)
    return round(c1 * (0.78 + max(0.0, 0.0003 / 24 * (inches - 14400))) + c2)


def coins(c):
    g, s_, cu = c // 10000, c // 100 % 100, c % 100
    return (f"{g}g " if g else "") + (f"{s_}s " if g or s_ else "") + f"{cu}c"


HOMES = {"1596"}                    # home instances; more in config.toml [travel] homes = [ids]
EDGE = 80.0                         # metres from a map's edge = walked through the border


def homes():
    h = set(HOMES)
    try:
        h |= {str(m) for m in tomllib.load(open(CONFIGS[0], "rb")).get("travel", {}).get("homes", [])}
    except (OSError, ValueError):
        pass
    return h


def edge_dist(info, x, z):
    """metres from the nearest edge of the map's rectangle"""
    (mx0, my0), (mx1, my1) = info["map_rect"]
    xi, zi = x / INCH, z / INCH
    return min(xi - mx0, mx1 - xi, zi - my0, my1 - zi) * INCH


def classify_jump(j, home):
    """{kind, dest, map, metres, inches, free} for one logged jump"""
    fm, tm = str(j["from"][0]), str(j["to"][0])
    fi, ti = map_info(fm), map_info(tm)
    tc = to_continent(ti, j["to"][1], j["to"][3])
    per_unit = (ti["map_rect"][1][0] - ti["map_rect"][0][0]) / (ti["continent_rect"][1][0] - ti["continent_rect"][0][0])
    same_cont = fi["continent_id"] == ti["continent_id"]
    inches = math.dist(to_continent(fi, j["from"][1], j["from"][3]), tc) * per_unit if same_cont else None
    near = None
    if ti.get("type") != "Instance":
        try:
            near = min(((math.dist(tc, c) * per_unit * INCH, n) for n, c in map_waypoints(tm)), default=None)
        except Exception:
            near = None
    out = {"map": ti.get("name", ""), "inches": round(inches) if inches is not None else None,
           "metres": round(inches * INCH, 1) if inches is not None else None, "free": False, "dest": ti.get("name", "")}
    if fm == tm and j["gap"] < 1.0 and math.dist(j["from"][1:], j["to"][1:]) < 45:
        out["kind"] = "skill teleport"                       # blink, portal, shadowstep: no loading screen
        out["dest"] = "same map"
    elif tm in home and fm != tm:
        out["kind"] = "home instance"
    elif fm in home and fm != tm:
        out["kind"] = "back from home"
    elif near and near[0] <= WP_RADIUS:
        out["kind"], out["dest"] = "waypoint", near[1]
        out["free"] = ti["continent_id"] == 2 or ti.get("type") in (
            "Pvp", "GvG", "BlueHome", "RedHome", "GreenHome", "Center", "EdgeOfTheMists")
    elif fm != tm and ((inches is not None and inches * INCH < 150) or (
            edge_dist(fi, j["from"][1], j["from"][3]) < EDGE and edge_dist(ti, j["to"][1], j["to"][3]) < EDGE)):
        out["kind"] = "map portal"
        out["dest"] = f"{fi.get('name', fm)} → {ti.get('name', tm)}"
    elif ti.get("type") == "Instance" and fm != tm:
        out["kind"] = "instance"                              # story, guild hall, fractal, raid...
    elif fm != tm:
        out["kind"] = "pass, portal or tome"                  # Lily of the Elon, Mistlock, portal scrolls...
    else:
        out["kind"] = "other teleport"                        # respawn away from waypoints, checkpoints
        out["dest"] = "same map"
    return out


def resolve_jumps(st, kinds=None):
    """all logged jumps with their kind, cost and distance (cached per jump)"""
    cache_p = f"{CACHE}/jumps2.json"
    try:
        cache = json.load(open(cache_p))
    except (OSError, ValueError):
        cache = {}
    home, out, dirty = homes(), [], False
    for j in st.get("jumps", []):
        key = f"{j['when']}|{j['char']}|{j['to']}"
        if key not in cache:
            try:
                cache[key] = classify_jump(j, home)
                dirty = True
            except Exception:
                continue                    # offline: try again next time
        r = cache[key]
        lvl = st.get("api", {}).get(j["char"], {}).get("level")
        cost = wp_cost(lvl, r["inches"]) if r["kind"] == "waypoint" and not r["free"] and r["inches"] is not None else 0
        out.append(dict(r, when=j["when"], char=j["char"], cost=cost, gap=j["gap"]))
    if dirty:
        os.makedirs(CACHE, exist_ok=True)
        json.dump(cache, open(cache_p, "w"))
    return [x for x in out if kinds is None or x["kind"] in kinds]


def cmd_waypoints(st, args):
    wps = resolve_jumps(st, {"waypoint"})
    if not wps:
        print("No waypoint use recorded yet.")
        return
    walked = sum(total(c) for c in st["chars"].values())
    tele = sum(w["metres"] or 0 for w in wps)
    cost = sum(w["cost"] for w in wps)
    td = [w for w in wps if w["when"][:10] == today()]
    print(f"Waypoints used     {len(wps)}   (today {len(td)})")
    print(f"Teleported         {fmt(tele)}   average {fmt(tele / len(wps))} per jump")
    print(f"Loading            {sum(w['gap'] for w in wps) / len(wps):.1f} s average, {hours(sum(w['gap'] for w in wps))} in total")
    print(f"Cost (estimated)   {coins(cost)}   average {coins(cost // len(wps))}   today {coins(sum(w['cost'] for w in td))}")
    if walked:
        print(f"Walked vs ported   {fmt(walked)} on your own feet, mounts and wings vs {fmt(tele)} by waypoint "
              f"({100 * tele / (walked + tele):.0f}% teleported)")
    print("\nFavourite waypoints")
    for (n, m), k in collections.Counter((w["dest"], w["map"]) for w in wps).most_common(8):
        print(f"  {k:>4}×  {n}  ({m})")
    far = max(wps, key=lambda w: w["metres"] or 0)
    print(f"\nLongest jump  {fmt(far['metres'] or 0)} to {far['dest']} ({far['map']}), {coins(far['cost'])}")
    print("\nBy character")
    for ch, k in collections.Counter(w["char"] for w in wps).most_common():
        mine = [w for w in wps if w["char"] == ch]
        print(f"  {ch:<22} {k:>4}×  {fmt(sum(w['metres'] or 0 for w in mine)):>9}  {coins(sum(w['cost'] for w in mine))}")
    print("\nCosts use the wiki's level × distance fit, without guild or other discounts, so expect a few copper off.")


def cmd_falls(st, args):
    falls = st.get("falls", [])
    if not falls:
        print("No falls recorded yet (drops of 3 m or more on foot).")
        return
    names = st.get("map_names", {})
    ground = [f for f in falls if f["end"] == "ground"]
    hurt = [f for f in ground if not f["no_damage"]]
    deaths = [f for f in falls if f.get("died")]
    print(f"Falls              {len(falls)}   total {fmt(sum(f['m'] for f in falls))}")
    print(f"  landed on ground {len(ground)}   in water {sum(f['end'] == 'water' for f in falls)}"
          f"   caught by glider or mount {sum(f['end'] == 'caught' for f in falls)}")
    print(f"  maps with fall damage {len(hurt)},  without (home instance etc.) {len(ground) - len(hurt)}")
    print(f"Deaths after a fall {len(deaths)}")
    big = max(falls, key=lambda f: f["m"])
    print(f"Biggest fall       {fmt(big['m'])}  {big['char']}, {names.get(big['map']) or 'map ' + big['map']}, "
          f"{big['end']}{', died' if big.get('died') else ''}")
    print("\nHeight of ground landings on maps with fall damage")
    bands = [(5, "3-5 m"), (10, "5-10 m"), (20, "10-20 m"), (40, "20-40 m"), (80, "40-80 m"), (9e9, "80 m +")]
    cnt = collections.Counter(next(n for lim, n in bands if f["m"] < lim) for f in hurt)
    dead = collections.Counter(next(n for lim, n in bands if f["m"] < lim) for f in hurt if f.get("died"))
    for _, n in bands:
        if cnt[n]:
            print(f"  {n:<8} {cnt[n]:>4}" + (f"   {dead[n]} died" if dead[n] else ""))
    for ch, k in collections.Counter(f["char"] for f in deaths).most_common():
        print(f"  {ch} died from falls {k}×")
    print("\nGW2 shares no health data, so damage itself isn't known. A death counts when you land, never move "
          "again and respawn somewhere else.")


def cmd_travel(st, args):
    js = resolve_jumps(st)
    if not js:
        print("No travel recorded yet.")
        return
    kinds = collections.defaultdict(list)
    for j in js:
        kinds[j["kind"]].append(j)
    print(f"{'how':<22} {'times':>6} {'distance':>10} {'average':>9} {'loading avg':>12} {'total':>8}")
    for k, lst in sorted(kinds.items(), key=lambda kv: -len(kv[1])):
        dist = [j["metres"] for j in lst if j["metres"] is not None]
        loads = [j["gap"] for j in lst if k != "skill teleport"]
        print(f"{k:<22} {len(lst):>6} {fmt(sum(dist)):>10} {fmt(sum(dist) / len(dist)) if dist else '-':>9} "
              f"{f'{sum(loads) / len(loads):.1f} s' if loads else '-':>12} {hours(sum(loads)) if loads else '-':>8}")
    loads = [j for j in js if j["kind"] != "skill teleport"]
    if loads:
        slow = max(loads, key=lambda j: j["gap"])
        print(f"\nLoading screens {len(loads)}, {hours(sum(j['gap'] for j in loads))} in total, "
              f"slowest {slow['gap']:.0f} s ({slow['kind']} to {slow['dest']})")
    for k in ("pass, portal or tome", "home instance", "instance", "map portal"):
        if kinds.get(k):
            print(f"\n{k}")
            for d, n in collections.Counter(j["dest"] for j in kinds[k]).most_common(8):
                print(f"  {n:>4}×  {d}")
    tot = sum(j["metres"] or 0 for j in js)
    walked = sum(total(c) for c in st["chars"].values())
    print(f"\nAll travel {fmt(walked + tot)}: {fmt(walked)} under your own power, {fmt(tot)} teleported.")
    print("Kinds are guessed from where you land: next to a waypoint, in your home instance, near a map edge, "
          "in an instance. Passes, portal scrolls and tomes all land in 'pass, portal or tome' with their destination.")


def cmd_mounts(st, args):
    ups, rides, dist = collections.Counter(), {}, collections.Counter()
    swaps = air = 0
    present = collections.Counter()
    for c in st["chars"].values():
        ups.update(c.get("ups", {}))
        swaps += c.get("swaps", 0)
        air += c.get("air_dismounts", 0)
        for m, r in c.get("rides", {}).items():
            x = rides.setdefault(m, {"n": 0, "s": 0.0, "max": 0.0})
            x["n"] += r["n"]
            x["s"] += r["s"]
            x["max"] = max(x["max"], r["max"])
        dist.update(per_mount(c))
        for k, b in c["buckets"].items():
            present[k.split("|")[0]] += b[2]
    if not present:
        print("Nothing tracked yet.")
        return
    allt = sum(present.values())
    print(f"{'':<14} {'mount-ups':>9} {'time':>8} {'share':>6} {'avg ride':>9} {'longest':>8} {'distance':>10}")
    for m in sorted(present, key=lambda k: -present[k]):
        r = rides.get(m)
        print(f"{m:<14} {ups.get(m, '') if m in ups else '':>9} {hours(present[m]):>8} "
              f"{100 * present[m] / allt:>5.0f}% {hours(r['s'] / r['n']) if r and r['n'] else '':>9} "
              f"{hours(r['max']) if r else '':>8} {fmt(dist[m]):>10}")
    n = sum(ups.values())
    hops = collections.Counter()
    for c in st["chars"].values():
        hops.update(c.get("hops", {}))
    if hops:
        print("\nJumps  " + ",  ".join(f"{k} {v}" for k, v in hops.most_common()))
    print(f"\nMounted up {n}× in total, swapped mount in the saddle {swaps}×, jumped off in mid-air {air}×")
    if ups:
        fav = ups.most_common(1)[0]
        print(f"Favourite ride {fav[0]} ({fav[1]}×)")
    days = [d for d in st.get("daily", {}).values() if d["s"] > 60]
    if days and n:
        print(f"Average {n / len(days):.1f} mount-ups per day played")


def streaks(dates):
    ds = sorted(dt.date.fromisoformat(d) for d in dates)
    best = cur = 1 if ds else 0
    for a, b in zip(ds, ds[1:]):
        cur = cur + 1 if (b - a).days == 1 else 1
        best = max(best, cur)
    now = 0
    d = dt.date.today()
    s_ = set(ds)
    while d in s_ or (now == 0 and d == dt.date.today()):
        if d in s_:
            now += 1
        d -= dt.timedelta(days=1)
        if d not in s_:
            break
    return best, now


def cmd_days(st, args):
    daily = {d: v for d, v in st.get("daily", {}).items() if v["s"] > 60}
    if not daily:
        print("No full day tracked yet.")
        return
    dist = st.get("days", {})
    wp_by_day = collections.Counter(j["when"][:10] for j in resolve_jumps(st, {"waypoint"}))
    n = len(daily)
    play = sum(v["s"] for v in daily.values())
    m = sum(dist.get(d, 0) for d in daily)
    print(f"Days played {n}   average per day: {hours(play / n)} played, {fmt(m / n)} moved, "
          f"{sum(v['ups'] for v in daily.values()) / n:.0f} mount-ups, {sum(wp_by_day.values()) / n:.1f} waypoints")
    best, now = streaks(daily)
    print(f"Longest streak {best} days in a row, current {now}")
    print("\nTop days by distance")
    for d in sorted(daily, key=lambda d: -dist.get(d, 0))[:5]:
        v = daily[d]
        print(f"  {d} {dt.date.fromisoformat(d).strftime('%a')}  {fmt(dist.get(d, 0)):>9}  {hours(v['s']):>7}  "
              f"{v['ups']:>3} mount-ups  {wp_by_day.get(d, 0):>3} waypoints  {', '.join(v['chars'][:3])}")
    print("\nWeekdays (time played)")
    wd = collections.Counter()
    for d, v in daily.items():
        wd[dt.date.fromisoformat(d).weekday()] += v["s"]
    top = max(wd.values())
    for i, name in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]):
        print(f"  {name}  {bar(wd[i], top)}  {hours(wd[i])}")
    hrs = {int(k): v for k, v in st.get("hours", {}).items()}
    if hrs:
        print("\nTime of day")
        top = max(hrs.values())
        blocks = " ▁▂▃▄▅▆▇█"
        print("  " + "".join(blocks[round(8 * hrs.get(h, 0) / top)] for h in range(24)))
        print("  0     6     12    18   23")
        peak = max(hrs, key=hrs.get)
        print(f"  you play most around {peak}:00")
    ss = [x for x in st.get("sessions", []) if x["s"] > 60]
    if ss:
        longest = max(ss, key=lambda x: x["s"])
        print(f"\nSessions {len(ss)}, average {hours(sum(x['s'] for x in ss) / len(ss))}, longest {hours(longest['s'])} "
              f"({longest['char']}, {longest['start'][:10]}, {fmt(longest['m'])}, {len(longest['maps'])} maps)")


def cmd_skills(st, args):
    kinds = ("blink", "dodge-sized", "leap or dash")
    tot = {k: {"n": 0, "m": 0.0, "combat": 0} for k in kinds}
    by_char = collections.Counter()
    combat_s = 0.0
    for name, c in st["chars"].items():
        combat_s += c.get("combat_s", 0.0)
        for k, v in c.get("moves", {}).items():
            for f in ("n", "m", "combat"):
                tot[k][f] += v[f]
            by_char[name] += v["n"]
    n = sum(v["n"] for v in tot.values())
    if not n:
        print("No movement skills seen yet.")
        return
    print(f"{'':<14} {'uses':>6} {'distance':>10} {'average':>9} {'in combat':>10}")
    for k in kinds:
        v = tot[k]
        if v["n"]:
            print(f"{k:<14} {v['n']:>6} {fmt(v['m']):>10} {fmt(v['m'] / v['n']):>9} {100 * v['combat'] / v['n']:>9.0f}%")
    moved = sum(v["m"] for v in tot.values())
    foot = sum(per_mount(c).get("foot", 0) for c in st["chars"].values())
    print(f"\nMovement skills carried you {fmt(moved)}"
          + (f", {100 * moved / (foot + tot['blink']['m']):.0f}% of your distance on foot" if foot else ""))
    fights = sum(v["combat"] for v in tot.values())
    if combat_s > 60:
        print(f"In combat: {fights / (combat_s / 60):.1f} movement skills per minute of fighting")
    rec = st.get("records", {}).get("moves", {})
    for k in kinds:
        if k in rec:
            r = rec[k]
            print(f"Longest {k:<13} {fmt(r['m']):>8}  {r['char']}, {r['when'][:10]}")
    if len(by_char) > 1:
        print("\nBy character")
        for ch, k in by_char.most_common():
            prof = st["chars"][ch].get("prof") or st.get("api", {}).get(ch, {}).get("prof", "")
            print(f"  {ch:<22} {k:>5}  {prof if isinstance(prof, str) else ''}")
    print("\nRead from movement, GW2 doesn't say which skill you used. Blinks = instant jumps of 4-45 m, "
          "bursts = short spurts well above your current speed (dodge-sized < 9.5 m).")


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
          "records": cmd_records, "estimate": cmd_estimate, "live": cmd_live,
          "heatmap": cmd_heatmap, "waypoints": cmd_waypoints, "falls": cmd_falls,
          "travel": cmd_travel, "skills": cmd_skills, "mounts": cmd_mounts, "days": cmd_days, "probe": cmd_probe, "water": cmd_water}.get(cmd)
    if not fn:
        print(open(__file__).read().split("\nimport")[0].replace("# ", "").replace("#", ""))
        sys.exit(1)
    fn(load(), args)


if __name__ == "__main__":
    main()
