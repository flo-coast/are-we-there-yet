#!/bin/bash
# Builds gw2_distance.dll with MinGW-w64 (Arch: sudo pacman -S mingw-w64-gcc). ImGui 1.80 is compiled in,
# matching the version Nexus uses; the addon runs on Nexus' own ImGui context.
set -e
cd "$(dirname "$0")"
x86_64-w64-mingw32-g++ -std=c++17 -O2 -shared -static -static-libgcc -static-libstdc++ -s \
    -Wall -Wno-unknown-pragmas -Wno-class-memaccess -DIMGUI_DISABLE_OBSOLETE_FUNCTIONS -o gw2_distance.dll \
    gw2_distance.cpp imgui/imgui.cpp imgui/imgui_draw.cpp imgui/imgui_widgets.cpp imgui/imgui_tables.cpp
echo "built $(pwd)/gw2_distance.dll"
