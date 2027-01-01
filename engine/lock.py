"""Makes sure that only one copy of a program runs. The system lets go of the lock when the program ends, however it
ends, so a crash never leaves one behind."""

import os
from pathlib import Path
from typing import IO

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def take(path: Path) -> IO | None:
    """The lock, for as long as the file that is returned stays open. None if another program has it."""
    file = open(path, "a+b")  # noqa: SIM115
    try:
        if os.name == "nt":
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


def is_taken(path: Path) -> bool:
    if not path.exists():
        return False
    if (file := take(path)) is None:
        return True
    file.close()
    return False
