"""Practice 11: cached catalogue service, learned index, and recommender.
Student: Abdelrahman Ashraf (202201176)
Standard-library only; deliberately independent of course lab modules.
"""
from collections import OrderedDict, defaultdict
from threading import RLock, Event
from bisect import bisect_left, bisect_right
from math import sqrt, ceil, log2

class _Missing:
    def __repr__(self): return "MISSING"
MISSING = _Missing()


def _now(clock):
    return clock() if callable(clock) else clock.time()


class SharedStore:
    """Thread-safe L2 store. clock is an injected callable returning seconds."""
    def __init__(self, max_keys=None, clock=None):
        self.max_keys = max_keys
        self.clock = clock or __import__('time').monotonic
        self._data = OrderedDict()  # key -> (value, expires_at or None)
        self._lock = RLock()
        self._subscribers = []
        self._versions = defaultdict(int)

    def _purge_expired(self):
        now = _now(self.clock)
        for key, (_, expiry) in list(self._data.items()):
            if expiry is not None and expiry <= now:
                del self._data[key]

    def set(self, key, value, ttl=None):
        with self._lock:
            self._purge_expired()
            expiry = None if ttl is None else _now(self.clock) + max(0, ttl)
            if key in self._data:
                del self._data[key]
            elif self.max_keys is not None and self.max_keys >= 0 and len(self._data) >= self.max_keys:
                if self.max_keys == 0:
                    return
                self._data.popitem(last=False)
            self._data[key] = (value, expiry)

    def get(self, key):
        with self._lock:
            self._purge_expired()
            if key not in self._data:
                return MISSING
            value, expiry = self._data.pop(key)
            self._data[key] = (value, expiry)
            return value

    def delete(self, key):
        with self._lock:
            self._purge_expired()
            return self._data.pop(key, None) is not None

    def subscribe(self, callback):
        with self._lock:
            self._subscribers.append(callback)

    def publish(self, message):
        with self._lock:
            callbacks = tuple(self._subscribers)
        first_error = None
        for callback in callbacks:
            try:
                callback(message)
            except BaseException as exc:
                if first_error is None: first_error = exc
        if first_error is not None:
            raise first_error

    def _version(self, key):
        with self._lock:
            return self._versions[key]

    def _bump(self, key):
        with self._lock:
            self._versions[key] += 1
            return self._versions[key]

    def _set_if_version(self, key, value, ttl, expected):
        with self._lock:
            if self._versions[key] != expected:
                return False
            self.set(key, value, ttl)
            return self._versions[key] == expected


class _Flight:
    def __init__(self, version):
        self.version = version
        self.event = Event()
        self.value = MISSING
        self.error = None


class TieredCache:
    def __init__(self, loader, store, clock=None, l1_size=128, l1_ttl=5.0,
                 l2_ttl=60.0, negative_ttl=10.0):
        self.loader, self.store = loader, store
        self.clock = clock or store.clock
        self.l1_size, self.l1_ttl = max(0, l1_size), l1_ttl
        self.l2_ttl, self.negative_ttl = l2_ttl, negative_ttl
        self._l1 = OrderedDict()  # key -> (value, expiry, generation)
        self._lock = RLock()
        self._flights = {}
        self._stats = dict(l1_hits=0, l2_hits=0, loads=0, negative_hits=0)
        self.last_tier = None
        self.store.subscribe(self._on_message)

    @property
    def stats(self):
        with self._lock: return dict(self._stats)

    def _on_message(self, message):
        if isinstance(message, tuple) and len(message) == 2 and message[0] == 'invalidate':
            with self._lock: self._l1.pop(message[1], None)

    def _l1_get(self, key):
        now = _now(self.clock)
        with self._lock:
            item = self._l1.get(key)
            if item is None: return MISSING
            value, expiry, version = item
            if expiry <= now or version != self.store._version(key):
                self._l1.pop(key, None)
                return MISSING
            self._l1.move_to_end(key)
            self._stats['l1_hits'] += 1
            if value is None: self._stats['negative_hits'] += 1
            self.last_tier = 'l1'
            return value

    def _l1_set(self, key, value, version, ttl):
        if self.l1_size == 0: return
        with self._lock:
            self._l1.pop(key, None)
            self._l1[key] = (value, _now(self.clock) + max(0, ttl), version)
            while len(self._l1) > self.l1_size: self._l1.popitem(last=False)

    def get(self, key):
        value = self._l1_get(key)
        if value is not MISSING: return value
        version = self.store._version(key)
        value = self.store.get(key)
        if value is not MISSING:
            with self._lock:
                self._stats['l2_hits'] += 1
                if value is None: self._stats['negative_hits'] += 1
                self.last_tier = 'l2'
            ttl = self.negative_ttl if value is None else self.l1_ttl
            self._l1_set(key, value, version, ttl)
            return value

        # Per-key single-flight; different keys have independent Events.
        with self._lock:
            flight = self._flights.get(key)
            if flight is None:
                flight = _Flight(version)
                self._flights[key] = flight
                leader = True
            else:
                leader = False
        if not leader:
            flight.event.wait()
            if flight.error is not None: raise flight.error
            return flight.value

        try:
            with self._lock:
                self._stats['loads'] += 1
                self.last_tier = 'loader'
            loaded = self.loader(key)
            flight.value = loaded
            # A write is allowed only if no invalidation/put occurred during load.
            if self.store._version(key) == flight.version:
                ttl = self.negative_ttl if loaded is None else self.l2_ttl
                if self.store._set_if_version(key, loaded, ttl, flight.version):
                    self._l1_set(key, loaded, flight.version,
                                 self.negative_ttl if loaded is None else self.l1_ttl)
                    if self.store._version(key) != flight.version:
                        with self._lock: self._l1.pop(key, None)
            return loaded
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._lock:
                self._flights.pop(key, None)
                flight.event.set()

    def invalidate(self, key):
        self.store._bump(key)
        self.store.delete(key)
        with self._lock: self._l1.pop(key, None)
        self.store.publish(('invalidate', key))

    def put(self, key, value):
        version = self.store._bump(key)
        ttl = self.negative_ttl if value is None else self.l2_ttl
        if not self.store._set_if_version(key, value, ttl, version):
            return
        with self._lock: self._l1.pop(key, None)
        self.store.publish(('invalidate', key))
        self._l1_set(key, value, version, self.negative_ttl if value is None else self.l1_ttl)
        if self.store._version(key) != version:
            with self._lock: self._l1.pop(key, None)


class LearnedIndex:
    """Piecewise-linear rank model with a sorted insertion buffer."""
    def __init__(self, keys, eps=32, buffer_limit=256):
        self.eps = max(0, int(eps))
        self.buffer_limit = max(1, int(buffer_limit))
        self.keys = sorted(set(keys))
        if any(not isinstance(k, int) for k in self.keys):
            raise TypeError('LearnedIndex keys must be integers')
        self.buffer = []
        self.retrains = 0
        self.last_probes = 0
        self._build_segments()

    def _build_segments(self):
        self.segments = []
        n = len(self.keys)
        if not n: return
        # Recursively split only where endpoint interpolation violates eps.
        def split(lo, hi):
            if lo == hi:
                self.segments.append((self.keys[lo], self.keys[lo], lo, 0.0))
                return
            x0, x1 = self.keys[lo], self.keys[hi]
            slope = (hi - lo) / (x1 - x0) if x1 != x0 else 0.0
            worst_i, worst_err = None, self.eps
            for i in range(lo + 1, hi):
                pred = lo + (self.keys[i] - x0) * slope
                err = abs(int(round(pred)) - i)
                if err > worst_err:
                    worst_err, worst_i = err, i
            if worst_i is None:
                self.segments.append((x0, x1, lo, slope))
            else:
                split(lo, worst_i)
                split(worst_i, hi)
        split(0, n - 1)

    def predict(self, key):
        if not self.keys: return 0
        starts = [s[0] for s in self.segments]
        i = max(0, bisect_right(starts, key) - 1)
        x0, x1, y0, slope = self.segments[i]
        if key <= x0: return int(y0)
        if key >= x1: return int(round(y0 + (x1 - x0) * slope))
        return int(round(y0 + (key - x0) * slope))

    def lookup(self, key):
        self.last_probes = 0
        if not self.keys: return None
        p = int(round(self.predict(key)))
        lo, hi = max(0, p - self.eps), min(len(self.keys), p + self.eps + 1)
        # Search only the certified prediction window.
        if hi - lo == 1:
            self.last_probes = 1
            return lo if self.keys[lo] == key else None
        left, right = lo, hi
        while left < right:
            mid = (left + right) // 2
            self.last_probes += 1
            if self.keys[mid] < key: left = mid + 1
            else: right = mid
        if left < hi:
            self.last_probes += 1
            if self.keys[left] == key: return left
        return None

    def insert(self, key):
        if not isinstance(key, int): raise TypeError('LearnedIndex keys must be integers')
        if self.contains(key): return
        self.buffer.insert(bisect_left(self.buffer, key), key)
        if len(self.buffer) >= self.buffer_limit:
            self.keys = sorted(self.keys + self.buffer)
            self.buffer.clear()
            self.retrains += 1
            self._build_segments()

    def contains(self, key):
        i = bisect_left(self.buffer, key)
        if i < len(self.buffer) and self.buffer[i] == key: return True
        return self.lookup(key) is not None

    def range(self, lo, hi):
        a = self.keys[bisect_left(self.keys, lo):bisect_left(self.keys, hi)]
        b = self.buffer[bisect_left(self.buffer, lo):bisect_left(self.buffer, hi)]
        out, i, j = [], 0, 0
        while i < len(a) and j < len(b):
            if a[i] <= b[j]: out.append(a[i]); i += 1
            else: out.append(b[j]); j += 1
        return out + a[i:] + b[j:]

    def __len__(self): return len(self.keys) + len(self.buffer)


def _buyer_sets(interactions):
    buyers = defaultdict(set)
    for user, item in interactions: buyers[item].add(user)
    return buyers


def item_similarity(interactions, a, b):
    buyers = _buyer_sets(interactions)
    if a == b: return 1.0
    aa, bb = buyers.get(a, set()), buyers.get(b, set())
    if not aa or not bb: return 0.0
    return len(aa & bb) / sqrt(len(aa) * len(bb))


def recommend(interactions, user, n=5):
    buyers = _buyer_sets(interactions)
    owned = {item for u, item in interactions if u == user}
    popularity = {item: len(users) for item, users in buyers.items()}
    candidates = set(buyers) - owned
    scores = {}
    for candidate in candidates:
        score = sum(len(buyers[candidate] & buyers[item]) /
                    sqrt(len(buyers[candidate]) * len(buyers[item]))
                    for item in owned if buyers.get(item) and buyers[candidate])
        if score > 0: scores[candidate] = score
    ranked = sorted(scores, key=lambda x: (-scores[x], str(x)))
    if len(ranked) < n:
        used = set(ranked)
        fallback = sorted((x for x in candidates if x not in used),
                          key=lambda x: (-popularity[x], str(x)))
        ranked.extend(fallback[:max(0, n-len(ranked))])
    return ranked[:max(0, n)]
