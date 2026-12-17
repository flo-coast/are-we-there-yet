// Are We There Yet? for Nexus: shows the statistics of the awty tracker in game.
// The tracker is a separate program on Linux that reads MumbleLink. It writes addons/awty/ui.txt
// (all tabs) and live.txt (one line, every second); this addon only draws them with Nexus' ImGui.
// If Raidcore's RTAPI addon is loaded, it also writes rt.txt ten times a second: the character state flags
// (alive, downed, swimming, underwater, gliding), so the tracker knows them exactly instead of guessing.
// Nothing is sent anywhere and nothing in the game is changed or automated.
#include <windows.h>
#include <winhttp.h>
#include <shellapi.h>
#include <algorithm>
#include <array>
#include <cmath>
#include <deque>
#include <map>
#include <set>
#include <tuple>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "imgui/imgui.h"
#include "Nexus.h"
#include "RTAPI.h"
#include "third_party/json.hpp"

namespace {

AddonAPI_t* api = nullptr;
RealTimeData* rt = nullptr;
NexusLinkData_t* nexus = nullptr;
std::string dir;
HANDLE thread = nullptr;
volatile bool running = false;

bool showMain = false;
bool showMini = true;
bool lockMini = false;
const char* ISSUES = "https://github.com/flo-coast/are-we-there-yet/issues/new/choose";

void reportBug() {                                      // opens the bug report page in the default browser
    ShellExecuteA(nullptr, "open", ISSUES, nullptr, nullptr, SW_SHOWNORMAL);
}
float refreshSec = 0.25f;                      // how often the live numbers are read
const float REFRESH[] = {0.1f, 0.25f, 0.5f, 1.0f, 2.0f};
bool loggedOnce = false;
int fallbackTab = 0;
const char* WINDOW = "Are We There Yet?";
const char* KB_TOGGLE = "KB_AWTY_TOGGLE";
const char* KB_MINI = "KB_AWTY_MINI";

struct Block {
    char kind;                                  // H head, T text, K key/value, B bars, R table
    std::vector<std::vector<std::string>> rows;  // R: first row is the header
};
struct Tab {
    std::string name;
    std::vector<Block> blocks;
};
std::vector<Tab> tabs;
CRITICAL_SECTION uiLock;                        // tabs: written by the worker in standalone mode
volatile bool companion = true;                 // the Linux tracker writes ui.txt: show that, keep tracking on our own in the background
std::string who;                                // character filter, "" = all
std::vector<std::string> charNames;
HANDLE netThread = nullptr;
}  // namespace

#include "tracker.inc"
#include "report.inc"
#include "how.inc"
#include "icons.inc"

namespace {
trk::Tracker tracker;
uint8_t* mumble = nullptr;
std::vector<std::string> live;                 // char, state, combat, speed, session, today
FILETIME uiStamp{}, liveStamp{};
DWORD lastLive = 0, lastUi = 0;

std::vector<std::string> split(const std::string& s) {
    std::vector<std::string> out;
    size_t a = 0;
    for (;;) {
        size_t b = s.find('\t', a);
        out.push_back(s.substr(a, b == std::string::npos ? std::string::npos : b - a));
        if (b == std::string::npos) break;
        a = b + 1;
    }
    return out;
}

bool changed(const std::string& path, FILETIME& stamp) {
    WIN32_FILE_ATTRIBUTE_DATA d;
    if (!GetFileAttributesExA(path.c_str(), GetFileExInfoStandard, &d)) return false;
    if (CompareFileTime(&d.ftLastWriteTime, &stamp) == 0) return false;
    stamp = d.ftLastWriteTime;
    return true;
}

std::string slurp(const std::string& path) {
    std::string s;
    if (FILE* f = fopen(path.c_str(), "rb")) {
        char buf[4096];
        size_t n;
        while ((n = fread(buf, 1, sizeof buf, f)) > 0) s.append(buf, n);
        fclose(f);
    }
    return s;
}

void parseUi(const std::string& text) {
    std::vector<Tab> out;
    Block* open = nullptr;                     // the K/B/R block lines are being added to
    size_t a = 0;
    while (a < text.size()) {
        size_t b = text.find('\n', a);
        std::string line = text.substr(a, b == std::string::npos ? std::string::npos : b - a);
        a = b == std::string::npos ? text.size() : b + 1;
        if (line.empty()) continue;
        std::vector<std::string> f = split(line);
        const std::string k = f[0];             // a copy: f loses its first field below
        if (k == "TAB") {
            out.push_back({f.size() > 1 ? f[1] : "?", {}});
            open = nullptr;
            continue;
        }
        if (out.empty()) continue;
        auto& blocks = out.back().blocks;
        f.erase(f.begin());
        if (k == "H" || k == "T") {
            blocks.push_back({k[0], {f}});
            open = nullptr;
        } else if (k == "K" || k == "B") {
            if (!open || open->kind != k[0]) {
                blocks.push_back({k[0], {}});
                open = &blocks.back();
            }
            open->rows.push_back(f);
        } else if (k == "TH") {
            blocks.push_back({'R', {f}});
            open = &blocks.back();
        } else if (k == "TR" && open && open->kind == 'R') {
            open->rows.push_back(f);
        } else if (k == "KE" || k == "TE") {
            open = nullptr;
        }
    }
    tabs.swap(out);
}

void standaloneLive() {
    EnterCriticalSection(&tracker.lock);
    if (tracker.have && !tracker.prev.ch.empty()) {
        char sp[16];
        snprintf(sp, sizeof sp, "%.1f", tracker.liveSpeed);
        double today = tracker.st["days"].value(trk::stamp(true), 0.0);
        live = {tracker.prev.ch, tracker.state, tracker.prev.combat ? "1" : "0", sp, rpt::fm(tracker.sessM), rpt::fm(today)};
    } else live.clear();
    LeaveCriticalSection(&tracker.lock);
}

void refresh() {
    DWORD now = GetTickCount();
    if (!companion) {
        if (now - lastLive >= (DWORD)(refreshSec * 1000)) { lastLive = now; standaloneLive(); }
        return;
    }
    if (now - lastUi >= 2000) {
        lastUi = now;
        if (changed(dir + "\\ui.txt", uiStamp)) {
            std::string t = slurp(dir + "\\ui.txt");
            EnterCriticalSection(&uiLock);
            parseUi(t);
            LeaveCriticalSection(&uiLock);
        }
    }
    if (now - lastLive < (DWORD)(refreshSec * 1000)) return;
    lastLive = now;
    if (changed(dir + "\\live.txt", liveStamp)) {
        std::string s = slurp(dir + "\\live.txt");
        while (!s.empty() && (s.back() == '\n' || s.back() == '\r')) s.pop_back();
        live = s == "-" ? std::vector<std::string>{} : split(s);
    }
}

const ImVec4 GOLD(0.95f, 0.78f, 0.35f, 1.0f);
const ImVec4 DIM(0.70f, 0.70f, 0.70f, 1.0f);

void saveSettings();

void drawBlock(const Block& b, int id) {
    ImGui::PushID(id);
    switch (b.kind) {
    case 'H':
        ImGui::Spacing();
        ImGui::TextColored(GOLD, "%s", b.rows[0].empty() ? "" : b.rows[0][0].c_str());
        ImGui::Separator();
        break;
    case 'T':
        ImGui::TextWrapped("%s", b.rows[0].empty() ? "" : b.rows[0][0].c_str());
        break;
    case 'K':
        if (ImGui::BeginTable("kv", 2, ImGuiTableFlags_SizingFixedFit)) {
            for (auto& r : b.rows) {
                ImGui::TableNextRow();
                ImGui::TableNextColumn();
                ImGui::TextColored(DIM, "%s", r.size() > 0 ? r[0].c_str() : "");
                ImGui::TableNextColumn();
                ImGui::TextUnformatted(r.size() > 1 ? r[1].c_str() : "");
            }
            ImGui::EndTable();
        }
        break;
    case 'B':
        if (ImGui::BeginTable("bars", 2, ImGuiTableFlags_SizingFixedFit)) {
            ImGui::TableSetupColumn("label", ImGuiTableColumnFlags_WidthFixed);
            ImGui::TableSetupColumn("bar", ImGuiTableColumnFlags_WidthStretch);
            for (auto& r : b.rows) {
                ImGui::TableNextRow();
                ImGui::TableNextColumn();
                ImGui::TextUnformatted(r.size() > 0 ? r[0].c_str() : "");
                ImGui::TableNextColumn();
                float f = r.size() > 1 ? (float)atof(r[1].c_str()) : 0.0f;
                ImGui::PushStyleColor(ImGuiCol_PlotHistogram, ImVec4(0.85f, 0.62f, 0.20f, 0.85f));
                ImGui::ProgressBar(f, ImVec2(-1.0f, 0.0f), r.size() > 2 ? r[2].c_str() : "");
                ImGui::PopStyleColor();
            }
            ImGui::EndTable();
        }
        break;
    case 'R': {
        int cols = b.rows.empty() ? 0 : (int)b.rows[0].size();
        if (cols > 0 && ImGui::BeginTable("t", cols, ImGuiTableFlags_RowBg | ImGuiTableFlags_BordersInnerH |
                                          ImGuiTableFlags_SizingFixedFit | ImGuiTableFlags_Resizable)) {
            for (auto& h : b.rows[0]) ImGui::TableSetupColumn(h.c_str());
            ImGui::TableHeadersRow();
            for (size_t i = 1; i < b.rows.size(); ++i) {
                ImGui::TableNextRow();
                for (int c = 0; c < cols; ++c) {
                    ImGui::TableNextColumn();
                    ImGui::TextUnformatted(c < (int)b.rows[i].size() ? b.rows[i][c].c_str() : "");
                }
            }
            ImGui::EndTable();
        }
        break;
    }
    }
    ImGui::PopID();
}

void render() {
    if (!api) return;
    refresh();
    if (nexus && !nexus->IsGameplay) return;
    if (showMini) {
        ImGui::SetNextWindowBgAlpha(0.55f);
        ImGui::SetNextWindowPos(ImVec2(20, 300), ImGuiCond_FirstUseEver);
        ImGuiWindowFlags fl = ImGuiWindowFlags_NoTitleBar | ImGuiWindowFlags_AlwaysAutoResize |
                              ImGuiWindowFlags_NoFocusOnAppearing | ImGuiWindowFlags_NoNav | ImGuiWindowFlags_NoCollapse;
        if (lockMini) fl |= ImGuiWindowFlags_NoMove;
        if (ImGui::Begin("Are We There Yet mini", nullptr, fl)) {
            if (live.size() >= 6) {
                ImGui::TextColored(GOLD, "%s", live[1].c_str());
                ImGui::SameLine();
                double ms = atof(live[3].c_str());
                ImGui::Text("%.1f m/s  %.0f km/h%s", ms, ms * 3.6, live[2] == "1" ? "  (combat)" : "");
                ImGui::TextColored(DIM, "session %s   today %s", live[4].c_str(), live[5].c_str());
            } else {
                ImGui::TextColored(DIM, "Are We There Yet? tracker not running");
            }
            // drag anywhere to move it; a click that didn't move opens the big window
            if (ImGui::IsWindowHovered() && ImGui::IsMouseReleased(0) &&
                ImGui::GetIO().MouseDragMaxDistanceSqr[0] < 16.0f)
                showMain = !showMain;
            if (ImGui::BeginPopupContextWindow("mini menu")) {
                if (ImGui::MenuItem("Open statistics", nullptr, showMain)) showMain = !showMain;
                if (ImGui::MenuItem("Lock in place", nullptr, lockMini)) { lockMini = !lockMini; saveSettings(); }
                if (ImGui::MenuItem("Hide")) { showMini = false; saveSettings(); }
                ImGui::EndPopup();
            }
        }
        ImGui::End();
    }
    if (!showMain) return;
    ImGui::SetNextWindowSize(ImVec2(560, 520), ImGuiCond_FirstUseEver);
    if (ImGui::Begin(WINDOW, &showMain)) {
        int sel = 1;
        for (int i = 0; i < 5; ++i)
            if (REFRESH[i] == refreshSec) sel = i;
        const char* names[] = {"0.1 s", "0.25 s", "0.5 s", "1 s", "2 s"};
        ImGui::SetNextItemWidth(90);
        if (ImGui::Combo("live refresh", &sel, names, 5)) {
            refreshSec = REFRESH[sel];
            saveSettings();
        }
        ImGui::SameLine();
        if (ImGui::Checkbox("small display", &showMini)) saveSettings();
        if (!companion && !charNames.empty()) {
            ImGui::SameLine();
            ImGui::SetNextItemWidth(200);
            if (ImGui::BeginCombo("##who", who.empty() ? "All characters" : who.c_str())) {
                if (ImGui::Selectable("All characters", who.empty())) who.clear();
                for (auto& n : charNames)
                    if (ImGui::Selectable(n.c_str(), n == who)) who = n;
                ImGui::EndCombo();
            }
        }
        bool bar = false;
        EnterCriticalSection(&uiLock);
        if (tabs.empty()) {
            ImGui::TextWrapped("No data yet, move around a little.");
        } else if ((bar = ImGui::BeginTabBar("tabs"))) {
            for (size_t t = 0; t < tabs.size(); ++t) {
                if (ImGui::BeginTabItem(tabs[t].name.c_str())) {
                    ImGui::BeginChild("scroll");
                    for (size_t i = 0; i < tabs[t].blocks.size(); ++i) drawBlock(tabs[t].blocks[i], (int)i);
                    if (tabs[t].name == "How it works") {
                        ImGui::Spacing();
                        ImGui::TextColored(DIM, "A number looks wrong or something broke?");
                        if (ImGui::Button("Report a bug")) reportBug();
                    }
                    ImGui::EndChild();
                    ImGui::EndTabItem();
                }
            }
            ImGui::EndTabBar();
        }
        if (!tabs.empty() && !bar) {                // fallback: plain buttons and a scroll area
            for (size_t t = 0; t < tabs.size(); ++t) {
                if (t) ImGui::SameLine();
                if (ImGui::Button(tabs[t].name.c_str())) fallbackTab = (int)t;
            }
            if (fallbackTab >= (int)tabs.size()) fallbackTab = 0;
            ImGui::Separator();
            for (size_t i = 0; i < tabs[fallbackTab].blocks.size(); ++i) drawBlock(tabs[fallbackTab].blocks[i], (int)i);
        }
        if (!loggedOnce) {
            loggedOnce = true;
            char msg[160];
            snprintf(msg, sizeof msg, "big window: %d tabs, %d blocks in the first, tab bar %s, window %.0fx%.0f",
                     (int)tabs.size(), tabs.empty() ? 0 : (int)tabs[0].blocks.size(), bar ? "open" : "NOT open",
                     ImGui::GetWindowWidth(), ImGui::GetWindowHeight());
            api->Log(LOGL_INFO, "awty", msg);
        }
        LeaveCriticalSection(&uiLock);
    }
    ImGui::End();
}

void saveSettings() {
    if (FILE* f = fopen((dir + "\\settings.txt").c_str(), "wb")) {
        fprintf(f, "mini %d\nmain %d\nlock %d\nrefresh_ms %d\n", showMini ? 1 : 0, showMain ? 1 : 0, lockMini ? 1 : 0,
                (int)(refreshSec * 1000));
        fclose(f);
    }
}

void loadSettings() {
    if (FILE* f = fopen((dir + "\\settings.txt").c_str(), "rb")) {
        char key[32];
        int v;
        while (fscanf(f, "%31s %d", key, &v) == 2) {
            if (!strcmp(key, "mini")) showMini = v != 0;
            if (!strcmp(key, "main")) showMain = v != 0;
            if (!strcmp(key, "lock")) lockMini = v != 0;
            if (!strcmp(key, "refresh_ms") && v >= 50 && v <= 5000) refreshSec = v / 1000.0f;
        }
        fclose(f);
    }
}

void options() {
    ImGui::TextColored(GOLD, "Are We There Yet?");
    if (ImGui::Checkbox("Show the small live display", &showMini)) saveSettings();
    if (ImGui::Checkbox("Lock the small display in place", &lockMini)) saveSettings();
    if (ImGui::Checkbox("Show the statistics window", &showMain)) saveSettings();
    if (ImGui::Button("Report a bug")) reportBug();
    ImGui::SameLine();
    ImGui::TextColored(DIM, "opens the GitHub issues page in your browser");
    ImGui::TextColored(DIM, "Drag the small display anywhere to move it, click it to open the statistics, right-click it for more.");
    ImGui::TextColored(DIM, "Hotkeys: Alt+Shift+D window, Alt+Shift+M small display (change them in Nexus keybinds).");
    ImGui::TextColored(DIM, rt ? "RTAPI found: gliding, swimming, downed and deaths are exact."
                               : "Install RealTime API from the Nexus library for exact gliding, swimming and deaths.");
}

void onKey(const char* id, bool release) {
    if (release) return;
    if (!strcmp(id, KB_TOGGLE)) showMain = !showMain;
    if (!strcmp(id, KB_MINI)) showMini = !showMini;
    saveSettings();
}

void onAddonLoaded(void* p) {
    if (p && *(uint32_t*)p == RTAPI_SIG) rt = (RealTimeData*)api->DataLink_Get(DL_RTAPI);
}
void onAddonUnloaded(void* p) {
    if (p && *(uint32_t*)p == RTAPI_SIG) rt = nullptr;
}

// ten times a second: RTAPI's character state for the tracker, "-" when there is none
// one sample from Nexus' MumbleLink (and RTAPI's state flags)
uint32_t mlTick = 0;
double mlTickAt = 0, identAt = -9;
std::string identName;
int identProf = 0;
trk::S readMumble() {
    trk::S s;
    s.t = trk::now();
    if (!mumble) return s;
    uint32_t tick = *(uint32_t*)(mumble + 4);
    if (tick != mlTick) { mlTick = tick; mlTickAt = s.t; }
    if (s.t - mlTickAt > 1.5) return s;                      // loading screen, character select
    if (s.t - identAt > 1.0) {                               // identity JSON, once a second
        identAt = s.t;
        std::string id = trk::utf8((const wchar_t*)(mumble + 592), 256);
        try {
            auto j = trk::json::parse(id);
            identName = j.value("name", "");
            identProf = j.value("profession", 0);
        } catch (...) {}
    }
    const uint8_t* ctx = mumble + 1108;
    memcpy(s.p, mumble + 8, sizeof s.p);
    s.map = *(const uint32_t*)(ctx + 28);
    s.mapType = *(const uint32_t*)(ctx + 32);
    uint32_t ui = *(const uint32_t*)(ctx + 48);
    uint8_t m = ctx[84];
    s.mount = m <= 10 ? trk::MOUNTS[m] : "mount " + std::to_string(m);
    s.combat = (ui & 0x40) != 0;
    s.ch = identName;
    s.prof = identProf;
    RealTimeData* r = rt;
    if (r && r->GameBuild != 0) {
        s.rt = (int)r->CharacterState;
        tracker.level = r->CharacterLevel ? (int)r->CharacterLevel : 80;
    }
    return s;
}

void buildTabs() {
    EnterCriticalSection(&tracker.lock);
    std::vector<std::string> names;
    for (auto& [n, c] : tracker.st["chars"].items()) names.push_back(n);
    std::string ch = tracker.have ? tracker.prev.ch : "";
    auto nt = rpt::build(tracker.st, who, ch, tracker.state, tracker.liveSpeed, tracker.sessM, tracker.prev.map);
    LeaveCriticalSection(&tracker.lock);
    Tab how{"How it works", {}};
    how.blocks.push_back({'T', {{HOW_INTRO}}});
    for (auto& [h, t] : HOW) { how.blocks.push_back({'H', {{h}}}); how.blocks.push_back({'T', {{t}}}); }
    nt.push_back(how);
    EnterCriticalSection(&uiLock);
    tabs.swap(nt);
    charNames = names;
    LeaveCriticalSection(&uiLock);
}

DWORD WINAPI net(LPVOID) {                              // GW2 API lookups never block the sampling
    while (running) {
        tracker.background();
        for (int i = 0; i < 150 && running; ++i) Sleep(100);
    }
    return 0;
}

DWORD WINAPI writer(LPVOID) {
    std::string path = dir + "\\rt.txt", tmp = dir + "\\rt.txt.tmp";
    double lastCheck = -9, lastBuild = -9, lastSave = trk::now();
    while (running) {
        double t = trk::now();
        if (t - lastCheck > 1.0) {                       // the Linux tracker wrote ui.txt in the last 15 s?
            lastCheck = t;
            WIN32_FILE_ATTRIBUTE_DATA d;
            bool fresh = false;
            if (GetFileAttributesExA((dir + "\\ui.txt").c_str(), GetFileExInfoStandard, &d)) {
                FILETIME nowft;
                GetSystemTimeAsFileTime(&nowft);
                ULARGE_INTEGER a{}, b{};
                a.LowPart = d.ftLastWriteTime.dwLowDateTime; a.HighPart = d.ftLastWriteTime.dwHighDateTime;
                b.LowPart = nowft.dwLowDateTime; b.HighPart = nowft.dwHighDateTime;
                fresh = b.QuadPart > a.QuadPart && (b.QuadPart - a.QuadPart) / 10000000ULL < 15;
            }
            if (fresh != companion) {
                companion = fresh;
                uiStamp = FILETIME{};
                lastBuild = -9;
            }
        }
        tracker.sample(readMumble());                    // always: next to the Linux tracker this is a second count to compare
        if (!companion && t - lastBuild > 2.0) { lastBuild = t; buildTabs(); }
        if (t - lastSave > 30.0) {
            lastSave = t;
            EnterCriticalSection(&tracker.lock);
            tracker.save();
            LeaveCriticalSection(&tracker.lock);
        }
        RealTimeData* r = rt;
        char buf[96];
        if (r && r->GameBuild != 0)
            snprintf(buf, sizeof buf, "%u %u %u\n", r->CharacterState, r->GameState, r->MapID);
        else
            snprintf(buf, sizeof buf, "-\n");
        if (FILE* f = fopen(tmp.c_str(), "wb")) {
            fputs(buf, f);
            fclose(f);
            MoveFileExA(tmp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING);
        }
        Sleep(100);
    }
    return 0;
}

void noTexture(const char*, Texture_t*) {}

void load(AddonAPI_t* a) {
    api = a;
    ImGui::SetCurrentContext((ImGuiContext*)api->ImguiContext);
    ImGui::SetAllocatorFunctions((void* (*)(size_t, void*))api->ImguiMalloc, (void (*)(void*, void*))api->ImguiFree);
    dir = api->Paths_GetAddonDirectory("awty");
    CreateDirectoryA(dir.c_str(), nullptr);
    CreateDirectoryA((dir + "\\cache").c_str(), nullptr);
    InitializeCriticalSection(&uiLock);
    trk::cacheDir = dir + "\\cache";
    tracker.init(dir + "\\stats.json");
    mumble = (uint8_t*)api->DataLink_Get(DL_MUMBLE_LINK);
    loadSettings();
    nexus = (NexusLinkData_t*)api->DataLink_Get(DL_NEXUS_LINK);
    rt = (RealTimeData*)api->DataLink_Get(DL_RTAPI);
    api->Events_Subscribe(EV_ADDON_LOADED, onAddonLoaded);
    api->Events_Subscribe(EV_ADDON_UNLOADED, onAddonUnloaded);
    api->GUI_Register(RT_Render, render);
    api->GUI_Register(RT_OptionsRender, options);
    api->GUI_RegisterCloseOnEscape(WINDOW, &showMain);
    api->InputBinds_RegisterWithString(KB_TOGGLE, onKey, "ALT+SHIFT+D");
    api->InputBinds_RegisterWithString(KB_MINI, onKey, "ALT+SHIFT+M");
    api->Textures_LoadFromMemory("TEX_AWTY_ICON", (void*)ICON_PNG, sizeof ICON_PNG, noTexture);
    api->Textures_LoadFromMemory("TEX_AWTY_ICON_HOVER", (void*)ICON_HOVER_PNG, sizeof ICON_HOVER_PNG, noTexture);
    api->QuickAccess_Add("QA_AWTY", "TEX_AWTY_ICON", "TEX_AWTY_ICON_HOVER", KB_TOGGLE, "Are We There Yet?");
    running = true;
    thread = CreateThread(nullptr, 0, writer, nullptr, 0, nullptr);
    netThread = CreateThread(nullptr, 0, net, nullptr, 0, nullptr);
    api->Log(LOGL_INFO, "awty", rt ? "loaded, RTAPI found" : "loaded, RTAPI not loaded (yet)");
}

void unload() {
    running = false;
    if (thread) {
        WaitForSingleObject(thread, 2000);
        CloseHandle(thread);
        thread = nullptr;
    }
    if (netThread) {
        WaitForSingleObject(netThread, 20000);
        CloseHandle(netThread);
        netThread = nullptr;
    }
    EnterCriticalSection(&tracker.lock);
    tracker.save();
    LeaveCriticalSection(&tracker.lock);
    api->QuickAccess_Remove("QA_AWTY");
    api->InputBinds_Deregister(KB_TOGGLE);
    api->InputBinds_Deregister(KB_MINI);
    api->GUI_DeregisterCloseOnEscape(WINDOW);
    api->GUI_Deregister(options);
    api->GUI_Deregister(render);
    api->Events_Unsubscribe(EV_ADDON_LOADED, onAddonLoaded);
    api->Events_Unsubscribe(EV_ADDON_UNLOADED, onAddonUnloaded);
    DeleteFileA((dir + "\\rt.txt").c_str());       // no stale states for the tracker
    saveSettings();
    rt = nullptr;
    nexus = nullptr;
    api = nullptr;
}

AddonDefinition_t def{};

}  // namespace

extern "C" __declspec(dllexport) AddonDefinition_t* GetAddonDef() {
    def.Signature = 0x5D1A7C42;          // random, not a library addon
    def.APIVersion = NEXUS_API_VERSION;
    def.Name = "Are We There Yet?";
    def.Version = {0, 10, 2, 0};
    def.Author = "flo-coast";
    def.Description = "How far you move: mounts, gliding, swimming, waypoints, movement skills, falls, days. "
                      "RealTime API makes gliding, swimming and deaths exact.";
    def.Load = load;
    def.Unload = unload;
    def.Flags = AF_None;
    def.Provider = UP_GitHub;
    def.UpdateLink = "https://github.com/flo-coast/are-we-there-yet";
    return &def;
}
