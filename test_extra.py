"""Original regression tests for Practice 11. Run: python -m unittest -v test_extra"""
import threading
import time
import unittest
from student import SharedStore, TieredCache, LearnedIndex, MISSING, recommend

class FakeClock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t
    def advance(self, x): self.t += x

class Practice11ExtraTests(unittest.TestCase):
    def test_shared_store_lru_eviction_order(self):
        c = FakeClock(); s = SharedStore(max_keys=2, clock=c)
        s.set('a', 1); s.set('b', 2); self.assertEqual(s.get('a'), 1)
        s.set('c', 3)
        self.assertIs(s.get('b'), MISSING)
        self.assertEqual(s.get('a'), 1); self.assertEqual(s.get('c'), 3)

    def test_loader_failure_then_success_is_not_cached(self):
        s = SharedStore(); calls = [0]
        def loader(k):
            calls[0] += 1
            if calls[0] == 1: raise ValueError('temporary')
            return 'ok'
        cache = TieredCache(loader, s)
        with self.assertRaisesRegex(ValueError, 'temporary'): cache.get('x')
        self.assertEqual(cache.get('x'), 'ok')
        self.assertEqual(calls[0], 2)

    def test_stale_fill_invalidated_from_other_instance(self):
        s = SharedStore(); started = threading.Event(); finish = threading.Event(); result = []
        def slow(k):
            started.set(); finish.wait(2); return 'old'
        a = TieredCache(slow, s); b = TieredCache(lambda k: 'fresh', s)
        t = threading.Thread(target=lambda: result.append(a.get('sku')))
        t.start(); self.assertTrue(started.wait(1))
        b.invalidate('sku'); finish.set(); t.join(2)
        self.assertEqual(result, ['old'])
        self.assertEqual(b.get('sku'), 'fresh')

    def test_learned_index_empty_singleton_and_buffer(self):
        ix = LearnedIndex([], eps=2); self.assertIsNone(ix.lookup(4)); self.assertEqual(ix.range(0, 9), [])
        ix = LearnedIndex([10], eps=0, buffer_limit=3)
        self.assertEqual(ix.lookup(10), 0); ix.insert(11); ix.insert(11)
        self.assertEqual(len(ix), 2); self.assertTrue(ix.contains(11)); self.assertIsNone(ix.lookup(11))
        ix.insert(12); ix.insert(13); self.assertEqual(ix.retrains, 1)
        self.assertEqual(ix.range(10, 14), [10, 11, 12, 13])

    def test_put_on_one_server_visible_on_another(self):
        s = SharedStore(); a = TieredCache(lambda k: 'loader-a', s); b = TieredCache(lambda k: 'loader-b', s)
        self.assertEqual(b.get('p'), 'loader-b')
        a.put('p', 'new-value')
        self.assertEqual(b.get('p'), 'new-value')

    def test_single_flight_same_key(self):
        s = SharedStore(); calls = [0]; gate = threading.Event(); out = []
        def load(k): calls[0] += 1; time.sleep(.08); return 9
        cache = TieredCache(load, s)
        ts = [threading.Thread(target=lambda: out.append(cache.get('same'))) for _ in range(16)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(calls[0], 1); self.assertEqual(out, [9]*16)

    def test_expired_negative_entry_is_reloaded(self):
        c = FakeClock(); s = SharedStore(clock=c); calls = [0]
        def load(k): calls[0] += 1; return None
        cache = TieredCache(load, s, clock=c, negative_ttl=3)
        self.assertIsNone(cache.get('missing')); self.assertIsNone(cache.get('missing'))
        self.assertEqual(calls[0], 1); c.advance(4); self.assertIsNone(cache.get('missing'))
        self.assertEqual(calls[0], 2)


    def test_all_waiters_receive_loader_exception_and_retry_works(self):
        s = SharedStore(); started = threading.Event(); release = threading.Event(); calls = [0]; errors = []
        def loader(k):
            calls[0] += 1; started.set(); release.wait(2); raise RuntimeError('shared failure')
        cache = TieredCache(loader, s)
        def worker():
            try: cache.get('bad')
            except Exception as exc: errors.append(exc)
        ts = [threading.Thread(target=worker) for _ in range(12)]
        [t.start() for t in ts]; self.assertTrue(started.wait(1)); time.sleep(.03); release.set()
        [t.join(2) for t in ts]
        self.assertEqual(calls[0], 1); self.assertEqual(len(errors), 12)
        self.assertTrue(all(e is errors[0] for e in errors))

    def test_large_sequential_index_is_one_segment_and_probe_bound(self):
        ix = LearnedIndex(range(200000), eps=32)
        self.assertEqual(len(ix.segments), 1)
        for key in (0, 1, 12345, 199999):
            self.assertEqual(ix.lookup(key), key)
            self.assertLessEqual(ix.last_probes, 8)

    def test_recommendation_excludes_owned_items(self):
        interactions = [('u1','laptop'),('u2','laptop'),('u1','mouse'),('u2','mouse'),('u3','keyboard')]
        self.assertNotIn('laptop', recommend(interactions, 'u1', n=5))

if __name__ == '__main__': unittest.main()
