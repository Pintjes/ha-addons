# Mesh Guardian — Home Assistant add-on
# Author: Pintjes — https://github.com/Pintjes/ha-addons
# © 2026 Pintjes. All rights reserved. See LICENSE.
"""Real answers in mDNS: the border routers, and the nodes whose presence is in doubt.

A border router announces itself for 75 minutes (TTL 4500 s), and zeroconf answers from its
memory during all that time: get_service_info() "finds" a border router that was unplugged an
hour ago, and a new ServiceBrowser gives it again. Neither says that it is there now. The same
goes for the Thread nodes, announced by the border routers in their place.

Here, a time only comes from a packet received from the local network (an answer or an
announcement), and ask() sends a real question, without what is already known, so that a device
that is there has to answer. Nothing goes over Thread.
"""

import time

from zeroconf import DNSOutgoing, DNSQuestion, RecordUpdateListener

FLAGS_QUERY = 0
TYPE_TXT, TYPE_SRV, CLASS_IN = 16, 33, 1
ROUNDS = 3        # questions sent to a device that does not answer, per check
ROUND_S = 2.0     # wait for the answers of one round (a responder may stay silent for 1 s after an answer)


class Answers(RecordUpdateListener):
    def __init__(self, zc, *service_types):
        self.zc = zc
        self.suffixes = tuple("." + s.lower() for s in service_types)
        self.times = {}   # mDNS instance name, lower case -> time of the last packet received about it
        zc.add_listener(self, None)

    # called by zeroconf for each packet received, also when it changes nothing
    def async_update_records(self, zc, now, records):
        t = time.time()
        for r in records:
            rec = r.new
            if rec.ttl and rec.type in (TYPE_SRV, TYPE_TXT) and rec.key.endswith(self.suffixes):
                self.times[rec.key] = t   # ttl 0: a goodbye, not a sign of life

    def async_update_records_complete(self):
        pass

    def last(self, name):
        """Time of the last packet received about this name, or None."""
        return self.times.get(name.lower())

    def _send(self, name, unicast):
        out = DNSOutgoing(FLAGS_QUERY)
        for type_ in (TYPE_SRV, TYPE_TXT):
            q = DNSQuestion(name, type_, CLASS_IN)
            q.unicast = unicast
            out.add_question(q)
        self.zc.send(out)

    def ask(self, names, stop, rounds=ROUNDS):
        """Ask each name, `rounds` times at most. Returns the names that answered."""
        t0 = time.time()
        missing = list(names)
        for i in range(rounds):
            for name in missing:
                # multicast first: a unicast answer can reach another mDNS program of this machine
                self._send(name, unicast=i == 1)
            end = time.monotonic() + ROUND_S
            while missing and time.monotonic() < end:
                if stop.wait(0.1):
                    return set()
                missing = [n for n in missing if (self.last(n) or 0) < t0]
            if not missing:
                break
        return set(names) - set(missing)
