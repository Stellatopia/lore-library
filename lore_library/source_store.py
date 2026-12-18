"""Managed local storage of original source bytes (LL-F18).

PostgreSQL owns source identity and metadata; this root owns the immutable original bytes. A file is
addressed only through its committed metadata: ``<library UUID>/<source UUID>`` below the root, with no
part of the original filename and no caller-supplied path. Every path component is opened without
following symlinks, so storage redirected outside the root is refused rather than trusted.
"""

import os
import secrets
import stat
from pathlib import Path

from lore_library.problems import Problem

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
TEMP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


class SourceStore:
    def __init__(self, root):
        self.root = Path(root)

    @classmethod
    def configured(cls, value):
        """The root from LORE_LIBRARY_SOURCE_ROOT, or None when source storage is not configured."""
        if not value:
            return None
        store = cls(value)
        store.validate()
        return store

    def validate(self):
        """Refuse a root that is missing, not a directory, a symlink or not writable; never create it."""
        try:
            mode = self.root.lstat().st_mode
        except OSError:
            raise ValueError("Source root is unavailable") from None
        if not stat.S_ISDIR(mode):
            raise ValueError("Source root is not a directory")
        if not os.access(self.root, os.W_OK | os.X_OK):
            raise ValueError("Source root is not writable")

    def _root(self, failure):
        try:
            return os.open(self.root, DIR_FLAGS)
        except OSError:
            raise Problem(failure) from None

    def _directory(self, library_id, *, create=False):
        """Handle of ``<root>/<library_id>``; a redirected or missing component is refused."""
        failure = "internal-error" if create else "source-integrity-failure"
        root = self._root(failure)
        try:
            if create:
                try:
                    os.mkdir(str(library_id), 0o700, dir_fd=root)
                    os.fsync(root)
                except FileExistsError:
                    pass
                except OSError:
                    raise Problem(failure) from None
            try:
                return os.open(str(library_id), DIR_FLAGS, dir_fd=root)
            except OSError:
                raise Problem(failure) from None
        finally:
            os.close(root)

    def publish(self, library_id, source_id, data):
        """Stage the bytes next to their destination and link them into place without overwriting.

        Returns once the final file and its directory entry are durable; the caller commits metadata
        afterwards and removes the final file only when the commit is known not to have happened.
        """
        directory = self._directory(library_id, create=True)
        try:
            temporary = f".{source_id}.{secrets.token_hex(8)}.part"
            try:
                fd = os.open(temporary, TEMP_FLAGS, 0o600, dir_fd=directory)
            except OSError:
                raise Problem("internal-error") from None
            try:
                with os.fdopen(fd, "wb", closefd=True) as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:  # link never replaces an existing file: committed bytes cannot be overwritten
                    os.link(temporary, str(source_id), src_dir_fd=directory, dst_dir_fd=directory)
                except OSError:
                    raise Problem("internal-error") from None
                os.fsync(directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except OSError:
                    pass
        finally:
            os.close(directory)

    def discard(self, library_id, source_id):
        """Best-effort removal of one file this request published; never raises."""
        try:
            directory = self._directory(library_id)
        except Problem:
            return
        try:
            os.unlink(str(source_id), dir_fd=directory)
            os.fsync(directory)
        except OSError:
            pass
        finally:
            os.close(directory)

    def read_optional(self, library_id, source_id):
        return self.read(library_id, source_id, optional=True)

    def read(self, library_id, source_id, *, optional=False):
        """Exact stored bytes; anything but a regular file below real directories is refused."""
        directory = self._directory(library_id)
        try:
            try:
                fd = os.open(str(source_id), FILE_FLAGS, dir_fd=directory)
            except FileNotFoundError:
                if optional:
                    return None
                raise Problem("source-integrity-failure") from None
            except OSError:
                raise Problem("source-integrity-failure") from None
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise Problem("source-integrity-failure")
                with os.fdopen(fd, "rb", closefd=True) as handle:
                    return handle.read()
            except OSError:
                raise Problem("source-integrity-failure") from None
        finally:
            os.close(directory)
