"""The Flatpak packaging files: checked for shape without flatpak installed."""
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from configparser import ConfigParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLATPAK = ROOT / "packaging/flatpak"
APP_ID = "dev.luismcastaneda.Jewelcase"


def manifest() -> dict:
    return json.loads((FLATPAK / f"{APP_ID}.json").read_text())


def modules() -> list[dict]:
    """The manifest's modules in build order, with a module named by its file read from that file."""
    return [json.loads((FLATPAK / m).read_text()) if isinstance(m, str) else m for m in manifest()["modules"]]


def module(name: str) -> dict:
    return next(m for m in modules() if m["name"] == name)


def test_the_manifest_names_the_app_runtime_and_command():
    m = manifest()
    assert m["app-id"] == APP_ID
    assert (m["runtime"], m["runtime-version"], m["sdk"]) == ("org.freedesktop.Platform", "26.08", "org.freedesktop.Sdk")
    assert m["command"] == "jewelcase"


def test_the_manifest_asks_for_exactly_the_permissions_the_app_needs():
    args = set(manifest()["finish-args"])
    assert args == {
        "--share=ipc", "--socket=wayland", "--socket=fallback-x11", "--device=all", "--share=network",
        "--filesystem=home", "--filesystem=/mnt", "--filesystem=/media", "--filesystem=/run/media",
        "--talk-name=org.freedesktop.Notifications",
    }


def test_the_manifest_installs_the_appimage_tree_without_stripping_it():
    app = module("jewelcase")
    assert app["build-options"]["strip"] is False
    sources = app["sources"]
    assert any(s.get("path") == "../../dist/Jewelcase-x86_64.AppImage" for s in sources)
    commands = " ".join(app["build-commands"])
    assert "--appimage-extract" in commands and "/app/bin/jewelcase" in commands
    for s in sources:
        if "path" in s:
            assert (FLATPAK / s["path"]).exists() or s["path"].startswith("../../dist/"), s["path"]


def test_the_desktop_file_and_metainfo_agree_on_the_id():
    desktop = ConfigParser(interpolation=None)
    desktop.optionxform = str
    desktop.read(FLATPAK / f"{APP_ID}.desktop")
    entry = desktop["Desktop Entry"]
    assert entry["Exec"] == "jewelcase" and entry["Icon"] == APP_ID
    meta = ET.parse(FLATPAK / f"{APP_ID}.metainfo.xml").getroot()
    assert meta.findtext("id") == APP_ID
    assert meta.findtext("launchable") == f"{APP_ID}.desktop"
    assert meta.find("provides/binary").text == entry["Exec"]
    assert meta.findtext("name") == entry["Name"]


def test_the_icon_is_the_apps_own_svg_installed_under_the_app_id():
    icon = [s for s in module("jewelcase")["sources"] if s.get("dest-filename") == f"{APP_ID}.svg"]
    assert icon and (FLATPAK / icon[0]["path"]).resolve() == ROOT / "src/jewelcase/data/jewelcase.svg"


def test_the_manifest_builds_7zip_from_its_own_file_before_the_app_and_installs_7zz():
    listed = manifest()["modules"]
    assert "7zip.json" in listed
    names = [m["name"] for m in modules()]
    assert names.index("7zip") < names.index("jewelcase")
    commands = " ".join(module("7zip")["build-commands"])
    assert "/app/bin/7zz" in commands


def test_7zip_is_built_with_rar_support_and_installs_its_licence():
    commands = " ".join(module("7zip")["build-commands"])
    assert "DISABLE_RAR" not in commands
    assert "DOC/License.txt" in commands and "/app/share/licenses/7zip" in commands


def test_the_manifest_builds_chdman_from_its_own_file_after_7zip_and_before_the_app_and_installs_only_chdman():
    listed = manifest()["modules"]
    assert "chdman.json" in listed
    assert listed.index("7zip.json") < listed.index("chdman.json")
    names = [m["name"] for m in modules()]
    assert names.index("chdman") < names.index("jewelcase")
    commands = " ".join(module("chdman")["build-commands"])
    installs = [c for c in module("chdman")["build-commands"] if c.startswith("install")]
    assert "/app/bin/chdman" in commands
    assert [c for c in installs if "/app/bin" in c and "/app/bin/chdman" not in c] == []
    assert "/app/share/licenses/chdman" in commands


def test_chdman_is_built_from_a_mame_release_tag_archive():
    (source,) = [s for s in module("chdman")["sources"] if "url" in s]
    assert re.fullmatch(r"https://github\.com/mamedev/mame/archive/refs/tags/mame0\d{3}\.tar\.gz", source["url"])
    assert source["type"] == "archive"


def test_every_downloaded_source_in_every_module_file_has_an_https_address_and_a_sha256():
    downloaded = [s for m in modules() for s in m.get("sources", []) if "url" in s]
    assert downloaded
    assert {m["name"] for m in modules() if any("url" in s for s in m.get("sources", []))} >= {"7zip", "chdman"}
    for s in downloaded:
        assert s["url"].startswith("https://"), s["url"]
        assert re.fullmatch(r"[0-9a-f]{64}", s.get("sha256", "")), s


def test_the_build_script_is_valid_shell_and_names_the_same_id():
    script = ROOT / "packaging/build-flatpak.sh"
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    assert f"APP_ID={APP_ID}" in script.read_text()


CHECK_SCRIPT = ROOT / "packaging/check-flatpak.sh"


def test_the_check_script_is_valid_shell_and_names_the_same_id_as_the_manifest():
    assert subprocess.run(["bash", "-n", str(CHECK_SCRIPT)]).returncode == 0
    assert f"APP_ID={manifest()['app-id']}" in CHECK_SCRIPT.read_text()


def test_the_check_script_runs_the_app_only_with_demo_and_never_adb():
    lines = [line.split("#")[0] for line in CHECK_SCRIPT.read_text().splitlines()]
    runs = [line for line in lines if "flatpak run" in line or "--command" in line]
    app_runs = [line for line in runs if "--command=7zz" not in line and "--command=chdman" not in line]
    assert app_runs and all("--demo gui --selftest" in line for line in app_runs), app_runs
    assert not any("adb" in line for line in lines)


def test_the_check_script_packs_lists_and_unpacks_a_made_up_file_with_7zz_and_looks_for_rar():
    text = CHECK_SCRIPT.read_text()
    assert "--command=7zz" in text
    for step in (" a ", " l ", " x ", " i"):
        assert any(step in line for line in text.splitlines() if "sevenzip" in line or "7zz" in line), step
    assert "Rar" in text and "cmp" in text


def test_the_check_script_turns_a_made_up_file_into_a_chd_verifies_it_and_gets_the_same_bytes_back():
    lines = CHECK_SCRIPT.read_text().splitlines()
    assert any("--command=chdman" in line for line in lines)
    chdman = [line for line in lines if "chdman" in line]
    for step in ("createdvd", "verify", "extractdvd"):
        assert any(step in line for line in chdman), step
    made_up = [line for line in lines if "made-up.iso" in line and "head -c" in line]
    assert made_up
    size = re.search(r"head -c (\d+)", made_up[0])
    assert size and int(size.group(1)) % 2048 == 0, made_up[0]     # a DVD image is whole 2048-byte sectors
    assert any("cmp" in line and "made-up.iso" in line for line in lines)


def test_the_check_script_keeps_its_flatpak_installation_and_home_inside_the_build_folder():
    text = CHECK_SCRIPT.read_text()
    assert 'CHECK="$ROOT/.flatpak-build/' in text
    assert 'export FLATPAK_USER_DIR="$CHECK/' in text and 'export HOME="$CHECK/' in text
    assert "flatpak install --user" in text and "flatpak install --system" not in text


def test_the_check_script_fails_with_a_plain_line_when_the_bundle_is_missing(tmp_path):
    result = subprocess.run(["bash", str(CHECK_SCRIPT), str(tmp_path / "missing.flatpak")],
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert result.stdout.splitlines()[-1].startswith("FAIL")


def test_the_window_class_in_the_desktop_file_is_the_id_the_app_sets_inside_the_flatpak(monkeypatch):
    from jewelcase.core import integrate
    monkeypatch.setenv("FLATPAK_ID", APP_ID)
    desktop = ConfigParser(interpolation=None)
    desktop.optionxform = str
    desktop.read(FLATPAK / f"{APP_ID}.desktop")
    assert desktop["Desktop Entry"]["StartupWMClass"] == integrate.desktop_name()


def test_the_old_placeholder_id_is_gone_from_the_code_the_packaging_the_tests_and_the_readme():
    placeholder = ".".join(["local", "jewelcase", "Jewelcase"])   # built from parts so this file does not match
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", "packaging", "src", "tests", "README.md"],
        cwd=ROOT, capture_output=True, check=True,
    ).stdout.decode().split("\0")
    paths = [ROOT / p for p in tracked if p and (ROOT / p).is_file()]
    assert len(paths) > 10
    carrying = [str(p.relative_to(ROOT)) for p in paths
                if placeholder in p.name or placeholder.encode() in p.read_bytes()]
    assert carrying == []
