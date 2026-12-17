// report.inc: the tabs of the in-game window built from the addon's own stats (standalone mode). The same
// tabs and wording as ui_export.py. Included by awty.cpp after tracker.inc.
namespace rpt {

using trk::json;
using Row = std::vector<std::string>;

std::string fm(double m) {
    char b[32];
    if (m < 1000) snprintf(b, sizeof b, "%.0f m", m);
    else snprintf(b, sizeof b, "%.1f km", m / 1000);
    return b;
}
std::string hrs(double s) {
    char b[32];
    if (s >= 3600) snprintf(b, sizeof b, "%.1f h", s / 3600);
    else if (s >= 60) snprintf(b, sizeof b, "%.0f min", s / 60);
    else snprintf(b, sizeof b, "%.0f s", s);
    return b;
}
std::string spd(double m, double s) {
    if (s < 1) return "-";
    char b[32];
    snprintf(b, sizeof b, "%.1f m/s", m / s);
    return b;
}
std::string coins(int c) {
    char b[48];
    if (c >= 10000) snprintf(b, sizeof b, "%dg %ds %dc", c / 10000, c / 100 % 100, c % 100);
    else if (c >= 100) snprintf(b, sizeof b, "%ds %dc", c / 100, c % 100);
    else snprintf(b, sizeof b, "%dc", c);
    return b;
}
std::string num(double v, const char* f = "%.0f") { char b[32]; snprintf(b, sizeof b, f, v); return b; }
std::string fun(double m) {
    char b[64];
    if (m >= 42195) snprintf(b, sizeof b, "%.1f marathons", m / 42195);
    else if (m >= 8848) snprintf(b, sizeof b, "%.1f x the height of Everest", m / 8848);
    else snprintf(b, sizeof b, "%.0f sprints of 100 m", m / 100);
    return b;
}

struct Out {
    std::vector<Block> b;
    void head(const std::string& s) { b.push_back({'H', {{s}}}); }
    void text(const std::string& s) { b.push_back({'T', {{s}}}); }
    void kv(const std::vector<std::pair<std::string, std::string>>& r) {
        Block x{'K', {}};
        for (auto& [k, v] : r) x.rows.push_back({k, v});
        if (!x.rows.empty()) b.push_back(x);
    }
    void bars(const std::vector<std::tuple<std::string, double, std::string>>& r, double whole = -1) {
        if (r.empty()) return;
        if (whole < 0) { whole = 0; for (auto& x : r) whole = std::max(whole, std::get<1>(x)); }
        Block x{'B', {}};
        for (auto& [l, v, t] : r) x.rows.push_back({l, num(whole > 0 ? v / whole : 0, "%.4f"), t});
        b.push_back(x);
    }
    void table(const Row& h, const std::vector<Row>& r) {
        Block x{'R', {h}};
        for (auto& row : r) x.rows.push_back(row);
        b.push_back(x);
    }
};

template <class M> std::vector<std::pair<std::string, double>> sorted(const M& m) {
    std::vector<std::pair<std::string, double>> v(m.begin(), m.end());
    std::sort(v.begin(), v.end(), [](auto& a, auto& b) { return a.second > b.second; });
    return v;
}

struct Agg {
    std::map<std::string, double> mounts, modes, maps, present, ups, hops, airtime, jumpMax;
    std::map<std::string, std::array<double, 3>> moves;   // n, m, combat
    std::map<std::string, std::array<double, 3>> rides;   // n, s, max
    std::map<std::string, std::array<double, 3>> buckets;
    double total = 0, swaps = 0, air = 0, combatS = 0, deaths = 0, downs = 0;
    std::vector<const json*> jumps, falls, sessions;
};

Agg aggregate(const json& st, const std::string& who) {
    Agg a;
    for (auto& [name, c] : st["chars"].items()) {
        if (!who.empty() && name != who) continue;
        if (c.contains("buckets"))
            for (auto& [k, b] : c["buckets"].items()) {
                std::string m = k.substr(0, k.find('|'));
                a.mounts[m] += (double)b[0];
                a.present[m] += (double)b[2];
                for (int i = 0; i < 3; ++i) a.buckets[k][i] += (double)b[i];
            }
        auto sum = [&](const char* key, std::map<std::string, double>& to) {
            if (c.contains(key)) for (auto& [k, v] : c[key].items()) to[k] += (double)v;
        };
        sum("modes", a.modes); sum("maps", a.maps); sum("ups", a.ups); sum("hops", a.hops); sum("airtime", a.airtime);
        if (c.contains("jump_max")) for (auto& [k, v] : c["jump_max"].items()) a.jumpMax[k] = std::max(a.jumpMax[k], (double)v);
        if (c.contains("moves"))
            for (auto& [k, v] : c["moves"].items()) {
                a.moves[k][0] += v.value("n", 0); a.moves[k][1] += v.value("m", 0.0); a.moves[k][2] += v.value("combat", 0);
            }
        if (c.contains("rides"))
            for (auto& [k, v] : c["rides"].items()) {
                a.rides[k][0] += v.value("n", 0); a.rides[k][1] += v.value("s", 0.0);
                a.rides[k][2] = std::max(a.rides[k][2], v.value("max", 0.0));
            }
        a.swaps += c.value("swaps", 0); a.air += c.value("air_dismounts", 0); a.combatS += c.value("combat_s", 0.0);
        a.deaths += c.value("deaths", 0); a.downs += c.value("downs", 0);
    }
    for (auto& [k, v] : a.mounts) a.total += v;
    for (auto& j : st["jumps"]) if (j.contains("kind") && (who.empty() || j.value("char", "") == who)) a.jumps.push_back(&j);
    for (auto& f : st["falls"]) if (who.empty() || f.value("char", "") == who) a.falls.push_back(&f);
    for (auto& x : st["sessions"]) if (who.empty() || x.value("char", "") == who) a.sessions.push_back(&x);
    return a;
}

std::string mapName(const json& st, const std::string& id) {
    std::string n = st["map_names"].value(id, "");
    return n.empty() ? "map " + id : n;
}

std::vector<Tab> build(const json& st, const std::string& who, const std::string& liveChar, const std::string& liveState,
                       double liveSpeed, double sessM, uint32_t liveMap) {
    Agg a = aggregate(st, who);
    std::vector<Tab> tabs;
    std::string today = trk::stamp(true);
    auto dayDist = [&](const std::string& d) {
        if (who.empty()) return st["days"].value(d, 0.0);
        return st["chars"].contains(who) && st["chars"][who].contains("days") ? st["chars"][who]["days"].value(d, 0.0) : 0.0;
    };
    // Now
    {
        Out o;
        if (!liveChar.empty()) {
            o.head(liveChar);
            o.kv({{"moving as", liveState}, {"speed", spd(liveSpeed, 1) + "  (" + num(liveSpeed * 3.6) + " km/h)"},
                  {"this session", fm(sessM)}, {"map", mapName(st, std::to_string(liveMap))}});
        } else o.text("Not in game right now.");
        json day = st["daily"].value(today, json::object());
        int wpn = 0, wpc = 0;
        for (auto* j : a.jumps) if ((*j)["kind"] == "waypoint" && j->value("when", "").substr(0, 10) == today) { ++wpn; wpc += j->value("cost", 0); }
        int mv = 0;
        if (day.contains("moves")) for (auto& [k, v] : day["moves"].items()) mv += (int)v;
        o.head("Today");
        o.kv({{"distance", fm(dayDist(today))}, {"played", hrs(day.value("s", 0.0))}, {"mount-ups", num(day.value("ups", 0))},
              {"jumps", num(day.value("hops", 0))}, {"movement skills", num(mv)}, {"waypoints", num(wpn) + "  (" + coins(wpc) + ")"}});
        double tele = 0;
        for (auto* j : a.jumps) if ((*j)["metres"].is_number()) tele += (double)(*j)["metres"];
        o.head("All time");
        o.kv({{"tracked since", st.value("since", "").substr(0, 10)}, {"distance", fm(a.total) + "  (" + fun(a.total) + ")"},
              {"teleported", fm(tele)}});
        tabs.push_back({"Now", o.b});
    }
    // Distance
    {
        Out o;
        std::vector<std::tuple<std::string, double, std::string>> r;
        o.head("By mount");
        for (auto& [k, v] : sorted(a.mounts)) r.push_back({k, v, fm(v)});
        o.bars(r, a.total);
        r.clear();
        o.head("By game mode");
        for (auto& [k, v] : sorted(a.modes)) r.push_back({k, v, fm(v)});
        o.bars(r, a.total);
        o.head("Characters");
        std::vector<Row> rows;
        for (auto& [name, c] : st["chars"].items()) {
            if (!who.empty() && name != who) continue;
            double m = 0, pres = 0, mov = 0;
            std::map<std::string, double> pm;
            for (auto& [k, b] : c["buckets"].items()) { m += (double)b[0]; pres += (double)b[2]; mov += (double)b[1]; pm[k.substr(0, k.find('|'))] += (double)b[0]; }
            auto fav = sorted(pm);
            rows.push_back({name, fm(m), hrs(pres), spd(m, mov), fav.empty() ? "-" : fav[0].first, fm(c.value("climb", 0.0))});
        }
        o.table({"character", "distance", "played", "avg moving", "favourite", "climbed"}, rows);
        o.head("Most walked maps");
        r.clear();
        int n = 0;
        for (auto& [k, v] : sorted(a.maps)) { if (n++ >= 12) break; r.push_back({mapName(st, k), v, fm(v)}); }
        o.bars(r);
        tabs.push_back({"Distance", o.b});
    }
    // Mounts
    {
        Out o;
        double allt = 0;
        for (auto& [k, v] : a.present) allt += v;
        std::vector<Row> rows;
        std::vector<std::tuple<std::string, double, std::string>> r;
        for (auto& [m, t] : sorted(a.present)) {
            auto rd = a.rides.count(m) ? a.rides[m] : std::array<double, 3>{0, 0, 0};
            rows.push_back({m, a.ups.count(m) ? num(a.ups[m]) : "", hrs(t), num(allt ? 100 * t / allt : 0) + "%",
                            rd[0] ? hrs(rd[1] / rd[0]) : "", rd[0] ? hrs(rd[2]) : "", fm(a.mounts[m]),
                            a.hops.count(m) ? num(a.hops[m]) : ""});
            r.push_back({m, t, hrs(t)});
        }
        o.table({"", "mount-ups", "time", "share", "avg ride", "longest", "distance", "jumps"}, rows);
        o.head("Time share");
        o.bars(r, allt);
        double ups = 0, hops = 0, airt = 0, fallt = 0;
        for (auto& [k, v] : a.ups) ups += v;
        for (auto& [k, v] : a.hops) hops += v;
        for (auto& [k, v] : a.airtime) airt += v;
        for (auto* f : a.falls) fallt += f->value("secs", 0.0);
        auto fav = sorted(a.ups);
        o.kv({{"mount-ups", num(ups)}, {"favourite ride", fav.empty() ? "-" : fav[0].first + " (" + num(fav[0].second) + "x)"},
              {"mount swaps in the saddle", num(a.swaps)}, {"jumped off in mid-air", num(a.air)},
              {"jumps in total", num(hops)}, {"time in the air jumping", hrs(airt)}, {"time falling", hrs(fallt)}});
        if (!a.jumpMax.empty()) {
            o.head("Highest jumps");
            rows.clear();
            for (auto& [m, v] : sorted(a.jumpMax)) rows.push_back({m, fm(v), num(a.hops[m]), hrs(a.airtime[m])});
            o.table({"", "highest", "jumps", "air time"}, rows);
        }
        tabs.push_back({"Mounts", o.b});
    }
    // Travel
    {
        Out o;
        if (a.jumps.empty()) o.text("No travel recorded yet.");
        else {
            std::map<std::string, std::vector<const json*>> kinds;
            for (auto* j : a.jumps) kinds[(*j)["kind"]].push_back(j);
            std::vector<Row> rows;
            for (auto& [k, l] : kinds) {
                double d = 0, load = 0;
                int nd = 0;
                for (auto* j : l) { if ((*j)["metres"].is_number()) { d += (double)(*j)["metres"]; ++nd; } load += j->value("gap", 0.0); }
                bool skill = k == "skill teleport";
                rows.push_back({k, num(l.size()), fm(d), nd ? fm(d / nd) : "-", skill ? "-" : num(load / l.size(), "%.1f s"),
                                skill ? "-" : hrs(load)});
            }
            std::sort(rows.begin(), rows.end(), [](auto& x, auto& y) { return std::stoi(x[1]) > std::stoi(y[1]); });
            o.table({"how", "times", "distance", "average", "loading avg", "loading total"}, rows);
            auto& wps = kinds["waypoint"];
            if (!wps.empty()) {
                int cost = 0;
                const json* farj = wps[0];
                for (auto* w : wps) {
                    cost += w->value("cost", 0);
                    if ((*w)["metres"].is_number() && (!(*farj)["metres"].is_number() || (double)(*w)["metres"] > (double)(*farj)["metres"])) farj = w;
                }
                o.head("Waypoints");
                o.kv({{"used", num(wps.size())}, {"cost (estimated)", coins(cost) + ", average " + coins(cost / (int)wps.size())},
                      {"longest jump", fm((*farj)["metres"].is_number() ? (double)(*farj)["metres"] : 0) + " to " +
                                           farj->value("dest", "") + " (" + coins(farj->value("cost", 0)) + ")"}});
            }
            std::map<std::string, double> dest;
            for (auto* j : a.jumps) {
                std::string k = (*j)["kind"];
                if (k == "skill teleport" || k == "other teleport") continue;
                dest[k == "waypoint" ? j->value("dest", "") : j->value("map", "")] += 1;
            }
            o.head("Most travelled to");
            std::vector<std::tuple<std::string, double, std::string>> r;
            int n = 0;
            for (auto& [d, c] : sorted(dest)) { if (n++ >= 10) break; r.push_back({d, c, num(c) + "x"}); }
            o.bars(r);
            for (const char* k : {"pass, portal or tome", "map portal", "home instance", "instance"}) {
                if (!kinds.count(k) || kinds[k].empty()) continue;
                std::map<std::string, double> m;
                for (auto* j : kinds[k]) m[j->value("dest", "")] += 1;
                o.head(k);
                r.clear();
                for (auto& [d, c] : sorted(m)) r.push_back({d, c, num(c) + "x"});
                o.bars(r);
            }
            double load = 0, slow = -1, tele = 0;
            const json* sj = nullptr;
            int nl = 0;
            for (auto* j : a.jumps) {
                if ((*j)["metres"].is_number()) tele += (double)(*j)["metres"];
                if ((*j)["kind"] == "skill teleport") continue;
                ++nl;
                load += j->value("gap", 0.0);
                if (j->value("gap", 0.0) > slow) { slow = j->value("gap", 0.0); sj = j; }
            }
            if (sj) {
                o.head("Loading screens and the big picture");
                o.kv({{"loading screens", num(nl)}, {"time in loading screens", hrs(load)},
                      {"slowest", num(slow) + " s (" + sj->value("kind", "") + " to " + sj->value("dest", "") + ")"},
                      {"own power vs teleported", fm(a.total) + " vs " + fm(tele)}});
            }
        }
        tabs.push_back({"Travel", o.b});
    }
    // Skills
    {
        Out o;
        double n = 0;
        for (auto& [k, v] : a.moves) n += v[0];
        if (!n) o.text("No movement skills seen yet: dodges, leaps, dashes and blinks show up here.");
        else {
            std::vector<Row> rows;
            std::vector<std::tuple<std::string, double, std::string>> r;
            double moved = 0, fights = 0;
            for (auto& [k, v] : a.moves) {
                rows.push_back({k, num(v[0]), fm(v[1]), fm(v[0] ? v[1] / v[0] : 0), num(v[0] ? 100 * v[2] / v[0] : 0) + "%"});
                r.push_back({k, v[0], num(v[0]) + "x"});
                moved += v[1]; fights += v[2];
            }
            o.table({"kind", "uses", "distance", "average", "in combat"}, rows);
            o.head("Most used");
            std::sort(r.begin(), r.end(), [](auto& x, auto& y) { return std::get<1>(x) > std::get<1>(y); });
            o.bars(r);
            std::vector<std::pair<std::string, std::string>> kv{{"carried you", fm(moved)}};
            if (a.combatS > 60) kv.push_back({"per minute of fighting", num(fights / (a.combatS / 60), "%.1f")});
            o.kv(kv);
            o.text("Read from movement, GW2 doesn't say which skill it was.");
        }
        tabs.push_back({"Skills", o.b});
    }
    // Speeds
    {
        Out o;
        std::vector<Row> rows;
        std::map<std::string, double> top;
        for (auto& [name, c] : st["chars"].items()) {
            if (!who.empty() && name != who) continue;
            if (c.contains("top")) for (auto& [k, v] : c["top"].items()) top[k] = std::max(top[k], (double)v);
        }
        for (auto& [m, t] : sorted(a.mounts)) {
            auto cl = a.buckets[m + "|calm"], fi = a.buckets[m + "|combat"];
            double pres = cl[2] + fi[2];
            rows.push_back({m, spd(cl[0], cl[1]), spd(fi[0], fi[1]), spd(top[m], 1), pres ? num(100 * (cl[1] + fi[1]) / pres) + "%" : "-"});
        }
        o.table({"", "out of combat", "in combat", "top speed", "moving"}, rows);
        const char* TIERS[] = {"slowed", "normal", "+25%", "swiftness +33%", "other boost", "superspeed"};
        const double LIM[] = {0.9, 1.1, 1.29, 1.42, 1.85, 1e9};
        for (const char* state : {"foot", "swim"}) {
            std::map<std::string, double> tiers;
            double tot = 0, avg = 0;
            for (auto& [name, c] : st["chars"].items()) {
                if (!who.empty() && name != who) continue;
                if (!c.contains("speedhist") || !c["speedhist"].contains(state)) continue;
                for (auto& [k, v] : c["speedhist"][state].items()) {
                    double sp = std::stod(k), s = v;
                    tot += s; avg += sp * s;
                    double rr = sp / 7.47;
                    if (std::string(state) == "swim") {
                        int pct = (int)std::lround((rr - 1) * 10) * 10;
                        tiers[pct == 0 ? "base speed" : (pct > 0 ? "+" : "") + std::to_string(pct) + "%"] += s;
                    } else {
                        int i = 0;
                        while (rr >= LIM[i]) ++i;
                        tiers[TIERS[i]] += s;
                    }
                }
            }
            if (tot < 5) continue;
            avg /= tot;
            o.head(std::string("Speed boosts ") + (std::string(state) == "foot" ? "on foot" : "swimming") + ": average " +
                   num(avg, "%.2f") + " m/s, " + num(100 * (avg / 7.47 - 1), "%+.0f") + "%");
            std::vector<std::tuple<std::string, double, std::string>> r;
            for (auto& [k, v] : sorted(tiers)) r.push_back({k, v, num(100 * v / tot) + "%"});
            o.bars(r, tot);
        }
        tabs.push_back({"Speeds", o.b});
    }
    // Falls
    {
        Out o;
        if (a.deaths || a.downs) o.kv({{"deaths", num(a.deaths)}, {"downed", num(a.downs)}});
        if (a.falls.empty()) o.text("No falls recorded yet.");
        else {
            double tot = 0, secs = 0;
            int ground = 0, water = 0, caught = 0, died = 0;
            const json* big = a.falls[0];
            std::map<std::string, double> bands, dead;
            const char* BN[] = {"3-5 m", "5-10 m", "10-20 m", "20-40 m", "40-80 m", "80 m +"};
            const double BL[] = {5, 10, 20, 40, 80, 1e9};
            for (auto* f : a.falls) {
                double m = f->value("m", 0.0);
                tot += m; secs += f->value("secs", 0.0);
                std::string e = f->value("end", "");
                ground += e == "ground"; water += e == "water"; caught += e == "caught";
                died += f->value("died", false);
                if (m > big->value("m", 0.0)) big = f;
                if (e == "ground" && !f->value("no_damage", false)) {
                    int i = 0;
                    while (m >= BL[i]) ++i;
                    bands[BN[i]] += 1;
                    if (f->value("died", false)) dead[BN[i]] += 1;
                }
            }
            o.kv({{"falls", num(a.falls.size()) + ", " + fm(tot) + " in total"}, {"time falling", hrs(secs)},
                  {"landed on ground / water / caught", num(ground) + " / " + num(water) + " / " + num(caught)},
                  {"deaths after a fall", num(died)},
                  {"biggest", fm(big->value("m", 0.0)) + ", " + mapName(st, big->value("map", ""))}});
            if (!bands.empty()) {
                o.head("Ground landings where falls hurt");
                std::vector<std::tuple<std::string, double, std::string>> r;
                for (auto* bn : BN)
                    if (bands.count(bn)) r.push_back({bn, bands[bn], num(bands[bn]) + (dead[bn] ? "  (" + num(dead[bn]) + " died)" : "")});
                o.bars(r);
            }
        }
        tabs.push_back({"Falls", o.b});
    }
    // Days
    {
        Out o;
        std::map<std::string, const json*> days;
        for (auto& [d, v] : st["daily"].items())
            if (v.value("s", 0.0) > 60) {
                bool mine = who.empty();
                if (!mine) for (auto& x : v["chars"]) if (x == who) mine = true;
                if (mine) days[d] = &v;
            }
        if (days.empty()) o.text("No full day tracked yet.");
        else {
            double play = 0, dist = 0, ups = 0;
            for (auto& [d, v] : days) { play += v->value("s", 0.0); dist += dayDist(d); ups += v->value("ups", 0); }
            double n = days.size();
            o.kv({{"days played", num(n)}, {"per day played", hrs(play / n) + ", " + fm(dist / n)}, {"mount-ups per day", num(ups / n)}});
            o.head("Top days");
            std::vector<std::pair<std::string, double>> order;
            for (auto& [d, v] : days) order.push_back({d, dayDist(d)});
            std::sort(order.begin(), order.end(), [](auto& x, auto& y) { return x.second > y.second; });
            std::vector<Row> rows;
            for (size_t i = 0; i < order.size() && i < 10; ++i) {
                auto* v = days[order[i].first];
                rows.push_back({order[i].first, fm(order[i].second), hrs(v->value("s", 0.0)), num(v->value("ups", 0))});
            }
            o.table({"day", "distance", "played", "mount-ups"}, rows);
            std::map<int, double> hrsm;
            for (auto& [h, v] : st["hours"].items()) hrsm[std::stoi(h)] += (double)v;
            if (!hrsm.empty()) {
                o.head("Time of day");
                std::vector<std::tuple<std::string, double, std::string>> r;
                for (int h = 0; h < 24; ++h) if (hrsm[h] > 0) r.push_back({num(h, "%02.0f") + ":00", hrsm[h], hrs(hrsm[h])});
                o.bars(r);
            }
            double ss = 0, sn = 0, lo = 0;
            for (auto* x : a.sessions) if (x->value("s", 0.0) > 60) { ss += x->value("s", 0.0); ++sn; lo = std::max(lo, x->value("s", 0.0)); }
            if (sn) {
                o.head("Sessions");
                o.kv({{"sessions", num(sn)}, {"average", hrs(ss / sn)}, {"longest", hrs(lo)}});
            }
        }
        tabs.push_back({"Days", o.b});
    }
    // Records
    {
        Out o;
        std::vector<std::pair<std::string, std::string>> r;
        const json& rec = st["records"];
        if (who.empty() && !st["days"].empty()) {
            std::string bd;
            double bv = -1;
            for (auto& [d, v] : st["days"].items()) if ((double)v > bv) { bv = v; bd = d; }
            r.push_back({"best day", fm(bv) + "  " + bd});
        }
        for (auto [k, l] : std::vector<std::pair<const char*, const char*>>{{"session", "longest session"}, {"stretch", "longest non-stop"}, {"dive", "deepest dive"}})
            if (rec.contains(k) && (who.empty() || rec[k].value("char", "") == who))
                r.push_back({l, fm(rec[k].value("m", 0.0)) + "  " + rec[k].value("char", "")});
        double bestV = 0, jumpV = 0;
        std::string bestM, bestC, bestW, jumpM, jumpC;
        std::vector<Row> rows;
        std::map<std::string, std::tuple<double, std::string, std::string>> perMount;
        for (auto& [name, c] : st["chars"].items()) {
            if (!who.empty() && name != who) continue;
            if (c.contains("top"))
                for (auto& [m, v] : c["top"].items()) {
                    std::string ww;
                    if (c.contains("top_at") && c["top_at"].contains(m))
                        ww = mapName(st, c["top_at"][m].value("map", "")) + ", " + c["top_at"][m].value("when", "").substr(0, 16);
                    for (auto& ch : ww) if (ch == 'T') { ch = ' '; break; }
                    if ((double)v > std::get<0>(perMount[m])) perMount[m] = {v, name, ww};
                    if ((double)v > bestV) { bestV = v; bestM = m; bestC = name; bestW = ww; }
                }
            if (c.contains("jump_max")) for (auto& [m, v] : c["jump_max"].items()) if ((double)v > jumpV) { jumpV = v; jumpM = m; jumpC = name; }
        }
        if (bestV > 0) r.push_back({"fastest", spd(bestV, 1) + " (" + num(bestV * 3.6) + " km/h)  " + bestC + " on " + bestM + (bestW.empty() ? "" : ", " + bestW)});
        if (jumpV > 0) r.push_back({"highest jump", fm(jumpV) + "  " + jumpC + " on " + jumpM});
        const json* bf = nullptr;
        for (auto* f : a.falls) if (!bf || f->value("m", 0.0) > bf->value("m", 0.0)) bf = f;
        if (bf) r.push_back({"biggest fall", fm(bf->value("m", 0.0)) + "  " + bf->value("char", "")});
        if (rec.contains("moves"))
            for (auto& [k, v] : rec["moves"].items())
                if (who.empty() || v.value("char", "") == who) r.push_back({"longest " + k, fm(v.value("m", 0.0)) + "  " + v.value("char", "")});
        if (r.empty()) o.text("No records yet.");
        else o.kv(r);
        if (!perMount.empty()) {
            o.head("Speed records");
            std::vector<std::pair<std::string, double>> ord;
            for (auto& [m, x] : perMount) ord.push_back({m, std::get<0>(x)});
            std::sort(ord.begin(), ord.end(), [](auto& x, auto& y) { return x.second > y.second; });
            for (auto& [m, v] : ord) rows.push_back({m, spd(v, 1), num(v * 3.6), std::get<1>(perMount[m]), std::get<2>(perMount[m])});
            o.table({"", "top speed", "km/h", "character", "where, when"}, rows);
            o.text("Fastest full second. On foot and swimming without leaps, dashes, blinks and falls.");
        }
        tabs.push_back({"Records", o.b});
    }
    return tabs;
}

}  // namespace rpt
