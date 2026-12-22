"""The locks of the running service (LL-L4b-2): one compile or one ask at a time per process.

``try_acquire`` is the one lock the compile takes today, the ``model`` lock: while a compile or an
ask is on, another one is answered 503 ``runtime-busy`` and nothing is started. The locks are of
this process alone; the root lock of the service is the one ``files_api`` holds.
"""

import threading
from contextlib import contextmanager

from lore_library.problems import Problem

LOCKS = {"model": threading.Lock(), "qmd": threading.Lock(), "compile": threading.Lock()}


@contextmanager
def try_acquire(name):
    """Hold the lock ``name`` while the block runs, or answer 503 ``runtime-busy`` when another
    compile or ask already holds it. TODO(主路径外): 只在进程内生效，跨进程要文件锁。"""
    lock = LOCKS.get(name)
    if lock is None:
        raise ValueError(f"no lock named {name!r}")
    if not lock.acquire(blocking=False):
        raise Problem("runtime-busy")
    try:
        yield
    finally:
        lock.release()


# TODO(主路径外): ``qmd_serial`` 由 [L4a] #139 加，这里先不占名字。
