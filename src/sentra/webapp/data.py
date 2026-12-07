"""The web app's connection to the viewer database and Storage (#214), without Streamlit.

Same `[viewer]` settings, same `sentra_viewer` identity, same `ViewerReader` limits and egress
reservations as the Streamlit viewer. The settings file is the `[viewer]` table of the hosted
viewer's secrets (TOML); any other table in the file is ignored.
"""
from contextlib import contextmanager
import copy
import os
from pathlib import Path
import tempfile
import threading
import time
import tomllib

import psycopg

from ..errors import SentraError
from ..viewer_config import viewer_settings
from ..viewer_reader import ViewerReader

BOARD_SECONDS = 300
STALE_SECONDS = 1800  # past this, a page waits for the new board instead of showing the kept one
KEEP_SECONDS = 600  # a loaded selection is reused across the explorer pages, like Streamlit's session state
KEEP_ENTRIES = 32  # a new daily publication reaches every page within five minutes
MISMATCH = ('The team list in SENTRA_WEB_TEAM_EMAILS differs from allowed_emails in the viewer settings. '
            'Make them the same list.')


class WebData:
    def __init__(self, credentials, limits, *, reader=ViewerReader, clock=time.monotonic, follow_ups=None,
                 writer=None, spawn=None):
        self.credentials, self.limits, self.reader_class, self.clock = credentials, limits, reader, clock
        self.follow_ups = follow_ups  # the `[followups]` table: the follow-up role's user and password (#219)
        self.writer_class = writer
        self._board, self._board_at = None, None
        self._lock, self._refreshing = threading.Lock(), False
        self.spawn = spawn or (lambda work: threading.Thread(target=work, daemon=True).start())
        self._kept, self._keep_lock = {}, threading.Lock()

    @classmethod
    def from_file(cls, path, team_emails, **kwargs):
        """Validated settings; the database certificate goes to a private folder for the app's lifetime."""
        try:
            with open(path, 'rb') as handle:
                secrets = tomllib.load(handle)
        except (OSError, tomllib.TOMLDecodeError):
            raise SentraError('Viewer configuration missing or invalid. Ask the operator to complete viewer-only managed secrets.') from None
        folder = Path(tempfile.mkdtemp(prefix='sentra-web-'))
        os.chmod(folder, 0o700)
        credentials, limits, allowed = viewer_settings({'viewer': secrets.get('viewer')}, folder)
        if tuple(allowed) != tuple(team_emails):
            raise SentraError(MISMATCH)
        return cls(credentials, limits, follow_ups=secrets.get('followups'), **kwargs)

    @contextmanager
    def follow_up_writer(self):
        """The follow-up role's connection (#219), or None when the operator has not configured it."""
        from ..follow_up_store import FollowUpWriter, follow_up_credentials
        settings = follow_up_credentials({'followups': self.follow_ups} if self.follow_ups is not None else {},
                                         self.credentials)
        if settings is None:
            yield None
            return
        writer = (self.writer_class or FollowUpWriter)(settings)
        try:
            yield writer
        finally:
            writer.close()

    def org_rows(self, email):
        """Organization users and current consent, read with a reader bound to the verified identity only."""
        reader = self.reader_class(self.credentials, self.limits, lambda: email)
        try:
            return reader.organization_rows()
        finally:
            reader.close()

    @contextmanager
    def reader(self, access):
        """A reader limited to one request's access decision, as the Streamlit viewer's `open_reader`."""
        reader = self.reader_class(self.credentials, self.limits, lambda: access.email,
                                   can_view=access.can_view_individual,
                                   can_count=lambda participant: bool(access.group_contributors([participant])))
        try:
            yield reader
        finally:
            reader.close()

    def kept(self, key, load, *, refresh=False):
        """`load()`, reused for KEEP_SECONDS under `key`; callers put the signed-in email in the key.

        Saves repeating the same bounded reads (and egress) when a user moves between explorer pages.
        A failed load keeps nothing."""
        now = self.clock()
        with self._keep_lock:
            for old in [k for k, (at, _) in self._kept.items() if now - at >= KEEP_SECONDS]:
                del self._kept[old]
            if not refresh and key in self._kept:
                return copy.deepcopy(self._kept[key][1])
        value = load()
        with self._keep_lock:
            if len(self._kept) >= KEEP_ENTRIES:
                del self._kept[min(self._kept, key=lambda k: self._kept[k][0])]
            self._kept[key] = (self.clock(), value)
        return copy.deepcopy(value)

    def forget(self, email):
        """Drop everything kept for one user (sign-out, "Refresh catalog and clear results")."""
        with self._keep_lock:
            for key in [k for k in self._kept if k[0] == email]:
                del self._kept[key]

    def _download(self, reader):
        try:
            return reader._published_board()
        except psycopg.Error:
            raise SentraError('Viewer database request unavailable. Check project pause and viewer configuration; sensitive details omitted.') from None

    def _published(self, reader, email, refresh=False):
        """The published board, downloaded at most once per BOARD_SECONDS and shared between requests.

        The download is charged to the requesting reader's egress reservation, as in Streamlit. `refresh`
        ("Reload board") downloads it again now. Once the kept board is older than BOARD_SECONDS (but not
        STALE_SECONDS) the page is drawn from it at once and the new board is fetched in the background,
        under a reader for the same signed-in user, so no visitor waits for the Storage download (2026-12-07)."""
        start = False
        with self._lock:
            age = None if self._board is None else self.clock() - self._board_at
            if refresh or age is None or age >= STALE_SECONDS:
                self._board, self._board_at = self._download(reader), self.clock()
            elif age >= BOARD_SECONDS and not self._refreshing:
                self._refreshing = start = True
            board = copy.deepcopy(self._board)
        if start:  # outside the lock: the background download takes it to store the new board
            self.spawn(lambda: self._refresh(email))
        return board

    def _refresh(self, email):
        """Background download of a newer board; on any failure the kept board stays and a later page retries."""
        try:
            reader = self.reader_class(self.credentials, self.limits, lambda: email)
            try:
                board = self._download(reader)
            finally:
                reader.close()
            with self._lock:
                self._board, self._board_at = board, self.clock()
        except Exception:  # noqa: BLE001 - the page already has the kept board; errors are not shown twice
            pass
        finally:
            self._refreshing = False

    def board(self, reader, access, refresh=False):
        """People this user may see individually, as `ViewerReader.board`."""
        board = self._published(reader, access.email, refresh)
        board['people'] = [p for p in board['people']
                           if isinstance(p, dict) and access.can_view_individual(p.get('id'))]
        return board

    def group_board(self, reader, access, refresh=False):
        """Group contributors only, as `ViewerReader.group_board`; callers aggregate, never list them."""
        board = self._published(reader, access.email, refresh)
        board['people'] = [p for p in board['people']
                           if isinstance(p, dict) and access.group_contributors([p.get('id')])]
        return board
