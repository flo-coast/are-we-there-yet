# Are We There Yet?

A distance tracker for Guild Wars 2 on Linux. It counts how far your characters move, on foot, on every mount, gliding and swimming, and keeps a whole pile of statistics around that. There's an in-game window for Nexus and a desktop app, both showing the same numbers.

> **Beta.** It works on my machine and has been tested in game, but the detection of some things is still being tuned. Expect numbers to shift a bit between versions.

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

A small tracker runs as a user service and reads MumbleLink, the interface GW2 offers to overlays. It never touches the game itself. Gliding and swimming are read from how you move. If you have the [RealTime API](https://github.com/gwdevcommunity/GW2-RealTime-API-Releases) addon in Nexus, the in-game window passes the exact states on instead, and downs and deaths get counted as well.

The in-game window is a [Nexus](https://raidcore.gg/nexus) addon. It only shows what the tracker writes and doesn't track anything on its own.

## Install

```
git clone https://github.com/flo-coast/are-we-there-yet
cd are-we-there-yet
./install.sh
```

The installer sets up the tracker and then asks whether you want the in-game window, the desktop app or both. The in-game window needs Nexus in your GW2 folder. The DLL gets built if you have MinGW (`mingw-w64-gcc` on Arch), otherwise it comes from the latest release.

In game, open Nexus with Ctrl+O, load Are We There Yet? under Addons, and press Alt+Shift+D for the big window. The small live display can be dragged anywhere, a click opens the big window.

The waypoint costs and the lifetime estimate use a GW2 API key with the `characters` permission. Put it in `~/.config/awty/config.toml` as `api_key = "..."`.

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

- Linux with Proton only for now, since the tracker reads the game's MumbleLink straight from the Wine process
- Nothing is uploaded anywhere. All data stays in `~/.local/share/awty`
- If a lake sits above sea level, stand at its waterline and run `awty water here 300`, so swimming there gets counted
- Gliding and swimming without RealTime API are guesses from movement. They hold up well in testing but a perfectly steady slope can still fool it now and then
- Waypoint costs follow the formula the community worked out on the GW2 wiki, without guild discounts

## Why

I wanted to know how many kilometres my characters have actually walked across Tyria, and whether the skyscale really saves me time over the griffon. One number led to the next.

## License

GPL-3.0. Dear ImGui 1.80 in `nexus/imgui` is MIT licensed, the Nexus and RealTime API headers belong to their authors.
