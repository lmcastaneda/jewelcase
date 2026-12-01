"""Remove from Library: delete one game's files from the library; the copy on the handheld is left alone."""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from .catalog import device_units
from .sync import Busy, job_lock

if TYPE_CHECKING:
    from .session import Session


class RemovalError(Exception):
    """The game cannot be removed; nothing was changed. The message says why, in a sentence.

    When another job holds the library, the Busy it raised is the cause (``__cause__``)."""


@dataclass(frozen=True)
class Removal:
    system: str
    stem: str
    files: list[Path]                   # every library file of the game, in the order they are deleted
    on_handheld: bool | None            # what the games list knows; None when no handheld was ever seen
    deleted: list[Path] = field(default_factory=list)
    problem: str = ""                   # why a removal stopped; "" when every file is gone

    @property
    def key(self) -> str:
        return f"{self.system}/{self.stem}"

    @property
    def remaining(self) -> list[Path]:
        return [p for p in self.files if p not in self.deleted]

    def sentences(self) -> list[str]:
        """What removing it does, in the words both the window and the command line show."""
        n = len(self.files)
        count = "Its file is deleted from the library." if n == 1 else f"Its {n} files are deleted from the library."
        handheld = {True: "The copy on the handheld is not touched.",
                    False: "There is no copy on the handheld.",
                    None: "A copy on the handheld, if there is one, is not touched."}[self.on_handheld]
        return [count, "This cannot be undone.", handheld]


def preview_removal(session: Session, system: str, stem: str) -> Removal:
    """What removing a game from the library would delete. Reads only."""
    library = session.library
    if not library.online:
        raise RemovalError("The library is offline.")
    on_handheld = None
    if session.serial:
        on_handheld = any(u.stem == stem for u in device_units(session.store, session.serial).get(system, []))
    forms = library.forms(system)
    # a file another game's playlist also names stays, as it does on the device
    others = {n for s, units in forms.items() if s != stem for u in units for n in u.files}
    names = dict.fromkeys(n for u in forms.get(stem, []) for n in u.files if n not in others)
    if not names:
        raise RemovalError(f"{system}/{stem} is not in the library." if on_handheld
                           else f"No such game: {system}/{stem}.")
    return Removal(system, stem, [library.file_path(system, n) for n in names], on_handheld)


def remove_from_library(session: Session, system: str, stem: str) -> Removal:
    """Delete the game's library files, forget them, and clear its tick.

    It runs under the lock a sync takes: a sync proves a library copy and only later deletes the handheld
    one, so a removal in between would lose the game from both. While another job holds the lock it is
    refused, with nothing changed.

    Every file is checked first: anything that is not an ordinary file (a folder, a link) stops the
    removal before a single file is deleted. A file that then fails to delete stops it too; the files
    already gone are forgotten, the rest stay in the library, and the tick is kept.
    """
    try:
        with job_lock(session.data_dir):
            return _remove(session, system, stem)
    except Busy as e:
        raise RemovalError(str(e)) from e


def _remove(session: Session, system: str, stem: str) -> Removal:
    removal = preview_removal(session, system, stem)
    for path in removal.files:
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            continue                    # already gone from the disk: it is only forgotten
        except OSError as e:
            return replace(removal, problem=f"{path.name} could not be read ({e.strerror or e}), "
                                            "so nothing was deleted.")
        if not stat.S_ISREG(mode):
            return replace(removal, problem=f"{path.name} is not an ordinary file, so nothing was deleted.")
    deleted: list[Path] = []
    for path in removal.files:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            return replace(removal, deleted=deleted,
                           problem=f"{path.name} could not be deleted ({e.strerror or e}).")
        session.library.remove_file(system, path.name)
        deleted.append(path)
    for serial in set(session.store.known_serials()) | ({session.serial} if session.serial else set()):
        session.store.set_wanted(serial, system, stem, None)
    return replace(removal, deleted=deleted)
