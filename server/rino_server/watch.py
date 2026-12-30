"""3.0: counts what the server refuses, and slows down who asks for too much (CR-040, 048, 060, 069).

All of it is in memory and cheap, so that refusing costs less than asking. Once a minute the counters go
into the database, one row for each hour and kind. They hold no addresses, names or tokens.
"""

import time

FAILS = 30  # wrong tokens in a minute, for one address and site ID
FAILS_ADDRESS = 300  # the same for one address, whatever the site ID
SITE_RATE = 20  # requests in a second that one receiver may make on average
SITE_BURST = 200  # and at once, for example after an outage
KEEP_H = 24 * 30
# What is counted, in words for the Health section, and how many in an hour deserve an alert.
KINDS = {
    "bad_token": ("requests with a wrong token", 200),
    "malformed": ("requests that were no proper RINO requests", 200),
    "too_many": ("requests above the limits", 500),
    "login_failed": ("failed logins", 20),
    "join_refused": ("requests to join without a valid invitation", 20),
    "revoked": ("requests with a token that was revoked", 20),
    "isolated": ("requests of isolated receivers", 2000),
    "cross_site": ("requests from other websites", 5),
    "slow_upload": ("uploads that were too slow", 20),
    "conflict": ("reports or files that contradict finished ones", 10),
}


class Watch:
    """The counters, and the limits for receivers."""

    def __init__(self):
        self.new = {}  # (hour, kind): n, not yet in the database
        self.hours = {}  # the same, all of the last day
        self.buckets = {}  # key: [tokens, when]
        self.good = {}  # (address, site): when its token was last right
        self.names = {}  # sites with a revoked token that go on trying: when

    # ---- counting ---------------------------------------------------------

    def note(self, kind, n=1):
        """Counts something that was refused.

        Args:
            kind: Key of KINDS.
            n: How many.
        """
        key = int(time.time() // 3600), kind
        self.new[key] = self.new.get(key, 0) + n
        self.hours[key] = self.hours.get(key, 0) + n

    def load(self, db):
        """At start: reads the last day.

        Args:
            db: Open database connection.
        """
        since = int(time.time() // 3600) - 24
        for r in db.execute("SELECT hour, kind, n FROM security_counts WHERE hour>?", (since,)):
            self.hours[r["hour"], r["kind"]] = r["n"]

    def take(self):
        """Returns what must be stored, and forgets what is older than a day."""
        out, self.new = self.new, {}
        since = int(time.time() // 3600) - 24
        self.hours = {k: n for k, n in self.hours.items() if k[0] > since}
        now = time.monotonic()
        self.buckets = {k: b for k, b in self.buckets.items() if now - b[1] < 120}
        self.good = {k: t for k, t in self.good.items() if now - t < 600}
        self.names = {k: t for k, t in self.names.items() if time.time() - t < 86400}
        return out

    @staticmethod
    def store(db, counts):
        """Adds counters to the database.

        Args:
            db: Open database connection.
            counts: From take().
        """
        for (hour, kind), n in counts.items():
            db.execute(
                """INSERT INTO security_counts(hour, kind, n) VALUES(?,?,?)
                ON CONFLICT(hour, kind) DO UPDATE SET n=n+excluded.n""",
                (hour, kind, n),
            )
        db.execute(
            "DELETE FROM security_counts WHERE hour<?", (int(time.time() // 3600) - KEEP_H,)
        )

    def summary(self):
        """Returns {kind: {text, hour, day}} for the Health section. "hour" is this hour and the last."""
        now = int(time.time() // 3600)
        out = {}
        for kind, (text, _) in KINDS.items():
            day = sum(n for (_, k), n in self.hours.items() if k == kind)
            hour = sum(self.hours.get((h, kind), 0) for h in (now, now - 1))
            out[kind] = {"text": text, "hour": hour, "day": day}
        return out

    def alerts(self):
        """Returns sentences about what is more than usual."""
        out = [
            f"SECURITY: {s['hour']} {s['text']} since the last full hour began."
            for kind, s in self.summary().items()
            if s["hour"] >= KINDS[kind][1]
        ]
        out += [
            f"SECURITY: {site} goes on trying with a token that was revoked."
            for site in sorted(self.names)
        ]
        return out

    # ---- limits -----------------------------------------------------------

    def over(self, key, rate, burst):
        """Takes one from a bucket that fills up again by itself.

        Args:
            key: Whose bucket.
            rate: How many it gains in a second.
            burst: How many it holds.

        Returns:
            Whether it was empty.
        """
        now = time.monotonic()
        left, when = self.buckets.get(key, (burst, now))
        left = min(left + (now - when) * rate, burst)
        self.buckets[key] = [left - 1 if left >= 1 else left, now]
        return left < 1

    def empty(self, key, rate, burst):
        """Returns whether a bucket is empty, without taking anything.

        Args:
            key: Whose bucket.
            rate: How many it gains in a second.
            burst: How many it holds.
        """
        left, when = self.buckets.get(key, (burst, 0))
        return left + (time.monotonic() - when) * rate < 1

    def shut_out(self, address, site):
        """Before the token is looked up: has this one failed too often?

        A receiver whose token was right a moment ago is let through, also if others at the same address
        cause trouble.

        Args:
            address: Network address.
            site: Site ID that the request names.
        """
        if (address, site) in self.good:
            return False
        return self.empty(("site", address, site), FAILS / 60, FAILS) or self.empty(
            ("address", address), FAILS_ADDRESS / 60, FAILS_ADDRESS
        )

    def failed(self, address, site):
        """The token was wrong.

        Args:
            address: Network address.
            site: Site ID that the request names.
        """
        self.good.pop((address, site), None)
        if len(self.buckets) < 50_000:
            self.over(("site", address, site), FAILS / 60, FAILS)
        self.over(("address", address), FAILS_ADDRESS / 60, FAILS_ADDRESS)

    def passed(self, address, site):
        """The token was right.

        Args:
            address: Network address.
            site: Site ID.

        Returns:
            Whether this receiver asks for too much.
        """
        self.good[address, site] = time.monotonic()
        return self.over(("rate", site), SITE_RATE, SITE_BURST)
