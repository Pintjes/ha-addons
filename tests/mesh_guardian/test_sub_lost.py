# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.41.26: a subscription is lost when it times out, and also (Matter Server 1.6.1 and later) when the server closes
it because the node left a report unfinished. A subscription that is kept is not counted. Made-up values only."""
import os
import sys
import tempfile

sys.path.insert(0, sys.argv[1])
import matterlog  # noqa: E402

matterlog.STATE_FILE = os.path.join(tempfile.mkdtemp(), "matter_log.json")
log = matterlog.MatterLog()
HEAD = "2026-01-01 10:00:00.000 INFO   ClientSubscription   Subscription 0a1b2c3d to peer @1:2a "
NID = f"{0x2a:016X}"


def lost():
    n = log.node(NID)
    return n["sub"] if n else 0


for i, end in enumerate(("timed out after 1m 44s",
                         "lost: peer did not acknowledge our status response to its report",
                         "lost: peer did not send the next chunk of its report"), 1):
    log.feed(HEAD + end)
    assert lost() == i, (end, lost())

log.feed(HEAD + "kept after an unacknowledged report status because its priming report is not compact")
log.feed("2026-01-01 10:00:00.000 INFO   ClientSubscription   Replacing subscription to @1:2a after loss")
assert lost() == 3, "a kept or replaced subscription is not one more loss"
print("OK")
