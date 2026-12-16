#!/bin/sh
# Builds GemcliHelper.app into ~/Applications. Rebuilding resets its Accessibility permission.
set -eu
src=$(cd "$(dirname "$0")" && pwd)
app="$HOME/Applications/GemcliHelper.app"
mkdir -p "$app/Contents/MacOS"
cp "$src/Info.plist" "$app/Contents/Info.plist"
swiftc -O "$src/main.swift" -o "$app/Contents/MacOS/GemcliHelper"
codesign --force --sign - "$app"
echo "$app"
