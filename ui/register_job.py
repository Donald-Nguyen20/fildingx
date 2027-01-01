"""ui/register_job.py -- the equipment register, made in the background.

core/tag_register.py reads the library's lists, a few minutes of it, so it is done by the
app's own tag_card command in a program of its own, and told by a daemon thread, not a
QThread: as the logic table is (ui/claude_assistant/dcs_files.py).
"""
import logging
import threading

from PySide6.QtCore import QObject, Signal

from core import tag_register
from core.workers import run_helper

_LOG = logging.getLogger(__name__)
_LONGEST = 3600                     # seconds; it takes some minutes


class RegisterJob(QObject):
    """Makes the register of a database that has none, or an old one."""

    made = Signal(str)                          # the database whose register was (not) made

    def __init__(self, parent=None):
        super().__init__(parent)
        self.making = set()                     # databases being looked at or made
        self.failed = {}                        # database -> why it has no new register

    def want(self, db: str) -> None:
        """Make the register of a database unless it is as the database is now."""
        if db not in self.making and db not in self.failed:
            self.making.add(db)
            threading.Thread(target=self._work, args=(db,), name="register", daemon=True).start()

    def _work(self, db: str) -> None:
        try:
            if tag_register.current(db):
                self.making.discard(db)
                return
            said = run_helper("--tag-card", "--register", db, timeout=_LONGEST)
            if not tag_register.current(db):
                self.failed[db] = said
        except Exception as e:                  # noqa: BLE001 -- said on the card
            self.failed[db] = str(e) or type(e).__name__
        if db in self.failed:
            _LOG.warning("No equipment register for %s: %s", db, self.failed[db])
        self.making.discard(db)
        try:
            self.made.emit(db)
        except RuntimeError:                    # the app was closed meanwhile
            pass
