// tracker.inc: the tracker inside the addon, for everyone without the Linux tracker (Windows above all).
// Same rules and the same stats format as awty.py: position from MumbleLink ten times a second, gliding,
// swimming, downs and deaths from RTAPI when it is loaded. Included by awty.cpp.
namespace trk {

using json = nlohmann::json;

const double TELEPORT = 130.0, MOVING = 0.3, FALL_START = 6.0, FALL_MIN = 3.0, WP_RADIUS = 20.0, INCH = 0.0254;
const char* MOUNTS[] = {"foot", "jackal", "griffon", "springer", "skimmer", "raptor", "roller beetle", "warclaw",
                        "skyscale", "skiff", "siege turtle"};
const std::set<std::string> AIRBORNE = {"glide", "swim", "griffon", "skyscale", "skimmer", "skiff"};
const std::set<std::string> HOMES = {"1596"};

std::string mode(uint32_t t) {
    switch (t) {
    case 2: case 6: case 8: return "pvp";
    case 4: case 16: return "instance";
    case 5: case 7: return "open world";
    case 9: case 10: case 11: case 12: case 13: case 14: case 15: case 18: return "wvw";
    default: return "other";
    }
}

double now() {
    static LARGE_INTEGER f{};
    if (!f.QuadPart) QueryPerformanceFrequency(&f);
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
}

std::string stamp(bool dateOnly = false) {
    SYSTEMTIME s;
    GetLocalTime(&s);
    char b[32];
    if (dateOnly) snprintf(b, sizeof b, "%04d-%02d-%02d", s.wYear, s.wMonth, s.wDay);
    else snprintf(b, sizeof b, "%04d-%02d-%02dT%02d:%02d:%02d", s.wYear, s.wMonth, s.wDay, s.wHour, s.wMinute, s.wSecond);
    return b;
}
int hourNow() { SYSTEMTIME s; GetLocalTime(&s); return s.wHour; }

std::string utf8(const wchar_t* w, int n) {
    int len = 0;
    while (len < n && w[len]) ++len;
    int need = WideCharToMultiByte(CP_UTF8, 0, w, len, nullptr, 0, nullptr, nullptr);
    std::string o(need, '\0');
    WideCharToMultiByte(CP_UTF8, 0, w, len, o.data(), need, nullptr, nullptr);
    return o;
}

struct S {                                    // one sample
    double t = 0;
    float p[3] = {0, 0, 0};
    uint32_t map = 0, mapType = 0;
    bool combat = false;
    std::string mount = "foot", ch;
    int prof = 0, rt = -1;                    // rt: RTAPI CharacterState, -1 without RTAPI
};

double dist3(const float* a, const float* b) {
    double dx = a[0] - b[0], dy = a[1] - b[1], dz = a[2] - b[2];
    return std::sqrt(dx * dx + dy * dy + dz * dz);
}
double distH(const float* a, const float* b) { return std::hypot(a[0] - b[0], a[2] - b[2]); }

// ---------------------------------------------------------------- GW2 API (background, cached)

std::string httpGet(const std::wstring& path) {
    std::string out;
    HINTERNET s = WinHttpOpen(L"are-we-there-yet", WINHTTP_ACCESS_TYPE_DEFAULT_PROXY, nullptr, nullptr, 0);
    if (!s) return out;
    WinHttpSetTimeouts(s, 3000, 3000, 3000, 3000);     // unload waits for this thread
    HINTERNET c = WinHttpConnect(s, L"api.guildwars2.com", INTERNET_DEFAULT_HTTPS_PORT, 0);
    HINTERNET r = c ? WinHttpOpenRequest(c, L"GET", path.c_str(), nullptr, nullptr, nullptr, WINHTTP_FLAG_SECURE) : nullptr;
    if (r && WinHttpSendRequest(r, nullptr, 0, nullptr, 0, 0, 0) && WinHttpReceiveResponse(r, nullptr)) {
        DWORD code = 0, sz = sizeof code;
        WinHttpQueryHeaders(r, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, nullptr, &code, &sz, nullptr);
        DWORD avail = 0;
        while (code == 200 && WinHttpQueryDataAvailable(r, &avail) && avail) {
            std::string buf(avail, '\0');
            DWORD got = 0;
            if (!WinHttpReadData(r, buf.data(), avail, &got)) break;
            out.append(buf.data(), got);
        }
        if (code != 200) out.clear();
    }
    if (r) WinHttpCloseHandle(r);
    if (c) WinHttpCloseHandle(c);
    WinHttpCloseHandle(s);
    return out;
}

std::string cacheDir;
json cached(const std::string& file, const std::wstring& path) {
    std::string p = cacheDir + "\\" + file;
    if (FILE* f = fopen(p.c_str(), "rb")) {
        std::string s;
        char b[4096];
        size_t n;
        while ((n = fread(b, 1, sizeof b, f)) > 0) s.append(b, n);
        fclose(f);
        try { return json::parse(s); } catch (...) {}
    }
    std::string s = httpGet(path);
    if (s.empty()) return json();
    json j;
    try { j = json::parse(s); } catch (...) { return json(); }
    if (FILE* f = fopen(p.c_str(), "wb")) { fwrite(s.data(), 1, s.size(), f); fclose(f); }
    return j;
}
json mapInfo(const std::string& id) {
    return cached("map_" + id + ".json", L"/v2/maps/" + std::wstring(id.begin(), id.end()));
}
json mapPois(const std::string& id, const json& info) {
    char b[160];
    snprintf(b, sizeof b, "/v2/continents/%d/floors/%d/regions/%d/maps/%s", info.value("continent_id", 1),
             info.value("default_floor", 1), info.value("region_id", 0), id.c_str());
    std::string s(b);
    return cached("poi_" + id + ".json", std::wstring(s.begin(), s.end()));
}

bool toCont(const json& info, double x, double z, double& cx, double& cy) {
    if (!info.contains("map_rect") || !info.contains("continent_rect")) return false;
    double mx0 = info["map_rect"][0][0], my0 = info["map_rect"][0][1], mx1 = info["map_rect"][1][0], my1 = info["map_rect"][1][1];
    double cx0 = info["continent_rect"][0][0], cy0 = info["continent_rect"][0][1];
    double cx1 = info["continent_rect"][1][0], cy1 = info["continent_rect"][1][1];
    cx = cx0 + (x / INCH - mx0) / (mx1 - mx0) * (cx1 - cx0);
    cy = cy0 + (my1 - z / INCH) / (my1 - my0) * (cy1 - cy0);
    return true;
}
double perUnit(const json& info) {               // inches per continent unit
    double mw = (double)info["map_rect"][1][0] - (double)info["map_rect"][0][0];
    double cw = (double)info["continent_rect"][1][0] - (double)info["continent_rect"][0][0];
    return mw / cw;
}
double edgeDist(const json& info, double x, double z) {
    double xi = x / INCH, zi = z / INCH;
    double mx0 = info["map_rect"][0][0], my0 = info["map_rect"][0][1], mx1 = info["map_rect"][1][0], my1 = info["map_rect"][1][1];
    return std::min(std::min(xi - mx0, mx1 - xi), std::min(zi - my0, my1 - zi)) * INCH;
}
int wpCost(int level, double inches) {
    if (level <= 0) level = 80;
    double c1 = 0.5823 * level + 3.4177, c2 = std::max(0.0, 2.0 * level - 60);
    return (int)std::lround(c1 * (0.78 + std::max(0.0, 0.0003 / 24 * (inches - 14400))) + c2);
}

// fills kind, dest, map, metres, cost of a logged jump; false while the API can't be reached
bool classifyJump(json& j) {
    std::string fm = std::to_string((int)j["from"][0]), tm = std::to_string((int)j["to"][0]);
    json fi = mapInfo(fm), ti = mapInfo(tm);
    if (fi.is_null() || ti.is_null() || !ti.contains("map_rect")) return false;
    double tx, ty, fx, fy;
    toCont(ti, j["to"][1], j["to"][3], tx, ty);
    toCont(fi, j["from"][1], j["from"][3], fx, fy);
    double pu = perUnit(ti);
    bool same = fi.value("continent_id", 0) == ti.value("continent_id", -1);
    double inches = same ? std::hypot(tx - fx, ty - fy) * pu : -1;
    std::string type = ti.value("type", ""), name = ti.value("name", "");
    j["map"] = name;
    j["dest"] = name;
    j["metres"] = inches >= 0 ? json(std::round(inches * INCH * 10) / 10) : json();
    j["cost"] = 0;
    double hop = std::hypot((double)j["to"][1] - (double)j["from"][1], (double)j["to"][3] - (double)j["from"][3]);
    if (fm == tm && (double)j["gap"] < 1.0 && hop < 45) { j["kind"] = "skill teleport"; j["dest"] = "same map"; return true; }
    if (HOMES.count(tm) && fm != tm) { j["kind"] = "home instance"; return true; }
    if (HOMES.count(fm) && fm != tm) { j["kind"] = "back from home"; return true; }
    if (type != "Instance") {
        json pois = mapPois(tm, ti);
        if (pois.is_null()) return false;
        double best = 1e18;
        std::string wp;
        if (pois.contains("points_of_interest"))
            for (auto& [k, poi] : pois["points_of_interest"].items())
                if (poi.value("type", "") == "waypoint" && poi.contains("coord")) {
                    double d = std::hypot((double)poi["coord"][0] - tx, (double)poi["coord"][1] - ty) * pu * INCH;
                    if (d < best) { best = d; wp = poi.value("name", "?"); }
                }
        if (best <= WP_RADIUS) {
            bool free = ti.value("continent_id", 1) == 2 || type == "Pvp" || type == "GvG" || type == "BlueHome" ||
                        type == "RedHome" || type == "GreenHome" || type == "Center" || type == "EdgeOfTheMists";
            j["kind"] = "waypoint";
            j["dest"] = wp;
            j["cost"] = free || inches < 0 ? 0 : wpCost(j.value("level", 80), inches);
            return true;
        }
    }
    if (fm != tm && ((inches >= 0 && inches * INCH < 150) ||
                     (edgeDist(fi, j["from"][1], j["from"][3]) < 80 && edgeDist(ti, j["to"][1], j["to"][3]) < 80))) {
        j["kind"] = "map portal";
        j["dest"] = fi.value("name", fm) + " -> " + name;
    } else if (type == "Instance" && fm != tm) j["kind"] = "instance";
    else if (fm != tm) j["kind"] = "pass, portal or tome";
    else { j["kind"] = "other teleport"; j["dest"] = "same map"; }
    return true;
}

// ---------------------------------------------------------------- the tracker

struct Tracker {
    CRITICAL_SECTION lock;
    json st;
    std::string path;
    double savedAt = 0, apiAt = -999;

    // running state, all in sample time
    bool have = false;
    S prev;                                   // last sample
    std::deque<S> win;                        // last 2 s: glide check, steady speed, top speed
    std::deque<std::pair<double, double>> topwin;   // (t, metres) of the last second
    std::deque<std::pair<double, double>> skills;   // (from, to) of movement skills
    json* sess = nullptr;
    std::string rideMount = "foot";
    double rideSince = 0, dismountAt = -99, lastDismount = -99;
    // jumps
    bool hop = false, hopCounted = false;
    double hopT = 0, hopY0 = 0, hopApex = 0, hopLast = 0;
    std::string hopMount;
    // falls
    bool fall = false;
    double fallTop = 0, fallLow = 0, fallT = 0;
    json* fallWatch = nullptr;
    double fallWatchT = 0;
    // bursts
    bool burst = false;
    double burstT = 0, burstLimit = 0, burstPath = 0;
    bool burstCombat = false;
    int rtPrev = -1;
    double stretch = 0, stillSince = -1, sessM = 0;
    std::string state = "foot";
    double liveSpeed = 0;
    std::deque<std::pair<double, std::array<float, 3>>> speedwin;

    void init(const std::string& file) {
        InitializeCriticalSection(&lock);
        path = file;
        if (FILE* f = fopen(path.c_str(), "rb")) {
            std::string s;
            char b[8192];
            size_t n;
            while ((n = fread(b, 1, sizeof b, f)) > 0) s.append(b, n);
            fclose(f);
            try { st = json::parse(s); } catch (...) {}
        }
        if (!st.is_object()) st = json::object();
        for (const char* k : {"chars", "days", "daily", "hours", "records", "map_names"})
            if (!st.contains(k)) st[k] = json::object();
        for (const char* k : {"sessions", "falls", "jumps"})
            if (!st.contains(k)) st[k] = json::array();
        if (!st.contains("since")) st["since"] = stamp();
    }

    void save() {
        std::string tmp = path + ".tmp", s = st.dump();
        if (FILE* f = fopen(tmp.c_str(), "wb")) {
            fwrite(s.data(), 1, s.size(), f);
            fclose(f);
            MoveFileExA(tmp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING);
        }
    }

    json& ch(const S& s) {
        json& c = st["chars"][s.ch];
        if (!c.contains("buckets")) {
            c = {{"first", stamp()}, {"prof", s.prof}, {"buckets", json::object()}, {"maps", json::object()},
                 {"modes", json::object()}, {"top", json::object()}, {"top_at", json::object()}, {"climb", 0.0},
                 {"descent", 0.0}, {"commander", 0.0}, {"days", json::object()}};
        }
        return c;
    }
    static json& obj(json& o) { if (!o.is_object()) o = json::object(); return o; }
    static double getd(const json& o, const char* k) {
        return o.is_object() && o.contains(k) && o[k].is_number() ? o[k].get<double>() : 0.0;
    }
    static void add(json& o, const std::string& k, double v) { obj(o); o[k] = getd(o, k.c_str()) + v; }
    static void addi(json& o, const std::string& k, int v = 1) { obj(o); o[k] = (int)getd(o, k.c_str()) + v; }

    json& day() {
        json& d = st["daily"][stamp(true)];
        if (!d.contains("s")) d = {{"s", 0.0}, {"ups", 0}, {"chars", json::array()}};
        return d;
    }

    // state from RTAPI, or guessed: under sea level = swimming, an even sink at the glider's rate = gliding
    std::string classify(const S& s) {
        if (s.mount != "foot") return s.mount;
        if (s.rt >= 0) return (s.rt & 24) ? "swim" : (s.rt & 32) ? "glide" : "foot";
        if (s.p[1] < -0.9f) return "swim";
        if (win.size() < 15) return "foot";
        for (auto& w : win) if (w.mount != "foot") return "foot";
        double mh = 0, mz = 0;
        int n = 0;
        for (size_t i = 1; i < win.size(); ++i) {
            double g = win[i].t - win[i - 1].t;
            if (g <= 0) continue;
            mh += distH(win[i].p, win[i - 1].p) / g;
            mz += (win[i].p[1] - win[i - 1].p[1]) / g;
            ++n;
        }
        if (n < 12) return "foot";
        mh /= n; mz /= n;
        std::vector<double> ch;
        size_t j = 0;
        for (size_t k = 0; k < win.size(); ++k) {
            while (j < win.size() && win[j].t < win[k].t + 0.5) ++j;
            if (j < win.size()) ch.push_back((win[j].p[1] - win[k].p[1]) / (win[j].t - win[k].t));
        }
        if (ch.size() < 5) return "foot";
        double cz = 0, sd = 0;
        for (double v : ch) cz += v;
        cz /= ch.size();
        for (double v : ch) sd += (v - cz) * (v - cz);
        sd = std::sqrt(sd / ch.size());
        if (mh >= 4.0 && -mz >= 2.6 && -mz <= 3.1 && sd <= 0.2) return "glide";
        return "foot";
    }

    bool skillNear(double a, double b) {
        while (!skills.empty() && skills.front().second < a - 10) skills.pop_front();
        for (auto& x : skills) if (x.first <= b && x.second >= a) return true;
        return false;
    }

    void moves(json& c, const S& s, const S& p, double gap) {
        double d = dist3(p.p, s.p);
        if (gap > 0 && gap < 0.5 && d > 4 && d < 45 && d / gap > 60) {
            addMove(c, "blink", d, s.combat);
            skills.push_back({s.t - 0.3, s.t + 0.3});
            burst = false;
            return;
        }
        // current speed over 0.25 s vs the average of the 2 s before
        const S* a = nullptr;
        for (auto& w : win) if (s.t - w.t <= 0.25) { a = &w; break; }
        if (!a || s.t - a->t < 0.1) return;
        double v = distH(a->p, s.p) / (s.t - a->t), vz = (s.p[1] - a->p[1]) / (s.t - a->t);
        double base = 0, span = 0;
        const S* q = nullptr;
        for (auto& w : win) {
            if (s.t - w.t > 2.5 || s.t - w.t < 0.5) continue;
            if (q) { base += distH(q->p, w.p); span += w.t - q->t; }
            q = &w;
        }
        base = span > 0 ? base / span : 0;
        double limit = std::max(11.5, 1.4 * base);
        if (!burst) {
            if (v > limit && vz > -5) {
                burst = true; burstT = s.t; burstLimit = limit; burstPath = 0; burstCombat = s.combat;
                skills.push_back({s.t - 0.3, s.t + 2.0});
            }
            return;
        }
        burstPath += distH(p.p, s.p);
        burstCombat = burstCombat || s.combat;
        if (vz < -5 || s.t - burstT > 1.5) { burst = false; return; }
        if (v < burstLimit) {
            double dur = s.t - burstT;
            burst = false;
            if (!skills.empty()) skills.back().second = s.t + 0.3;
            if (dur >= 0.15 && burstPath >= 3)
                addMove(c, burstPath < 9.5 && dur <= 0.9 ? "dodge-sized" : "leap or dash", burstPath, burstCombat);
        }
    }
    void addMove(json& c, const std::string& k, double m, bool combat) {
        json& mv = obj(obj(c["moves"])[k]);
        addi(mv, "n");
        add(mv, "m", m);
        addi(mv, "combat", combat ? 1 : 0);
        addi(day()["moves"], k);
        json& r = obj(obj(st["records"]["moves"])[k]);
        if (m > getd(r, "m")) r = {{"m", m}, {"char", prev.ch}, {"when", stamp()}};
    }

    void hops(json& c, const S& s) {
        double y = s.p[1];
        if (hop) {
            hopApex = std::max(hopApex, y);
            double limit = hopMount == "foot" ? 3.5 : 40.0;
            if (!hopCounted) {
                if (s.mount != hopMount || s.t - hopT > 4 || hopApex - hopY0 > limit) hop = false;
                else if (y < hopApex - 0.5) {
                    if (hopApex - hopY0 >= 0.6) {
                        addi(c["hops"], hopMount);
                        addi(day(), "hops");
                        double hi = hopApex - hopY0;
                        if (hi > getd(obj(c["jump_max"]), hopMount.c_str())) c["jump_max"][hopMount] = hi;
                        hopCounted = true;
                    } else hop = false;
                }
            } else if (std::fabs(y - hopLast) < 0.02 || y <= hopY0 + 0.1 || s.mount != hopMount || s.t - hopT > 4) {
                add(c["airtime"], hopMount, s.t - hopT);
                hop = false;
            }
            hopLast = y;
            return;
        }
        const S* old = nullptr;
        const S* mid = nullptr;
        for (auto& w : win) {
            if (s.t - w.t >= 0.25 && s.t - w.t <= 0.7 && !old) old = &w;
            if (s.t - w.t >= 0.1 && s.t - w.t < 0.25) mid = &w;
        }
        if (!old || !mid) return;
        double before = (mid->p[1] - old->p[1]) / std::max(mid->t - old->t, 0.05);
        double nowv = (y - mid->p[1]) / std::max(s.t - mid->t, 0.05);
        if (before <= 0.8 && nowv > 2.5 && y > -0.5) {
            hop = true; hopCounted = false; hopT = s.t; hopY0 = mid->p[1]; hopApex = y; hopLast = y; hopMount = s.mount;
        }
    }

    void falls(json& c, const S& s, const std::string& state) {
        const S* a = nullptr;
        for (auto& w : win) if (s.t - w.t <= 0.4) { a = &w; break; }
        double vz = a && s.t > a->t ? (s.p[1] - a->p[1]) / (s.t - a->t) : 0;
        if (!fall) {
            if (state == "foot" && vz < -FALL_START) {
                double top = s.p[1];
                for (auto& w : win) if (s.t - w.t <= 3) top = std::max(top, (double)w.p[1]);
                fall = true; fallTop = top; fallLow = s.p[1]; fallT = s.t;
                if (s.t - dismountAt < 2.5) { addi(c, "air_dismounts"); dismountAt = -99; }
            }
            return;
        }
        fallLow = std::min(fallLow, (double)s.p[1]);
        if (state == "foot" && vz < -5.0) return;
        std::string how = state == "foot" ? "ground" : state == "swim" ? "water" : "caught";
        double h = fallTop - (how == "caught" ? fallLow : s.p[1]);
        fall = false;
        if (h < FALL_MIN) return;
        std::string mid = std::to_string(s.map);
        st["falls"].push_back({{"when", stamp()}, {"char", s.ch}, {"map", mid}, {"m", h}, {"end", how},
                               {"secs", s.t - fallT}, {"no_damage", HOMES.count(mid) > 0}});
        fallWatch = how == "ground" ? &st["falls"].back() : nullptr;
        fallWatchT = s.t;
    }

    // one sample from MumbleLink (s.ch empty = not in a map)
    void sample(S s) {
        EnterCriticalSection(&lock);
        step(s);
        LeaveCriticalSection(&lock);
    }

    void step(S& s) {
        double t = s.t;
        if (s.ch.empty()) {                    // loading screen, character select
            have = false;
            win.clear();
            topwin.clear();
            speedwin.clear();
            return;
        }
        json& c = ch(s);
        json& d = day();
        bool fresh = !have || prev.ch != s.ch || t - prev.t > 180;
        double gap = fresh ? 0.0 : std::min(t - prev.t, 1.0);
        c["last"] = stamp();
        add(d, "s", gap);
        bool listed = false;
        for (auto& x : d["chars"]) if (x == s.ch) listed = true;
        if (!listed) d["chars"].push_back(s.ch);
        add(st["hours"], std::to_string(hourNow()), gap);
        if (s.combat) add(c, "combat_s", gap);
        if (fresh || !sess) {
            st["sessions"].push_back({{"start", stamp()}, {"end", stamp()}, {"char", s.ch}, {"s", 0.0}, {"m", 0.0},
                                      {"maps", json::array()}});
            sess = &st["sessions"].back();
            sessM = 0;
            rideMount = "foot";
        }
        (*sess)["end"] = stamp();
        add(*sess, "s", gap);
        std::string mid = std::to_string(s.map);
        bool seenMap = false;
        for (auto& x : (*sess)["maps"]) if (x == mid) seenMap = true;
        if (!seenMap) (*sess)["maps"].push_back(mid);
        if (!st["map_names"].contains(mid)) st["map_names"][mid] = "";

        // mount changes
        if (s.mount != rideMount) {
            if (rideMount != "foot") {
                json& r = obj(obj(c["rides"])[rideMount]);
                double dur = t - rideSince;
                addi(r, "n");
                add(r, "s", dur);
                r["max"] = std::max(getd(r, "max"), dur);
                if (s.mount != "foot") addi(c, "swaps");
            }
            if (s.mount != "foot") { addi(c["ups"], s.mount); addi(d, "ups"); }
            else { dismountAt = t; lastDismount = t; }
            rideMount = s.mount;
            rideSince = t;
        }
        // downs and deaths
        if (s.rt >= 0) {
            if (rtPrev >= 0 && !fresh) {
                if ((s.rt & 2) && !(rtPrev & 2)) { addi(c, "downs"); addi(d, "downs"); }
                if (!(s.rt & 3) && (rtPrev & 3)) {
                    addi(c, "deaths"); addi(d, "deaths");
                    if (fallWatch && t - fallWatchT < 5) { (*fallWatch)["died"] = true; fallWatch = nullptr; }
                }
            }
            rtPrev = s.rt;
        }

        // teleports: map change or a jump of more than 25 m
        if (have && !fresh) {
            double jd = dist3(prev.p, s.p), jg = t - prev.t;
            if (prev.map != s.map || (jd > 25 && (jg > 1.0 || jd / std::max(jg, 0.01) > TELEPORT))) {
                st["jumps"].push_back({{"when", stamp()}, {"char", s.ch}, {"gap", jg},
                                       {"from", {prev.map, prev.p[0], prev.p[1], prev.p[2]}},
                                       {"to", {s.map, s.p[0], s.p[1], s.p[2]}}, {"level", level}});
                win.clear(); topwin.clear(); speedwin.clear();
                fall = false; hop = false; burst = false;
                if (fallWatch && prev.map == s.map) { (*fallWatch)["died"] = true; }
                fallWatch = nullptr;
                prev = s; have = true;
                return;
            }
        }
        if (fallWatch && have && dist3(prev.p, s.p) > 1.5) fallWatch = nullptr;   // moved: alive

        if (!have || prev.map != s.map || gap <= 0 || t - prev.t > 1.0) {
            prev = s; have = true; win.clear(); win.push_back(s);
            return;
        }
        win.push_back(s);
        while (!win.empty() && t - win.front().t > 2.5) win.pop_front();
        state = classify(s);

        json& b = obj(c["buckets"])[state + (s.combat ? "|combat" : "|calm")];
        if (!b.is_array()) b = json::array({0.0, 0.0, 0.0});
        b[2] = (double)b[2] + gap;
        double dd = AIRBORNE.count(state) ? dist3(prev.p, s.p) : distH(prev.p, s.p);
        double dy = s.p[1] - prev.p[1];
        bool moving = dd / gap > MOVING;
        if (!moving) {
            if (stillSince < 0) stillSince = t;
            if (t - stillSince > 5) stretch = 0;
            dd = 0;
        } else {
            stillSince = -1;
            b[1] = (double)b[1] + gap;
        }
        if (dd > 0) {
            b[0] = (double)b[0] + dd;
            add(c["maps"], mid, dd);
            add(c["modes"], mode(s.mapType), dd);
            add(c["days"], stamp(true), dd);
            add(st["days"], stamp(true), dd);
            if (dy > 0) c["climb"] = (double)c["climb"] + dy; else c["descent"] = (double)c["descent"] - dy;
            stretch += dd;
            sessM += dd;
            (*sess)["m"] = sessM;
            json& rec = st["records"];
            if (stretch > getd(rec["stretch"], "m")) rec["stretch"] = {{"m", stretch}, {"char", s.ch}, {"when", stamp()}};
            if (sessM > getd(rec["session"], "m")) rec["session"] = {{"m", sessM}, {"char", s.ch}, {"when", stamp()}};
            if (state == "swim" && -s.p[1] > getd(rec["dive"], "m"))
                rec["dive"] = {{"m", -s.p[1]}, {"char", s.ch}, {"when", stamp()}, {"map", mid}};
        }
        // top speed over the fastest full second
        topwin.push_back({t, dd});
        while (!topwin.empty() && t - topwin.front().first > 1.0) topwin.pop_front();
        double span = topwin.empty() ? 0 : t - topwin.front().first;
        if (span >= 0.8) {
            double sum = 0;
            for (size_t i = 1; i < topwin.size(); ++i) sum += topwin[i].second;
            double v = sum / span;
            bool clean = (state != "foot" && state != "swim") || !(fall || skillNear(t - 1.0, t) || t - lastDismount < 3);
            if (clean && v > getd(obj(c["top"]), state.c_str())) {
                c["top"][state] = v;
                c["top_at"][state] = {{"when", stamp()}, {"map", mid}};
            }
        }
        // speed boosts: steady stretches, level ground on foot
        if ((state == "foot" || state == "swim") && win.size() >= 10) {
            std::vector<double> ch, chz;
            size_t j = 0;
            for (size_t k = 0; k < win.size(); ++k) {
                while (j < win.size() && win[j].t < win[k].t + 0.5) ++j;
                if (j < win.size()) {
                    ch.push_back(dist3(win[k].p, win[j].p) / (win[j].t - win[k].t));
                    chz.push_back((win[j].p[1] - win[k].p[1]) / (win[j].t - win[k].t));
                }
            }
            if (ch.size() >= 8) {
                double v = 0, sd = 0, vz = 0;
                for (double x : ch) v += x;
                v /= ch.size();
                for (double x : ch) sd += (x - v) * (x - v);
                for (double x : chz) vz += x;
                sd = std::sqrt(sd / ch.size());
                vz /= chz.size();
                if (v >= 1.0 && sd <= 0.08 * v && (state != "foot" || std::fabs(vz) <= 0.5)) {
                    char k[16];
                    snprintf(k, sizeof k, "%.2f", std::round(v * 4) / 4);
                    add(c["speedhist"][state], k, gap);
                }
            }
        }
        if (state == "foot" || state == "swim") moves(c, s, prev, gap);
        hops(c, s);
        falls(c, s, state);
        // live speed over the last half second
        speedwin.push_back({t, {s.p[0], s.p[1], s.p[2]}});
        while (!speedwin.empty() && t - speedwin.front().first > 0.5) speedwin.pop_front();
        if (speedwin.size() > 1) {
            double path = 0;
            for (size_t i = 1; i < speedwin.size(); ++i) path += dist3(speedwin[i - 1].second.data(), speedwin[i].second.data());
            liveSpeed = path / (speedwin.back().first - speedwin.front().first);
        }
        prev = s;
    }
    int level = 80;

    // background: name maps, classify jumps (GW2 API), save
    void background() {
        EnterCriticalSection(&lock);
        std::vector<std::string> names;
        for (auto& [k, v] : st["map_names"].items()) if (v == "") names.push_back(k);
        std::vector<json> todo;
        std::vector<size_t> idx;
        for (size_t i = 0; i < st["jumps"].size(); ++i)
            if (!st["jumps"][i].contains("kind")) { todo.push_back(st["jumps"][i]); idx.push_back(i); }
        LeaveCriticalSection(&lock);
        for (auto& n : names) {
            json m = mapInfo(n);
            if (m.is_null()) break;
            EnterCriticalSection(&lock);
            st["map_names"][n] = m.value("name", "?");
            LeaveCriticalSection(&lock);
        }
        for (size_t i = 0; i < todo.size(); ++i) {
            if (!classifyJump(todo[i])) break;
            EnterCriticalSection(&lock);
            if (idx[i] < st["jumps"].size()) st["jumps"][idx[i]] = todo[i];
            LeaveCriticalSection(&lock);
        }
    }
};

}  // namespace trk
