#!/bin/bash
# Installs awty for this user. The tracker always; then, your choice:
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

LIB=~/.local/lib/awty

# from the days it was called gw2-distance: move the data, drop the old service and files
if systemctl --user cat gw2-distance.service >/dev/null 2>&1; then
    systemctl --user disable --now gw2-distance.service 2>/dev/null || true
    rm -f ~/.config/systemd/user/gw2-distance.service
fi
for d in ~/.local/share ~/.config ~/.cache; do
    [ -d "$d/gw2-distance" ] && [ ! -e "$d/awty" ] && mv "$d/gw2-distance" "$d/awty"
done
rm -rf ~/.local/lib/gw2-distance ~/.local/bin/gw2-distance ~/.local/bin/gw2-distance-app \
    ~/.local/share/applications/gw2-distance.desktop ~/.local/share/icons/hicolor/128x128/apps/gw2-distance.png
install -Dm644 awty.py $LIB/awty.py
install -Dm644 ui_export.py $LIB/ui_export.py
mkdir -p ~/.local/bin
printf '#!/bin/sh\nexec python3 -I %s/awty.py "$@"\n' "$LIB" > ~/.local/bin/awty
chmod +x ~/.local/bin/awty
ln -sf ~/.local/bin/awty ~/.local/bin/are-we-there-yet
install -Dm644 awty.service ~/.config/systemd/user/awty.service
systemctl --user daemon-reload
systemctl --user enable awty.service
systemctl --user restart awty.service
echo "tracker installed and running (awty for the stats in the terminal)"

[ "$NEXUS" = ask ] && { ask "Install the in-game window (Nexus addon)?" && NEXUS=yes || NEXUS=no; }
if [ "$NEXUS" = yes ]; then
    G=$(python3 -I -c "import sys; sys.path.insert(0, '$LIB'); import awty as g; print(g.game_dir() or '')")
    if [ -z "$G" ] || [ ! -d "$G/addons/Nexus" ]; then
        echo "no Nexus found in your GW2 folder (${G:-not found}), skipping the in-game window"
        echo "  install Nexus from raidcore.gg, or set game_dir in ~/.config/awty/config.toml"
    else
        if [ ! -f nexus/awty.dll ]; then
            if command -v x86_64-w64-mingw32-g++ >/dev/null; then
                nexus/build.sh
            else                       # no MinGW: the DLL from the latest release
                curl -fsSL -o nexus/awty.dll \
                    https://github.com/flo-coast/are-we-there-yet/releases/latest/download/awty.dll ||
                    curl -fsSL -o nexus/awty.dll "$(curl -fsSL https://api.github.com/repos/flo-coast/are-we-there-yet/releases |
                        grep -o 'https://[^"]*awty.dll' | head -1)"
            fi
        fi
        if [ -e "$G/addons/gw2_distance.dll" ]; then      # the old name
            rm -f "$G/addons/gw2_distance.dll"
            [ -d "$G/addons/gw2-distance" ] && [ ! -e "$G/addons/awty" ] && mv "$G/addons/gw2-distance" "$G/addons/awty"
            rm -rf "$G/addons/gw2-distance"
        fi
        mkdir -p "$G/addons/awty"
        install -m644 nexus/icon.png nexus/icon_hover.png "$G/addons/awty/"
        install -m644 nexus/awty.dll "$G/addons/awty.dll.new"
        sleep 1    # Nexus under Wine notices a rename, not a file written from Linux
        mv -f "$G/addons/awty.dll.new" "$G/addons/awty.dll"
        echo "in-game window installed: load Are We There Yet? in Nexus (Ctrl+O, Addons), then Alt+Shift+D"
        echo "  for exact gliding, swimming and deaths also install RealTime API from the Nexus library"
    fi
fi

[ "$APP" = ask ] && { ask "Install the desktop app?" && APP=yes || APP=no; }
if [ "$APP" = yes ]; then
    install -Dm755 awty-app $LIB/awty-app
    ln -sf $LIB/awty-app ~/.local/bin/awty-app
    install -Dm644 nexus/icon.png ~/.local/share/icons/hicolor/128x128/apps/awty.png
    install -Dm644 awty.desktop ~/.local/share/applications/awty.desktop
    echo "desktop app installed: Are We There Yet? in the app menu, or awty-app"
fi
