"""The AppImage build script and its checks: every tool it downloads is pinned and checked before it
runs, and the libraries it leaves to the host are checked against each distro's loader."""
import hashlib
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "packaging/inside-container.sh"


def script() -> str:
    return SCRIPT.read_text()


def fetch_function() -> str:
    """The script's fetch() function, the one place it downloads anything."""
    found = re.search(r"^fetch\(\) \{\n.*?^\}\n", script(), re.M | re.S)
    assert found, "inside-container.sh defines no fetch() function"
    return found.group(0)


def run_fetch(tmp_path: Path, source: Path, sha256: str) -> subprocess.CompletedProcess:
    """Run fetch alone on a local file, then a command that stands for running the tool."""
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail\n{fetch_function()}fetch "$1" "$2" "$3"\necho ran',
         "fetch", source.as_uri(), sha256, str(tmp_path / "tool")],
        capture_output=True, text=True)


def removed_libraries() -> set[str]:
    """The libraries the script takes out of the bundle so the host's are used."""
    found = re.search(r"^cd /tmp/dist/jewelcase/_internal\n(?:#.*\n)*rm -f ((?:.*\\\n)*.*)$", script(), re.M)
    assert found, "inside-container.sh removes no libraries from the bundle"
    return set(found.group(1).replace("\\\n", " ").split())


def test_the_build_script_is_valid_shell():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_a_download_with_the_right_checksum_gets_its_real_name(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"a tool")
    result = run_fetch(tmp_path, source, hashlib.sha256(b"a tool").hexdigest())
    assert result.returncode == 0 and result.stdout.strip() == "ran", result.stderr
    assert (tmp_path / "tool").read_bytes() == b"a tool"


def test_a_download_whose_checksum_does_not_match_stops_the_build_and_leaves_no_tool(tmp_path):
    source = tmp_path / "source"
    source.write_bytes(b"a tool")
    result = run_fetch(tmp_path, source, hashlib.sha256(b"another tool").hexdigest())
    assert result.returncode != 0 and "ran" not in result.stdout
    assert "checksum" in result.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == ["source"]


def test_every_tool_the_build_downloads_comes_from_an_exact_version_with_its_sha256_in_the_script():
    text = script()
    assert "continuous" not in text and "/latest/" not in text
    assert not re.search(r"\|\s*(ba)?sh\b", text), "a downloaded script is piped into a shell"
    outside = text.replace(fetch_function(), "")
    assert not re.search(r"\b(curl|wget) -", outside), "a download that does not go through fetch"
    calls = re.findall(r"^fetch (\S+) (\S+) (\S+)$", text, re.M)
    assert len(calls) == 2, calls  # uv and appimagetool
    pinned = dict(re.findall(r"^([A-Z0-9_]+)=(\S+)$", text, re.M))
    for url, sha, _dest in calls:
        version = re.search(r"/download/\$\{?([A-Z0-9_]+_VERSION)\}?/", url)
        assert version and re.fullmatch(r"\d+(\.\d+)+", pinned.get(version.group(1), "")), url
        assert re.fullmatch(r"[0-9a-f]{64}", pinned.get(sha.strip('"').strip("${}"), "")), sha


def test_the_build_leaves_out_the_libraries_that_only_the_hosts_glib_asks_for():
    removed = removed_libraries()
    assert "libgio-2.0.so.0" in removed  # the host's GLib, which asks for the three below
    assert {"libmount.so.1", "libblkid.so.1", "libselinux.so.1"} <= removed, removed


def test_the_build_leaves_out_libsystemd_and_libdbus_so_the_hosts_matched_pair_is_used():
    # The host's libmount asks libsystemd for versions an older bundled one lacks (LIBSYSTEMD_251).
    assert {"libsystemd.so.0", "libdbus-1.so.3"} <= removed_libraries()


def test_the_build_leaves_out_the_libraries_that_only_the_bundled_libsystemd_asked_for():
    removed = removed_libraries()
    assert {"liblzma.so.5", "liblz4.so.1", "libcap.so.2", "libgcrypt.so.20", "libgpg-error.so.0"} <= removed
    assert "libzstd.so.1" not in removed  # Qt6Core and Qt6Network ask for it too


LOADER_CHECK = ROOT / "packaging/loader-check.sh"
CHECK_DISTROS = ROOT / "packaging/check-distros.sh"
VERSION_ERROR = ("\t/b/usr/bin/jewelcase/_internal/libsystemd.so.0: version `LIBSYSTEMD_251' not found"
                 " (required by /lib64/libmount.so.1)")
HARMLESS = ["\tlinux-vdso.so.1 (0x00007ffd)",
            "\tlibQt6Core.so.6 => /b/usr/bin/jewelcase/_internal/libQt6Core.so.6 (0x00007f00)",
            "\tlibgtk-3.so.0 => not found",
            "\t/b/usr/bin/jewelcase/_internal/libpng16.so.16: no version information available"
            " (required by /lib64/libfreetype.so.6)"]


def fake_bundle(tmp_path: Path, ldd_lines: list[str]) -> tuple[Path, dict]:
    """An unpacked bundle with two ELF files and a text file, and a fake ldd that prints ldd_lines."""
    internal = tmp_path / "squashfs-root/usr/bin/jewelcase/_internal"
    (internal / "PySide6/Qt/plugins").mkdir(parents=True)
    (internal.parent / "jewelcase").write_bytes(b"\x7fELF an executable")
    (internal / "PySide6/Qt/plugins/libqgtk3.so").write_bytes(b"\x7fELF a plugin")
    (internal / "base_library.zip").write_bytes(b"PK not an ELF file")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ldd = bin_dir / "ldd"
    # It also records each file it was asked about and the library path it saw. @FILE@ stands for the
    # file asked about: the real ldd starts a version error with it.
    ldd.write_text("#!/bin/sh\n"
                   f'echo "$1 $LD_LIBRARY_PATH" >> "{tmp_path}/asked"\n'
                   "sed \"s|@FILE@|$1|g\" <<'EOF'\n" + "\n".join(ldd_lines) + "\nEOF\n")
    ldd.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    return tmp_path / "squashfs-root", env


def shells() -> list[str]:
    return ["sh"] + (["dash"] if shutil.which("dash") else [])


@pytest.mark.parametrize("shell", shells())
def test_the_loader_check_fails_when_a_bundled_library_is_older_than_a_host_library_asks_for(tmp_path, shell):
    bundle, env = fake_bundle(tmp_path, HARMLESS + [VERSION_ERROR])
    result = subprocess.run([shell, str(LOADER_CHECK), str(bundle)], env=env, capture_output=True, text=True)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "version `LIBSYSTEMD_251' not found (required by /lib64/libmount.so.1)" in result.stdout
    assert "libqgtk3.so" in result.stdout  # the file the line came from
    assert "loader check ok" not in result.stdout


def test_the_loader_check_names_the_file_once_when_ldd_already_starts_the_line_with_it(tmp_path):
    bundle, env = fake_bundle(tmp_path, ["\t@FILE@: " + VERSION_ERROR.strip()])
    result = subprocess.run(["sh", str(LOADER_CHECK), str(bundle)], env=env, capture_output=True, text=True)
    plugin = bundle / "usr/bin/jewelcase/_internal/PySide6/Qt/plugins/libqgtk3.so"
    assert f"{plugin}: {VERSION_ERROR.strip()}" in result.stdout.splitlines(), result.stdout
    assert f"{plugin}: {plugin}:" not in result.stdout


@pytest.mark.parametrize("shell", shells())
def test_the_loader_check_passes_on_missing_libraries_and_libraries_without_version_information(tmp_path, shell):
    bundle, env = fake_bundle(tmp_path, HARMLESS)
    result = subprocess.run([shell, str(LOADER_CHECK), str(bundle)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "loader check ok" in result.stdout
    assert re.search(r"\b4 warnings\b", result.stdout), result.stdout  # two per ELF file, counted, not failed
    asked = (tmp_path / "asked").read_text().splitlines()
    internal = bundle / "usr/bin/jewelcase/_internal"
    assert sorted(asked) == sorted([f"{bundle}/usr/bin/jewelcase/jewelcase {internal}",
                                    f"{internal}/PySide6/Qt/plugins/libqgtk3.so {internal}"])


def test_the_loader_check_stops_without_a_bundle_to_check(tmp_path):
    result = subprocess.run(["sh", str(LOADER_CHECK), str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 2 and "loader check ok" not in result.stdout


def test_the_loader_check_runs_where_find_is_not_installed(tmp_path):
    # openSUSE Tumbleweed's base image has no find.
    bundle, _env = fake_bundle(tmp_path, HARMLESS)
    for tool in ["od", "tr", "sed", "mktemp", "rm", "cat"]:
        (tmp_path / "bin" / tool).symlink_to(str(shutil.which(tool)))
    result = subprocess.run(["/bin/sh", str(LOADER_CHECK), str(bundle)],
                            env={"PATH": str(tmp_path / "bin")}, capture_output=True, text=True)
    assert result.returncode == 0 and "loader check ok: 2 files" in result.stdout, result.stdout + result.stderr


def test_the_distro_check_is_valid_shell():
    assert subprocess.run(["bash", "-n", str(CHECK_DISTROS)]).returncode == 0


def run_check_distros(tmp_path: Path, container_output: str) -> tuple[subprocess.CompletedProcess, str]:
    """Run check-distros.sh on one target with a fake podman that prints container_output."""
    root = tmp_path / "root"
    (root / "packaging").mkdir(parents=True)
    (root / "dist").mkdir()
    (root / "dist/Jewelcase-x86_64.AppImage").write_bytes(b"an AppImage")
    shutil.copy(CHECK_DISTROS, root / "packaging/check-distros.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "out").write_text(container_output)
    podman = bin_dir / "podman"
    # Only `run` is recorded: the script also calls `podman rm` after each run.
    podman.write_text(f'#!/bin/sh\n[ "$1" = run ] || exit 0\nprintf "%s\\n" "$@" > "{tmp_path}/args"\n'
                      f'cat "{tmp_path}/out"\n')
    podman.chmod(0o755)
    result = subprocess.run(["bash", str(root / "packaging/check-distros.sh"), "example/distro:1|true"],
                            env={"PATH": f"{bin_dir}:/usr/bin:/bin"}, capture_output=True, text=True)
    return result, (tmp_path / "args").read_text()


def test_the_distro_check_runs_the_loader_check_on_the_unpacked_appimage(tmp_path):
    _result, args = run_check_distros(tmp_path, "selftest ok\nloader check ok: 2 files, 0 warnings\n")
    assert f"{tmp_path}/root/packaging:/pkg:ro" in args.splitlines()
    assert "--appimage-extract >/dev/null" in args
    assert "sh /pkg/loader-check.sh /tmp/squashfs-root" in args


def test_a_distro_passes_when_the_selftest_and_the_loader_check_both_pass(tmp_path):
    result, _ = run_check_distros(tmp_path, "selftest ok\nloader check ok: 2 files, 0 warnings\n")
    assert result.returncode == 0 and re.search(r"example/distro:1\s+pass", result.stdout), result.stdout


def test_a_distro_whose_loader_check_never_said_ok_fails_even_when_the_selftest_passed(tmp_path):
    result, _ = run_check_distros(tmp_path, "selftest ok\nsh: 1: find: not found\n")
    assert result.returncode == 1 and re.search(r"example/distro:1\s+FAIL", result.stdout), result.stdout


def test_a_distro_fails_on_a_version_not_found_and_shows_the_first_such_line(tmp_path):
    lines = ["selftest ok", "a.so: " + VERSION_ERROR.strip(), "b.so: " + VERSION_ERROR.strip(),
             "loader check failed: 2 version errors, 0 warnings"]
    result, _ = run_check_distros(tmp_path, "\n".join(lines) + "\n")
    assert result.returncode == 1 and re.search(r"example/distro:1\s+FAIL", result.stdout), result.stdout
    assert "a.so: /b/usr/bin/jewelcase/_internal/libsystemd.so.0: version `LIBSYSTEMD_251' not found" \
        in result.stdout
    assert "b.so:" not in result.stdout


# A podman whose container outlives the client: `run` starts a sleep that holds its output, records the
# sleep under the container's name (and in a log of every sleep started) and exits at once on TERM,
# leaving the sleep running as podman leaves the container. `rm -f --ignore <name>` kills what was
# recorded under that name.
STALLING_PODMAN = """#!/bin/sh
state="{state}"
case "$1" in
run)
  name=
  while [ $# -gt 0 ]; do
    [ "$1" = --name ] && name=$2
    shift
  done
  # setsid: the container runs under conmon in its own session, out of reach of timeout's signal to
  # its process group.
  setsid sleep 100000 &
  echo $! > "$state/${{name:-unnamed}}"
  echo $! >> "$state.started"
  # Real podman run passes TERM on to the container's sh, which ignores it, so only a KILL ends it.
  trap '' TERM
  wait
  ;;
rm)
  for arg; do name=$arg; done
  [ -f "$state/$name" ] && kill "$(cat "$state/$name")" 2>/dev/null
  rm -f "$state/$name"
  ;;
esac
"""


def is_alive(pid: int) -> bool:
    """Whether pid runs; a zombie waiting to be reaped counts as gone."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, IndexError):
        return False


def test_a_container_that_stalls_past_the_timeout_ends_the_check_with_a_fail_line_and_is_removed(tmp_path):
    (tmp_path / "packaging").mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist/Jewelcase-x86_64.AppImage").write_bytes(b"")
    shutil.copy(CHECK_DISTROS, tmp_path / "packaging/check-distros.sh")
    state = tmp_path / "state"
    state.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    podman = bin_dir / "podman"
    podman.write_text(STALLING_PODMAN.format(state=state))
    podman.chmod(0o755)
    try:
        # Two targets: a container left over from the first must not survive until the end.
        result = subprocess.run(["bash", str(tmp_path / "packaging/check-distros.sh"),
                                 "img|sleep 100000", "img2|sleep 100000"],
                                env={"PATH": f"{bin_dir}:/usr/bin:/bin", "JEWELCASE_CHECK_TIMEOUT": "2"},
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 1, result.stdout + result.stderr
        for image in ("img", "img2"):
            assert re.search(rf"^{image}\s+FAIL\s+did not finish in 2 s \(package mirror\?\)$", result.stdout,
                             re.M), result.stdout
        assert list(state.iterdir()) == []
        started = [int(pid) for pid in (tmp_path / "state.started").read_text().split()]
        assert len(started) == 2
        for pid in started:
            deadline = time.monotonic() + 5
            while is_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not is_alive(pid)
    finally:
        for record in state.iterdir():  # what a red run left behind
            subprocess.run(["kill", record.read_text().strip()], capture_output=True)
