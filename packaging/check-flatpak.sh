#!/usr/bin/env bash
# Check dist/Jewelcase.flatpak (or the bundle given as the first argument) without installing it for you.
# The bundle goes into a throwaway Flatpak user installation under .flatpak-build/check, with HOME
# pointed there too, so nothing lands in your menus, ~/.local/share/flatpak or ~/.var/app. The app then
# runs headless on demo data, against the real Platform runtime and with its real permissions.
# Prints one line per check and exits non-zero at the first one that fails.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
APP_ID=dev.luismcastaneda.Jewelcase
BUNDLE=${1:-$ROOT/dist/Jewelcase.flatpak}
CHECK="$ROOT/.flatpak-build/check"

pass() { echo "pass  $*"; }
fail() { echo "FAIL  $*"; exit 1; }

[ -f "$BUNDLE" ] || fail "bundle: $BUNDLE does not exist (build it with packaging/build-flatpak.sh)"
pass "bundle: $BUNDLE ($(du -h "$BUNDLE" | cut -f1))"
command -v flatpak >/dev/null || fail "flatpak: not installed"
pass "flatpak: $(flatpak --version)"

# The throwaway installation and home. The XDG_* variables would otherwise lead back to the real home.
rm -rf "$CHECK"
mkdir -p "$CHECK/home"
trap 'rm -rf "$CHECK"' EXIT
export FLATPAK_USER_DIR="$CHECK/flatpak"
export HOME="$CHECK/home"
unset XDG_DATA_HOME XDG_CONFIG_HOME XDG_CACHE_HOME XDG_STATE_HOME

out=$(flatpak install --user --noninteractive -y --bundle "$BUNDLE" 2>&1) \
  || fail "install: $(echo "$out" | tail -1)"
flatpak info --user "$APP_ID" >/dev/null 2>&1 || fail "install: $APP_ID is not in the throwaway installation"
pass "install: $APP_ID into $FLATPAK_USER_DIR"

# The desktop file, icon and metainfo must carry the app id exactly, or menus and stores miss them.
files="$(flatpak info --user --show-location "$APP_ID")/files/share"
for f in "applications/$APP_ID.desktop" "icons/hicolor/scalable/apps/$APP_ID.svg" "metainfo/$APP_ID.metainfo.xml"; do
  [ -f "$files/$f" ] || fail "files: $f is missing from the app"
done
[ -f "$FLATPAK_USER_DIR/exports/share/applications/$APP_ID.desktop" ] || fail "files: the desktop file was not exported"
pass "files: desktop file, icon and metainfo named $APP_ID, desktop file exported"

out=$(timeout 300 flatpak run --env=QT_QPA_PLATFORM=offscreen "$APP_ID" --demo gui --selftest 2>&1)
status=$?
echo "$out" | grep -q '^selftest ok' \
  || fail "selftest: exit $status, $(echo "$out" | tail -3 | tr '\n' ' ' | cut -c1-300)"
pass "selftest: $(echo "$out" | grep '^selftest ok')"

# 7-Zip is built into the app (packaging/flatpak/7zip.json). --command looks 7zz up on the sandbox's PATH.
# It packs, lists and unpacks a made-up file of random bytes, and must list Rar among its formats.
sevenzip() { flatpak run --command=7zz "$APP_ID" "$@"; }
work="$HOME/7zz"
mkdir -p "$work/out"
head -c 65536 /dev/urandom > "$work/made-up.bin"
out=$(sevenzip i 2>&1) || fail "7zz: not found on the PATH inside the sandbox: $(echo "$out" | tail -1)"
pass "7zz: $(echo "$out" | grep -m1 '^7-Zip')"
echo "$out" | sed -n '/^Formats:/,/^$/p' | grep -qw Rar || fail "7zz: Rar is not among the formats 7zz i lists"
pass "7zz: Rar is among its formats"
out=$(sevenzip a -bd "$work/made-up.7z" "$work/made-up.bin" 2>&1) || fail "7zz: packing failed: $(echo "$out" | tail -1)"
out=$(sevenzip l -ba "$work/made-up.7z" 2>&1) && echo "$out" | grep -q 'made-up\.bin$' \
  || fail "7zz: the archive does not list made-up.bin: $(echo "$out" | tail -1)"
out=$(sevenzip x -bd -o"$work/out" "$work/made-up.7z" 2>&1) || fail "7zz: unpacking failed: $(echo "$out" | tail -1)"
cmp -s "$work/made-up.bin" "$work/out/made-up.bin" || fail "7zz: the unpacked file differs from the one packed"
pass "7zz: packed, listed and unpacked a made-up file, same bytes back"

# chdman is built into the app too (packaging/flatpak/chdman.json). The app makes DVD images into CHDs
# with createdvd, checks them with verify and reads game IDs back with extractdvd: those three run here
# on a made-up image of random bytes, whole 2048-byte sectors, and the bytes must come back the same.
chdman() { flatpak run --command=chdman "$APP_ID" "$@"; }
work="$HOME/chdman"
mkdir -p "$work"
head -c 1048576 /dev/urandom > "$work/made-up.iso"
out=$(chdman help 2>&1)
echo "$out" | grep -q 'createdvd' || fail "chdman: not found on the PATH inside the sandbox: $(echo "$out" | tail -1)"
pass "chdman: $(echo "$out" | grep -m1 -i 'chd')"
out=$(chdman createdvd -i "$work/made-up.iso" -o "$work/made-up.chd" 2>&1) \
  || fail "chdman: createdvd failed: $(echo "$out" | tail -1)"
out=$(chdman verify -i "$work/made-up.chd" 2>&1) || fail "chdman: verify failed: $(echo "$out" | tail -1)"
out=$(chdman extractdvd -i "$work/made-up.chd" -o "$work/out.iso" 2>&1) \
  || fail "chdman: extractdvd failed: $(echo "$out" | tail -1)"
cmp -s "$work/made-up.iso" "$work/out.iso" || fail "chdman: the extracted image differs from made-up.iso"
pass "chdman: made a CHD of a made-up image with createdvd, verify passed, extractdvd gave the same bytes back"
