# © 2026 Pintjes. All rights reserved. See LICENSE.
"""2.40.24: the 24 h quality score capped at 70 % after a partition is said (capped_24h), in the summary, the
MQTT attributes, the report and the page. Before, only the 1 h cap was shown: a 24 h score of 70 % with no
reason given. Made-up values only."""
import os
import sys
import threading
from collections import deque

MG = sys.argv[1]
sys.path.insert(0, MG)

import quality as Q  # noqa: E402
import report  # noqa: E402

NOW = 1_800_000_000


def sample(t, parts=1):
    return {"t": t, "nodes": 20, "down": 0, "cuts": 0, "used": 10, "weak": 0, "br": 2, "br_total": 2,
            "leader": True, "parts": parts}


def quality(samples):
    q = Q.Quality.__new__(Q.Quality)
    q.lock, q.rtt, q.sniffing = threading.Lock(), {}, False
    q.samples = deque(samples, maxlen=Q.WINDOW_24H)
    return q


# a partition of 10 minutes, 3 hours ago, in a day that is otherwise perfect
day = [sample(NOW - 60 * (Q.WINDOW_24H - i), parts=2 if 170 <= Q.WINDOW_24H - i < 180 else 1)
       for i in range(Q.WINDOW_24H)]
s = quality(day).summary()
assert s["score_24h"] == Q.PARTITION_CAP and s["capped_24h"] is True, s     # capped, and now said
assert s["score"] > Q.PARTITION_CAP and s["capped"] is False, s              # the last hour is fine: not capped
# no partition: nothing capped
s = quality([sample(NOW - 60 * i) for i in range(Q.WINDOW_24H)]).summary()
assert s["capped_24h"] is False and s["capped"] is False and s["score_24h"] > Q.PARTITION_CAP, s
# a partition shorter than the threshold: not capped
short = [sample(NOW - 60 * i, parts=2 if i < Q.PARTITION_CAP_SAMPLES - 1 else 1) for i in range(Q.WINDOW_24H)]
assert quality(short).summary()["capped_24h"] is False
# nothing measured yet
assert quality([]).summary()["capped_24h"] is False

# MQTT attributes, page and report say it
src = open(os.path.join(MG, "watcher.py"), encoding="utf-8").read()
assert "'capped_24h': value_json.capped_24h" in src
page = open(os.path.join(MG, "web", "index.html"), encoding="utf-8").read()
assert "q.capped_24h ?" in page and page.count("q_capped24:") == 2 and page.count("q_capped24_tip:") == 2
txt = report.build({"rows": [], "quality": {"score": 98.0, "score_24h": 70.0, "capped": False, "capped_24h": True,
                                            "parts": {}}}, "x")
assert "(1h)" in txt and "70.0 % (24h, capped)" in txt, txt
print("OK")
