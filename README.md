# Are We There Yet?

A distance tracker for Guild Wars 2. It counts how far your characters move, on foot, on every mount, gliding and swimming, and keeps a whole pile of statistics around that. It's a Nexus addon that works on its own, on Windows and on Linux. On Linux there's also a tracker service with a desktop app and heatmaps.

![The desktop app](docs/app-travel.png)

## What it tracks

- Distance per character and in total, split by mount, gliding, swimming and on foot, by game mode and by map
- Average and top speed per mount, in and out of combat, and how often speed boosts like swiftness or superspeed were up
- Mount-ups, ride times, mount swaps in the saddle, jumps off a mount in mid-air, jumps on foot and per mount
- Waypoints used, the distance between them, the estimated cost and the loading times
- Every other way you travel too, like map portals, the home instance, passes, portal scrolls and tomes, with where they took you
- Movement skills, so blinks, dodges, leaps and dashes, how far they carried you and how many you use per minute of fighting
- Falls by height, where you landed, and deaths after a fall
- Days played, averages per day, your top days, weekdays, the time of day you play, streaks and sessions
- Records like the fastest ride, the deepest dive, the biggest fall or the longest waypoint jump
- Heatmaps of where you walked, flew, glided and swam, drawn on the official map tiles
- After a month of tracking, an estimate of how far each of your characters has moved in its whole life, based on your pace and the played time from the GW2 API

## How it works

The [Nexus](https://raidcore.gg/nexus) addon reads MumbleLink, the interface GW2 offers to addons and overlays, and counts everything right inside the game. Gliding and swimming are read from how you move. If you have the [RealTime API](https://github.com/gwdevcommunity/GW2-RealTime-API-Releases) addon in Nexus too, they come straight from the game, and downs and deaths get counted as well.

On Linux you can also run the tracker as a user service. It reads the same MumbleLink from outside the game and feeds the desktop app, the heatmaps and the lifetime estimate. While it runs, the addon shows its numbers and keeps its own count in the background, in its own file, so nothing gets counted twice.

## How it's measured

**Distance.** Your position comes from MumbleLink ten times a second and the path between the points is added up. On foot and on ground mounts only the distance across the ground counts, so jumping on the spot or falling adds nothing. Flying, gliding and swimming count height too. Jumps faster than 130 m/s are teleports and don't count, neither does anything during a loading screen.

**Mounts.** MumbleLink says which mount you're on. A mount-up is a change from none to a mount, a swap one mount to another, a mid-air dismount a fall or glide that starts within 2.5 s after getting off.

**Gliding and swimming.** With RealTime API in Nexus these come straight from the game. Without it, gliding is sinking at an even 2.6 to 3.1 m/s for two seconds, the fixed rate of the glider, and swimming is being more than 0.9 m below sea level or below a lake you marked.

**Speeds.** Averages count only the time you actually move. Top speed is the fastest full second. On foot and swimming it leaves out movement skills, falls and the first seconds after getting off a mount, so it shows how fast you really run and swim.

**Speed boosts.** Steady stretches on level ground are compared to the base run speed of 7.47 m/s (294 units/s). About +25% counts as a signet or trait, +33% as swiftness, +100% as superspeed, slower as slowed. Swimming is shown in 10% steps above the base.

**Waypoints.** A loading screen or a jump of more than 25 m that lands within 20 m of a waypoint from the GW2 API. The distance is the straight line from where you stood. The cost uses the community formula from the GW2 wiki (level and distance), WvW and PvP are free. The addon gets your level from RealTime API, the Linux tracker from the GW2 API, and without either it assumes level 80. Loading time is how long MumbleLink stopped updating.

**Other travel.** Landing in your home instance, a map change that puts you within 150 m of where you were or at the map's edge (map portal), a map of the type instance, and everything else that changes the map is a pass, portal scroll or tome.

**Movement skills.** GW2 doesn't say which skill you used. A blink is an instant jump of 4 to 45 m without a loading screen. A dodge, leap or dash is 0.15 to 1.5 s clearly faster than your speed of the two seconds before. Under 9.5 m counts as dodge-sized.

**Jumps.** A rise of 0.6 to 3.5 m on foot, up to 40 m on a mount, that comes back down. Air time runs from take-off to landing.

**Falls and deaths.** A fall starts when you drop faster than 6 m/s on foot and is measured from where the drop began to where you land. With RealTime API, downs and deaths are exact. Without it, a death after a fall means you landed, never moved again and respawned on the same map.

**Days and sessions.** Play time counts while a character is in a map. A session ends after three minutes away from the game.

**Lifetime estimate.** After 30 days, your tracked pace per hour played times the played time the GW2 API reports for each character.

The same text is in the How it works tab in game and in the app.

## Install

### Just the addon, Windows or Linux

Get `awty.dll` from the [latest release](https://github.com/flo-coast/are-we-there-yet/releases), put it in the `addons` folder of your GW2 install, open Nexus with Ctrl+O and load Are We There Yet? under Addons. Alt+Shift+D opens the big window, Alt+Shift+M shows or hides the small live display, so does the checkbox at the top of the big window. The small display can be dragged anywhere, a click opens the big window, a right-click lets you lock or hide it. Nexus keeps the addon up to date from the releases here.

### On Linux with the tracker and the desktop app

```
git clone https://github.com/flo-coast/are-we-there-yet
cd are-we-there-yet
./install.sh
```

The installer sets up the tracker and then asks whether you want the in-game window, the desktop app or both. The in-game window needs Nexus in your GW2 folder. The DLL gets built if you have MinGW (`mingw-w64-gcc` on Arch), otherwise it comes from the latest release.

The Linux tracker can use a GW2 API key with the `characters` permission. Put it in `~/.config/awty/config.toml` as `api_key = "..."`. It's needed for the lifetime estimate, and it gives the waypoint costs your real level instead of 80. The addon doesn't need a key.

## In the terminal

```
awty            overview
awty mounts     mount-ups, rides, jumps
awty travel     waypoints, portals, loading screens
awty skills     movement skills
awty falls      falls and deaths
awty days       days, weekdays, time of day, sessions
awty records    the best of everything
awty heatmap    a heatmap of the current map, --open shows it
awty probe      live view of the glide and swim detection
```

## Good to know

- The addon on its own has no heatmaps and no lifetime estimate yet, those come with the Linux tracker
- Found a bug or a number that looks wrong? [Open an issue](https://github.com/flo-coast/are-we-there-yet/issues/new/choose), or use Report a bug in the addon's options or under How it works
- Nothing is uploaded anywhere. The addon keeps its data in `addons/awty/stats.json`, the Linux tracker in `~/.local/share/awty`
- If a lake sits above sea level, stand at its waterline and run `awty water here 300`, so swimming there gets counted
- Gliding and swimming without RealTime API are guesses from movement. They hold up well in testing but a perfectly steady slope can still fool it now and then
- Waypoint costs follow the formula the community worked out on the GW2 wiki, without guild discounts. In testing they came out a few copper low

## Why

I wanted to know how many kilometres my characters have actually walked across Tyria. One number led to the next.

## License

GPL-3.0. Dear ImGui 1.80 in `nexus/imgui` and nlohmann/json in `nexus/third_party` are MIT licensed, the Nexus and RealTime API headers belong to their authors.
