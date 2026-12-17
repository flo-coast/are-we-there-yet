#!/bin/bash
# Installs gw2-distance for this user. The tracker always; then, your choice:
#   the in-game window (a Nexus addon, needs Nexus in your GW2 folder) and the desktop app.
#   ./install.sh                 asks
#   ./install.sh --nexus --app   both, no questions (--no-nexus / --no-app to skip one)
set -e
cd "$(dirname "$0")"
NEXUS=ask APP=ask
for a in "$@"; do
    case $a in
        --nexus) NEXUS=yes ;; --no-nexus) NEXUS=no ;;
        --app) APP=yes ;; --no-app) APP=no ;;
    esac
done
ask() {   # ask "question" -> 0 for yes
    [ -t 0 ] || return 0
    read -r -p "$1 [Y/n] " r
    [ -z "$r" ] || [ "${r,,}" = y ] || [ "${r,,}" = yes ]
}

LIB=~/.local/lib/gw2-distance
install -Dm644 gw2distance.py $LIB/gw2distance.py
install -Dm644 ui_export.py $LIB/ui_export.py
mkdir -p ~/.local/bin
printf '#!/bin/sh\nexec python3 -I %s/gw2distance.py "$@"\n' "$LIB" > ~/.local/bin/gw2-distance
chmod +x ~/.local/bin/gw2-distance
install -Dm644 gw2-distance.service ~/.config/systemd/user/gw2-distance.service
systemctl --user daemon-reload
systemctl --user enable gw2-distance.service
systemctl --user restart gw2-distance.service
echo "tracker installed and running (gw2-distance for the stats in the terminal)"

[ "$NEXUS" = ask ] && { ask "Install the in-game window (Nexus addon)?" && NEXUS=yes || NEXUS=no; }
if [ "$NEXUS" = yes ]; then
    G=$(python3 -I -c "import sys; sys.path.insert(0, '$LIB'); import gw2distance as g; print(g.game_dir() or '')")
    if [ -z "$G" ] || [ ! -d "$G/addons/Nexus" ]; then
        echo "no Nexus found in your GW2 folder (${G:-not found}), skipping the in-game window"
        echo "  install Nexus from raidcore.gg, or set game_dir in ~/.config/gw2-distance/config.toml"
    else
        [ -f nexus/gw2_distance.dll ] || nexus/build.sh
        mkdir -p "$G/addons/gw2-distance"
        install -m644 nexus/icon.png nexus/icon_hover.png "$G/addons/gw2-distance/"
        install -m644 nexus/gw2_distance.dll "$G/addons/gw2_distance.dll.new"
        sleep 1    # Nexus under Wine notices a rename, not a file written from Linux
        mv -f "$G/addons/gw2_distance.dll.new" "$G/addons/gw2_distance.dll"
        echo "in-game window installed: enable GW2 Distance in Nexus (Ctrl+O), then Alt+Shift+D"
        echo "  for exact gliding, swimming and deaths also install RealTime API from the Nexus library"
    fi
fi

[ "$APP" = ask ] && { ask "Install the desktop app?" && APP=yes || APP=no; }
if [ "$APP" = yes ]; then
    install -Dm755 gw2-distance-app $LIB/gw2-distance-app
    ln -sf $LIB/gw2-distance-app ~/.local/bin/gw2-distance-app
    install -Dm644 nexus/icon.png ~/.local/share/icons/hicolor/128x128/apps/gw2-distance.png
    install -Dm644 gw2-distance.desktop ~/.local/share/applications/gw2-distance.desktop
    echo "desktop app installed: GW2 Distance in the app menu, or gw2-distance-app"
fi
