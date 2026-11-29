#!/bin/sh
# loader-check.sh <unpacked bundle dir>: ask the host's loader about every program and library in the
# bundle, with the bundle's libraries first on the path as when the app runs. Fails when a host library
# asks a bundled one for a version it lacks ("version `LIBSYSTEMD_251' not found"): the bundled one is
# older than that host expects. A library missing altogether, or one without version information, is
# counted as a warning only. POSIX sh, so it runs under dash, bash and busybox alike.
set -u
[ $# -eq 1 ] || { echo "usage: loader-check.sh <unpacked bundle dir>" >&2; exit 2; }
app=$1/usr/bin/jewelcase
lib=$app/_internal
[ -d "$lib" ] || { echo "loader check: no bundle at $app" >&2; exit 2; }
for tool in od ldd mktemp sed tr; do
    command -v "$tool" >/dev/null || { echo "loader check: $tool is not installed" >&2; exit 2; }
done

# walk DIR: print every regular file under DIR. A subshell per folder keeps each loop's variable its
# own; symbolic links are left out (what they point to is listed where it lives). No find: openSUSE
# Tumbleweed's base image has none.
walk() (
    for entry in "$1"/* "$1"/.[!.]*; do
        if [ -L "$entry" ]; then continue
        elif [ -d "$entry" ]; then walk "$entry"
        elif [ -f "$entry" ]; then echo "$entry"
        fi
    done
)

list=$(mktemp)
out=$(mktemp)
trap 'rm -f "$list" "$out"' EXIT
walk "$app" > "$list"

files=0 errors=0 warnings=0
while IFS= read -r f; do
    [ "$(od -An -tx1 -N4 "$f" | tr -d ' \n')" = 7f454c46 ] || continue  # not an ELF file
    files=$((files + 1))
    LD_LIBRARY_PATH=$lib ldd "$f" 2>&1 | sed 's/^[[:space:]]*//' > "$out"
    while IFS= read -r line; do
        case $line in
            "$f: "*) ;;  # ldd already names the file
            *) line="$f: $line" ;;
        esac
        case $line in
            *"version \`"*"' not found"*) echo "$line"; errors=$((errors + 1)) ;;
            *"=> not found"* | *"no version information available"*) warnings=$((warnings + 1)) ;;
        esac
    done < "$out"
done < "$list"

if [ "$errors" -gt 0 ]; then
    echo "loader check failed: $errors version errors in $files files, $warnings warnings"
    exit 1
fi
echo "loader check ok: $files files, $warnings warnings"
