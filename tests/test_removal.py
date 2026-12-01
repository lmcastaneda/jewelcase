"""Remove from Library: a game's library files are deleted, its tick is cleared, the handheld is left alone."""
import os

import pytest

from jewelcase.core import removal
from jewelcase.core.config import Config
from jewelcase.core.db import Store
from jewelcase.core.library import Library
from jewelcase.core.removal import RemovalError, preview_removal, remove_from_library
from jewelcase.core.session import Session
from jewelcase.core.sync import job_lock

from conftest import write_tree

GOW, CH, MTV, FF7 = "God of War II (USA)", "Champions (USA)", "MTV (USA)", "FF7 (USA)"


def session_on(world, tmp_path) -> Session:
    s = Session(Config(library=world.lib_root, inbox=tmp_path / "inbox"), world.store, world.library,
                tmp_path / "data", demo_device=world.dev)
    assert s.connect()
    s.refresh()
    return s


@pytest.fixture
def s(world, tmp_path):
    write_tree(world.lib_root, {"ps2": {GOW + " (Rev 1).chd": b"rev1" * 10, CH + ".7z": b"7z" * 30}})
    return session_on(world, tmp_path)


def device_files(world) -> dict:
    return {p.relative_to(world.dev.root).as_posix(): p.read_bytes()
            for p in world.dev.root.rglob("*") if p.is_file()}


def library_files(world) -> set:
    return {p.relative_to(world.lib_root).as_posix() for p in world.lib_root.rglob("*") if p.is_file()}


def row(s, system, stem):
    return next((r for r in s.rows() if r.key == (system, stem)), None)


def test_a_dry_run_changes_no_file_no_catalogue_row_and_no_tick(s, world):
    s.store.set_wanted(s.serial, "ps2", CH, True)
    files, rows, ticks = library_files(world), s.store.lib_files("ps2"), s.store.wanted(s.serial)
    r = preview_removal(s, "ps2", CH)
    assert sorted(p.name for p in r.files) == [CH + ".7z", CH + ".chd"]
    assert library_files(world) == files and s.store.lib_files("ps2") == rows and s.store.wanted(s.serial) == ticks


def test_removing_a_game_deletes_exactly_its_library_files_and_a_similarly_named_game_stays(s, world):
    before = library_files(world)
    r = remove_from_library(s, "ps2", CH)
    assert r.problem == "" and sorted(p.name for p in r.deleted) == [CH + ".7z", CH + ".chd"]
    assert before - library_files(world) == {f"ps2/{CH}.7z", f"ps2/{CH}.chd"}
    remove_from_library(s, "ps2", GOW)
    assert f"ps2/{GOW} (Rev 1).chd" in library_files(world)
    assert row(s, "ps2", GOW + " (Rev 1)").in_library


def test_every_file_removed_is_a_full_path_inside_the_systems_folder(s, world):
    r = preview_removal(s, "ps2", CH)
    assert all(p.parent == world.lib_root / "ps2" for p in r.files)


def test_a_cue_game_loses_its_cue_and_all_its_tracks(s, world):
    remove_from_library(s, "psx", MTV)
    assert not any(f.startswith("psx/MTV") for f in library_files(world))


def test_an_m3u_game_loses_its_playlist_and_its_discs(s, world):
    r = remove_from_library(s, "psx", FF7)
    assert len(r.files) == 3
    assert not any(f.startswith("psx/FF7") for f in library_files(world))


def test_a_file_another_game_in_the_library_still_uses_is_kept(s, world):
    write_tree(world.lib_root, {"psx": {"FF7 Again (USA).m3u": "FF7 (USA) (Disc 2).chd\n"}})
    s.refresh()
    r = remove_from_library(s, "psx", FF7)
    assert sorted(p.name for p in r.files) == ["FF7 (USA) (Disc 1).chd", "FF7 (USA).m3u"]
    assert "psx/FF7 (USA) (Disc 2).chd" in library_files(world)


def test_a_removed_game_disappears_from_games_and_the_next_scan_does_not_bring_it_back(s, world):
    remove_from_library(s, "ps2", CH)
    assert row(s, "ps2", CH) is None
    s.refresh()
    assert row(s, "ps2", CH) is None and not any(f.name.startswith(CH) for f in s.store.lib_files("ps2"))


def test_a_ticked_game_is_unticked_after_removal(s):
    s.store.set_wanted(s.serial, "ps2", CH, True)
    assert row(s, "ps2", CH).want
    remove_from_library(s, "ps2", CH)
    assert ("ps2", CH) not in s.store.wanted(s.serial)


def test_after_removal_the_handheld_still_holds_the_game_and_plan_does_not_remove_it(s, world):
    s.store.set_wanted(s.serial, "ps2", GOW, False)         # it was going to leave the handheld
    assert [i.row.stem for i in s.plan().removes] == [GOW]
    before = device_files(world)
    r = remove_from_library(s, "ps2", GOW)
    assert r.on_handheld is True and r.problem == ""
    assert device_files(world) == before
    s.refresh()
    assert device_files(world) == before
    assert row(s, "ps2", GOW).state == "device_only"
    assert s.plan().removes == [] and not s.plan().skipped


def test_the_tick_is_cleared_for_every_handheld_jewelcase_knows(s):
    s.store.set_meta("OTHER-HANDHELD", "name", "the other one")
    s.store.set_wanted("OTHER-HANDHELD", "ps2", CH, True)
    s.store.set_wanted(s.serial, "ps2", CH, True)
    remove_from_library(s, "ps2", CH)
    assert ("ps2", CH) not in s.store.wanted("OTHER-HANDHELD")
    assert ("ps2", CH) not in s.store.wanted(s.serial)


def test_a_removal_while_another_job_holds_the_library_changes_nothing_and_says_why(s, world):
    s.store.set_wanted(s.serial, "ps2", CH, True)
    files, rows, ticks = library_files(world), s.store.lib_files("ps2"), s.store.wanted(s.serial)
    with job_lock(s.data_dir):
        with pytest.raises(RemovalError, match="busy with the library"):
            remove_from_library(s, "ps2", CH)
    assert library_files(world) == files and s.store.lib_files("ps2") == rows and s.store.wanted(s.serial) == ticks


def test_a_removal_tried_during_a_sync_that_takes_the_game_off_the_handheld_leaves_it_in_one_place(s, world):
    s.store.set_wanted(s.serial, "ps2", GOW, False)         # the sync takes it off the handheld
    refused = []

    def remove_mid_sync(p):
        if p.kind in ("capture", "gamelist") and p.state == "running":
            try:
                remove_from_library(s, "ps2", GOW)
            except RemovalError as e:
                refused.append(str(e))
    runner = s.runner(on_progress=remove_mid_sync)
    runner.run(runner.start(s.plan()))
    assert refused and all("busy with the library" in e for e in refused)
    in_library = f"ps2/{GOW}.chd" in library_files(world)
    on_handheld = any(GOW in name for name in device_files(world))
    assert in_library or on_handheld


def test_removing_it_again_says_it_is_not_in_the_library_and_changes_nothing(s, world):
    remove_from_library(s, "ps2", GOW)
    files, rows = library_files(world), s.store.lib_files("ps2")
    with pytest.raises(RemovalError, match="not in the library"):
        remove_from_library(s, "ps2", GOW)
    assert library_files(world) == files and s.store.lib_files("ps2") == rows


def test_an_unknown_game_is_refused(s):
    with pytest.raises(RemovalError, match="No such game"):
        preview_removal(s, "ps2", "Nothing Like It (USA)")


def test_an_offline_library_is_refused_and_nothing_changes(s, world, tmp_path):
    s.store.set_wanted(s.serial, "ps2", CH, True)
    s.library.root = tmp_path / "unplugged"
    with pytest.raises(RemovalError, match="offline"):
        remove_from_library(s, "ps2", CH)
    assert ("ps2", CH) in s.store.wanted(s.serial) and any(f.name == CH + ".chd" for f in s.store.lib_files("ps2"))


def test_a_file_that_cannot_be_deleted_stops_the_removal_and_what_is_gone_is_forgotten(s, world, monkeypatch):
    s.store.set_wanted(s.serial, "psx", MTV, False)
    real = os.unlink

    def stubborn(path, *a, **kw):
        if str(path).endswith("(Track 1).bin"):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **kw)
    monkeypatch.setattr(removal.os, "unlink", stubborn)
    r = remove_from_library(s, "psx", MTV)
    assert [p.name for p in r.deleted] == [MTV + ".cue"]
    assert [p.name for p in r.remaining] == [MTV + " (Track 1).bin", MTV + " (Track 2).bin"]
    assert "Permission denied" in r.problem and MTV + " (Track 1).bin" in r.problem
    names = {f.name for f in s.store.lib_files("psx")}
    assert MTV + ".cue" not in names and {MTV + " (Track 1).bin", MTV + " (Track 2).bin"} <= names
    assert library_files(world) >= {f"psx/{MTV} (Track 1).bin", f"psx/{MTV} (Track 2).bin"}


def test_a_folder_in_place_of_a_file_is_never_deleted_and_nothing_is(s, world):
    track = world.lib_root / "psx" / (MTV + " (Track 2).bin")
    track.unlink()
    track.mkdir()
    (track / "inside.bin").write_bytes(b"keep")
    before = library_files(world)
    r = remove_from_library(s, "psx", MTV)
    assert r.deleted == [] and "not an ordinary file" in r.problem
    assert library_files(world) == before and (track / "inside.bin").read_bytes() == b"keep"


def test_a_link_in_the_library_is_not_followed_out_of_it(s, world, tmp_path):
    outside = tmp_path / "elsewhere.chd"
    outside.write_bytes(b"mine")
    link = world.lib_root / "ps2" / (CH + ".chd")
    link.unlink()
    link.symlink_to(outside)
    r = remove_from_library(s, "ps2", CH)
    assert r.deleted == [] and r.problem
    assert outside.read_bytes() == b"mine" and link.is_symlink()


def test_the_sentences_count_one_file_and_say_the_handheld_copy_is_not_touched(s):
    assert preview_removal(s, "ps2", GOW).sentences() == [
        "Its file is deleted from the library.", "This cannot be undone.",
        "The copy on the handheld is not touched."]


def test_the_sentences_count_many_files_and_say_there_is_no_copy_on_the_handheld(s):
    r = preview_removal(s, "ps2", CH)
    assert r.on_handheld is False
    assert r.sentences() == ["Its 2 files are deleted from the library.", "This cannot be undone.",
                             "There is no copy on the handheld."]


def test_with_no_handheld_seen_yet_the_sentence_says_a_copy_if_there_is_one_is_not_touched(world, tmp_path):
    store = Store(":memory:")
    s = Session(Config(library=world.lib_root, inbox=tmp_path / "inbox"), store, Library(world.lib_root, store),
                tmp_path / "data", adb_enabled=False)
    s.connect()
    s.refresh()
    assert s.serial is None
    r = preview_removal(s, "ps2", GOW)
    assert r.on_handheld is None
    assert r.sentences()[-1] == "A copy on the handheld, if there is one, is not touched."
