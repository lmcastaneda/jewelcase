#!/usr/bin/env bash
# Launch the AppImage headless on each major distro and report. Each container gets only the base
# graphics and font libraries that a desktop install of that distro already has.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
APP="$ROOT/dist/Jewelcase-x86_64.AppImage"
[ -f "$APP" ] || { echo "Build it first: packaging/build-appimage.sh"; exit 2; }

DEB='export DEBIAN_FRONTEND=noninteractive; apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends libgl1 libegl1 libfontconfig1 libxkbcommon0 libdbus-1-3 libglib2.0-0 ca-certificates >/dev/null 2>&1'
RPM='dnf install -y -q mesa-libGL mesa-libEGL fontconfig libxkbcommon dbus-libs glib2 >/dev/null 2>&1'
ARCH='pacman -Sy --noconfirm --needed libglvnd fontconfig libxkbcommon dbus glib2 >/dev/null 2>&1'
SUSE='zypper -n -q install Mesa-libGL1 Mesa-libEGL1 fontconfig libxkbcommon0 libdbus-1-3 libglib-2_0-0 >/dev/null 2>&1'

TARGETS=(
  "docker.io/library/ubuntu:22.04|$DEB"
  "docker.io/library/ubuntu:24.04|$DEB"
  "docker.io/library/debian:12|$DEB"
  "docker.io/library/debian:13|$DEB"
  "docker.io/library/fedora:latest|$RPM"
  "docker.io/library/archlinux:latest|$ARCH"
  "docker.io/opensuse/leap:15.6|$SUSE"
  "docker.io/opensuse/tumbleweed:latest|$SUSE"
)
[ $# -gt 0 ] && TARGETS=("$@")

T=${JEWELCASE_CHECK_TIMEOUT:-420}
log=$(mktemp)
name=
run=
# However the script ends, the container of the moment and the log go with it.
cleanup() {
  [ -n "$run" ] && kill "$run" 2>/dev/null
  [ -n "$name" ] && podman rm -f --time 0 --ignore "$name" >/dev/null 2>&1
  rm -f "$log"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail=0
printf '%-40s %-8s %s\n' "distro" "result" "detail"
for i in "${!TARGETS[@]}"; do
  target=${TARGETS[$i]}
  image=${target%%|*}
  setup=${target#*|}
  name="jewelcase-check-$$-$i"
  # The loader check (packaging/loader-check.sh) sees what the offscreen selftest cannot: a bundled
  # library older than one of the distro's own libraries asks for.
  # The output goes to a file, not a pipe: a container that outlives podman run would hold a pipe open,
  # and the script with it. It runs in the background so that Ctrl-C is acted on at once: bash runs a
  # trap only after the foreground command ends, but wait returns as soon as a signal arrives.
  timeout -k 10 "$T" podman run --rm --name "$name" --security-opt label=disable \
      -v "$ROOT/dist":/app:ro -v "$ROOT/packaging":/pkg:ro "$image" sh -c "
      $setup
      glibc=\$(ldd --version 2>&1 | head -1 | grep -o '[0-9.]*\$')
      cd /tmp && QT_QPA_PLATFORM=offscreen /app/Jewelcase-x86_64.AppImage --appimage-extract-and-run --demo gui --selftest 2>&1 | tail -5
      cd /tmp && /app/Jewelcase-x86_64.AppImage --appimage-extract >/dev/null && sh /pkg/loader-check.sh /tmp/squashfs-root 2>&1
      echo \"glibc \$glibc\"" >"$log" 2>&1 &
  run=$!
  wait "$run"
  status=$?
  run=
  # timeout stops podman run, not the container: sh is its PID 1 and ignores TERM. Remove it before
  # the next one starts, without the usual ten seconds of grace it would only spend ignoring TERM.
  podman rm -f --time 0 --ignore "$name" >/dev/null 2>&1
  name=
  out=$(cat "$log")
  if echo "$out" | grep -q '^selftest ok' && echo "$out" | grep -q '^loader check ok'; then
    result=pass
  else
    result=FAIL
    fail=1
  fi
  detail=$(echo "$out" | grep -E '^(https|glibc|games|pictures|loader check)' | tr '\n' ' ')
  [ "$result" = FAIL ] && detail=$(echo "$out" | tail -3 | tr '\n' ' ' | cut -c1-200)
  [ "$result" = FAIL ] && echo "$out" | grep -q "version \`.*' not found" \
    && detail=$(echo "$out" | grep -m1 "version \`.*' not found" | cut -c1-300)
  [ "$result" = FAIL ] && [ -z "$out" ] && detail="no output: the container did not finish in time (package mirror?)"
  if [ "$status" -eq 124 ] || [ "$status" -eq 137 ]; then
    result=FAIL
    fail=1
    detail="did not finish in $T s (package mirror?)"
  fi
  printf '%-40s %-8s %s\n' "${image#docker.io/}" "$result" "$detail"
done
exit $fail
