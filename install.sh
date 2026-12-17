#!/bin/sh
# installs to ~/.local, starts the collector as a user service
set -e
cd "$(dirname "$0")"
install -Dm644 gw2distance.py ~/.local/lib/gw2-distance/gw2distance.py
mkdir -p ~/.local/bin
printf '#!/bin/sh\nexec python3 -I ~/.local/lib/gw2-distance/gw2distance.py "$@"\n' > ~/.local/bin/gw2-distance
chmod +x ~/.local/bin/gw2-distance
install -Dm644 gw2-distance.service ~/.config/systemd/user/gw2-distance.service
systemctl --user daemon-reload
systemctl --user enable gw2-distance.service
systemctl --user restart gw2-distance.service
echo "installed, try: gw2-distance"
