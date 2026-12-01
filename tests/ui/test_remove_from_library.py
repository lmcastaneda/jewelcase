"""Remove from Library in the window: the menu item, the dialog that is its only safety, and what follows."""
import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from jewelcase.core.sync import job_lock

from uihelpers import make_window

ITEM = "Remove from Library…"


@pytest.fixture
def win(qapp, tmp_path):
    w = make_window(tmp_path)
    yield w
    w.controller.job_running = False
    w.close()


def key_of(win, predicate):
    return next(r.key for r in win.controller.rows if predicate(r))


def row(win, key):
    return next((r for r in win.controller.rows if r.key == key), None)


def on_both(r):
    return r.on_device and r.in_library


def library_only(r):
    return r.state == "library_only"


def item(win, *keys):
    return next((a for a in win.build_table_menu(list(keys)).actions() if a.text() == ITEM), None)


def library_files(win, key):
    lib = win.controller.session.library
    return [lib.file_path(key[0], n) for u in lib.forms(key[0]).get(key[1], []) for n in u.files]


def ask(win, key):
    win.ask_remove_from_library(key)
    return win._remove_dialog


def button(dlg, text):
    return next(b for b in dlg.buttons_in_order() if b.text() == text)


def test_the_menu_offers_remove_from_library_for_one_selected_library_game(win):
    assert item(win, key_of(win, on_both)) is not None
    assert item(win, key_of(win, library_only)) is not None


def test_the_menu_does_not_offer_it_for_two_games(win):
    assert item(win, key_of(win, on_both), key_of(win, library_only)) is None


def test_the_menu_does_not_offer_it_for_a_game_that_is_on_the_handheld_only(win):
    assert item(win, key_of(win, lambda r: r.state == "device_only")) is None


def test_it_sits_in_its_own_section_after_copy_to_library(win):
    labels = [a.text() or "|" for a in win.build_table_menu([key_of(win, on_both)]).actions()]
    at = labels.index(ITEM)
    assert labels[at - 1] == "|" and labels[at - 2].startswith(("Untick", "Copy"))


def test_the_item_is_disabled_while_a_job_runs(win):
    key = key_of(win, on_both)
    assert item(win, key).isEnabled()
    win.controller.job_running = True
    assert not item(win, key).isEnabled()


def test_the_item_is_disabled_while_the_library_is_offline(win):
    key = key_of(win, on_both)
    lib = win.controller.session.library
    root = lib.root
    lib.root = root / "missing"
    try:
        assert not item(win, key).isEnabled()
    finally:
        lib.root = root


def test_the_dialog_says_the_files_are_deleted_and_this_cannot_be_undone(win):
    dlg = ask(win, key_of(win, on_both))
    assert dlg.windowTitle().strip() == ""
    assert dlg.secondary.text() == ("Its file is deleted from the library. This cannot be undone. "
                                    "The copy on the handheld is not touched.")
    dlg.reject()


def test_the_dialog_counts_every_file_of_a_game_on_several_discs(win):
    key = ("psx", "Lantern Quest IX (USA)")
    dlg = ask(win, key)
    assert dlg.primary.text() == "Remove “Lantern Quest IX (USA)” from the library?"
    assert dlg.secondary.text().startswith("Its 4 files are deleted from the library. This cannot be undone.")
    dlg.reject()


def test_the_dialog_says_there_is_no_copy_on_the_handheld_for_a_library_only_game(win):
    dlg = ask(win, key_of(win, library_only))
    assert dlg.secondary.text().endswith("There is no copy on the handheld.")
    dlg.reject()


def test_the_destructive_button_reads_remove_from_library(win):
    dlg = ask(win, key_of(win, on_both))
    assert [b.text() for b in dlg.buttons_in_order()] == ["Cancel", "Remove from Library"]
    remove = dlg.buttons_in_order()[1]
    assert remove.objectName() == "destructive" and not remove.isDefault()
    assert dlg.buttons_in_order()[0].isDefault()
    dlg.reject()


@pytest.mark.parametrize("how", ["cancel", "escape", "close"])
def test_cancelling_the_dialog_leaves_the_files_the_list_and_the_tick_as_they_were(win, how):
    c = win.controller
    key = key_of(win, on_both)
    files, before, ticked = library_files(win, key), row(win, key), row(win, key).want
    dlg = ask(win, key)
    if how == "cancel":
        button(dlg, "Cancel").click()
    elif how == "escape":
        QTest.keyClick(dlg, Qt.Key_Escape)
    else:
        dlg.close()
    assert not dlg.isVisible()
    assert files and all(p.exists() for p in files)
    assert row(win, key) == before and row(win, key).want == ticked
    assert c.session.store.wanted(c.session.serial).get(key, ticked) == ticked


def test_confirming_deletes_the_files_and_the_game_shows_as_on_the_handheld_only(win):
    key = key_of(win, on_both)
    files = library_files(win, key)
    button(ask(win, key), "Remove from Library").click()
    assert files and not any(p.exists() for p in files)
    assert row(win, key).state == "device_only" and not row(win, key).in_library
    assert win.toast.isVisible() and win.toast.label.text() == f"Removed {key[1]} from the library."
    assert not win.toast.action_button.isVisible()          # no Undo: the dialog was the safety


def test_confirming_for_a_library_only_game_takes_it_off_the_list(win):
    key = key_of(win, library_only)
    files = library_files(win, key)
    button(ask(win, key), "Remove from Library").click()
    assert files and not any(p.exists() for p in files)
    assert row(win, key) is None


def test_a_file_that_cannot_be_deleted_is_named_in_a_dialog_not_a_toast(win):
    key = key_of(win, library_only)
    files = library_files(win, key)
    folder = files[0].parent
    os.chmod(folder, 0o555)                                 # its files can be read but not deleted
    try:
        win.toast.dismiss()
        button(ask(win, key), "Remove from Library").click()
        problem = win._remove_problem
        assert problem.isVisible() and not win.toast.isVisible()
        assert problem.primary.text() == f"“{key[1]}” could not be removed from the library"
        assert "could not be deleted" in problem.secondary.text()
        assert f"• {files[0]}" in problem.secondary.text()
        assert [b.text() for b in problem.buttons_in_order()] == ["Close"]
        assert all(p.exists() for p in files) and row(win, key).in_library
        problem.reject()
    finally:
        os.chmod(folder, 0o755)


def test_a_removal_refused_while_another_job_holds_the_library_changes_nothing(win):
    key = key_of(win, library_only)
    files = library_files(win, key)
    dlg = ask(win, key)
    with job_lock(win.controller.session.data_dir):        # another window or command is syncing
        button(dlg, "Remove from Library").click()
    problem = win._remove_problem
    assert problem.isVisible() and "Try again when it is done. Nothing was changed." in problem.secondary.text()
    assert all(p.exists() for p in files) and row(win, key).in_library
    problem.reject()
