# Mesh Guardian — Home Assistant add-on
# Author: Pintjes — https://github.com/Pintjes/ha-addons
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Files kept in /data: written whole or not at all, never lost in silence.

A file is written to a temporary file, flushed to the disk, then put in place in one
step: a power cut (common on a Raspberry Pi) leaves the old version or the new one,
never half of one. A file that cannot be read is moved aside and reported, instead of
being replaced by an empty state at the next save.
"""
import json
import logging
import os
import threading
import time

from i18n import t

LOG = logging.getLogger("mg.store")


def save_json(path, data, **kw):
    """Write data as JSON to path. Raises OSError (or TypeError / ValueError for data
    that is not JSON) and then leaves the file as it was."""
    text = json.dumps(data, **kw)   # built first: an error here does not touch the file
    # two threads saving the same file at once: one after the other, each with its own
    # temporary file (they renamed each other's: "No such file")
    with _lock_of(path):
        _write(path, text)
    note_write(path, len(text.encode("utf-8")))


def note_write(path, size):
    """One write of `size` bytes to a file, counted for the diagnostics (/api/supervisor): which
    file is written how much. Also called for the files written elsewhere (event log, topology)."""
    with _LOCKS_LOCK:
        w = WRITES.setdefault(os.path.basename(path), [0, 0])
        w[0], w[1] = w[0] + 1, w[1] + size


_LOCKS, _LOCKS_LOCK = {}, threading.Lock()
WRITES, WRITES_SINCE = {}, time.time()   # file name -> [writes, bytes] since the start of the add-on


def writes():
    """Files written since the start: {"since", "files": {name: {"writes", "bytes"}}}, the largest first."""
    with _LOCKS_LOCK:
        files = {k: {"writes": v[0], "bytes": v[1]} for k, v in sorted(WRITES.items(), key=lambda kv: -kv[1][1])}
    return {"since": WRITES_SINCE, "files": files}


def _lock_of(path):
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(os.path.abspath(path), threading.Lock())


def _write(path, text):
    tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    try:   # the new name itself must reach the disk
        fd = os.open(os.path.dirname(path) or ".", os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def load_json(path, default=None):
    """Content of a JSON file, or default when there is none. A file that cannot be read
    is renamed path + ".bad-<date>" and a warning is written: what it held can still be
    looked at, and the next save does not overwrite it."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as err:
        bad = f"{path}.bad-{time.strftime('%Y%m%d-%H%M%S')}"
        try:
            os.replace(path, bad)
        except OSError:
            bad = path
        LOG.warning(t("Cannot read {file} ({err}): kept as {bad}, starting without it", file=path, err=err, bad=bad))
        return default


def gone_keys(keys, ids):
    """Keys (node ids in hex) of nodes not in ids (set of int node ids); a key that is not an id stays."""
    out = []
    for k in keys:
        try:
            if int(k, 16) not in ids:
                out.append(k)
        except (TypeError, ValueError):
            pass
    return out
