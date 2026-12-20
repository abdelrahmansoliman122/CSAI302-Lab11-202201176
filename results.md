# Practice 11 — Results and Design Notes

**Student:** Abdelrahman Ashraf  
**Student ID:** 202201176  
**Submission folder:** `labs/lab11/practice/`

## Test and run evidence

The implementation uses only Python's standard library and does not import course lab modules. The local original test suite was run with:

```bash
python -m unittest -v test_extra.py
python benchmark.py
```

The original test suite contains 10 tests covering LRU order, loader failure/retry, shared exception delivery under single-flight, stale fill invalidation from another instance, learned-index empty/singleton/buffer behavior, the 200,000-key sequential case and probe bound, cross-server `put`, negative TTL expiry, recommendation exclusion, and same-key single-flight. **The course's `test_student.py` was not available in the supplied task context, so it was not modified or run.** Re-run it from the course repository root before uploading.

## Part A — required scenarios

### 1. Cold read followed by a second server reading the same key

Server A checks its L1 and misses, checks the shared L2 and misses, then calls the loader (the slow catalogue database). It writes the value to L2 with `l2_ttl` and to its own L1 with `l1_ttl`. Server B has a cold L1 but finds the shared L2 entry, copies it into its own L1, and does not call its loader. Thus the expected load count is one, and the second server's `last_tier` is `l2`.

### 2. Thirty-two simultaneous requests for one missing key; loader takes 0.2 seconds

With per-key single-flight, one request becomes leader and calls the loader once; the other 31 wait on the same event and receive the same value. The expected database load count is 1 and the load portion of wall time is approximately 0.2 seconds (plus scheduling overhead). Without single-flight, all 32 requests can call the loader, giving 32 database reads and about 6.4 loader-seconds of aggregate work; wall time can still be near 0.2 seconds if all reads run fully in parallel, but database contention can make it worse. If the leader's loader raises, the same exception object is passed to every waiter, nothing is cached, and a later request becomes a new leader and retries the loader.

### 3. Stale-fill race

**With the generation rule:** (1) server A starts a load for key K and records generation 0; (2) server B invalidates K, increments the shared generation to 1, deletes L2, and publishes the invalidation; (3) A's old loader returns; (4) A compares generation 0 with current generation 1 and skips both L2 and L1 writes. A's original caller still receives the value it read, but later callers cannot receive that stale fill from the cache. **Without the rule**, step 4 writes the old value after B's invalidation, resurrecting stale data in the shared cache (and possibly A's L1).

### 4. A nonexistent product is requested 1,000 times

Without negative caching, each request misses both tiers and calls the database: 1,000 database lookups. With negative caching, the first lookup stores `None` for `negative_ttl`, and the remaining requests during that interval are negative-cache hits; normally this is one database lookup rather than 1,000. If the product is created before the negative TTL expires, the cached `None` remains visible until expiry unless the product-creation path calls `invalidate(product_id)` (or `put` with the new product). Creation must therefore publish an invalidation immediately.

## Part B — benchmark and index behavior

`benchmark.py` uses a fixed random seed (20261219), 20,000 keys in each distribution, eps values 8 and 32, and 2,000 sampled successful lookups per run. The `practice_dashboard.html` file contains the same measurements in a compact dashboard. Build and lookup timings are machine-dependent single-run observations; the segment and probe counts are structural measurements.

| Distribution | eps | Segments | Average probes | Maximum probes | log₂(n) |
|---|---:|---:|---:|---:|---:|
| Sequential | 8 | 1 | 5.000 | 5 | 14.288 |
| Sequential | 32 | 1 | 6.998 | 7 | 14.288 |
| Uniform | 8 | 250 | 5.247 | 6 | 14.288 |
| Uniform | 32 | 15 | 7.064 | 8 | 14.288 |
| Lognormal | 8 | 255 | 5.253 | 6 | 14.288 |
| Lognormal | 32 | 34 | 7.061 | 8 | 14.288 |

The sequential distribution is exactly linear, so it needs one segment even at 200,000 keys (the additional required check passed). Uniform and lognormal keys need more segments because their key-to-rank mappings are not globally linear. Raising eps from 8 to 32 reduces segments substantially (250 to 15 for uniform, 255 to 34 for lognormal), at the cost of a wider final search and more probes. Average probes remain around 5–7, below the full binary-search comparison baseline `log₂(20,000) ≈ 14.29`; this is the intended benefit of prediction plus a bounded local search. The probe cap follows `ceil(log₂(2*eps+1))+1` (6 for eps 8 and 8 for eps 32); the eps=0 one-position window is handled with one comparison.

### Learned index compared with a B+tree

This is a conceptual comparison, not a measured head-to-head run: the lab's B+tree source and benchmark API were not included in the supplied files, so no B+tree timing or node-count claim is made. A B+tree is a general dynamic ordered index: point operations are logarithmic in the number of entries with a fan-out-dependent height, and linked leaves make range scans natural. This learned index uses a compact piecewise-linear rank model and then searches a small bounded window; it is especially effective for predictable key distributions and offers a one-segment representation for sequential keys. Its disadvantages are model construction/retraining, a separate insertion buffer, and dependence on a sorted trained set; the B+tree is the more robust choice for continuously changing data and general-purpose ordered operations. The benchmark does not establish that this Python learned index is faster in wall-clock time than the course B+tree.

## Part C — recommender questions

1. For a hand-checkable example, let laptop buyers be `{u1, u2, u3}` and mouse buyers be `{u1, u2}`. Their intersection has 2 users, so `item_similarity(laptop, mouse) = 2 / sqrt(3*2) = 0.816496...`; the implementation returns approximately `0.8164965809`. If the course fixture uses different buyer sets, substitute those exact sets—the course fixture was not supplied here.
2. In a grocery or household-supplies shop, never recommending something already bought can be wrong: customers routinely repurchase milk, coffee, detergent, and other consumables. I would add a repeat-purchase mode that permits owned items when their purchase interval or depletion estimate suggests replenishment, while keeping the default discovery mode exclusion rule.
3. A brand-new user has no owned items, so every collaborative similarity score is zero; the popularity fallback returns the most popular catalogue items (up to `n`). A brand-new item with no interaction rows cannot be recommended by this interaction-only implementation because it is absent from the known item set; content metadata or a cold-start catalogue candidate pool would be needed.
4. Cache recommendations in the two-tier cache under a key such as `("recommendations", user_id, n, interaction_version)`. Invalidate that user's recommendation key after a purchase/rating changes their interaction history, and invalidate affected shared recommendation entries when item popularity or catalogue availability changes; a short TTL is a safety net, not a replacement for event-driven invalidation.
5. The popular-items fallback can amplify **popularity bias** (a feedback loop in which already-popular items receive more exposure and become still more popular). One mitigation is to reserve part of the list for less-exposed but relevant items, or apply a popularity penalty/diversity constraint while retaining relevance.

## Invariants maintained

- `MISSING` is a unique sentinel, so a cached `None` is distinguishable from absence.
- SharedStore protects its data, expiry cleanup, LRU order, subscriber list, and generations with a re-entrant lock; expired entries are purged before capacity decisions.
- L1 is an ordered LRU with per-entry expiry; all cache instances subscribe to the shared invalidation channel.
- Each key has at most one active loader flight per TieredCache instance; different keys use independent flights.
- A load writes only if its captured generation still matches the shared generation. `put` and `invalidate` increment that generation.
- Trained keys are sorted and distinct; each model segment's rounded prediction is within eps of every trained rank it covers. Buffer keys are sorted, unique, and excluded from `lookup` until a rebuild.
- Recommender buyer sets deduplicate repeated `(user, item)` pairs; a user's owned items are removed from the candidate set.

## Known simplifications and limitations

- This is an in-process shared-store simulation; it does not provide cross-process/network durability or distributed locking.
- The cache protocol assumes the injected store is this `SharedStore` implementation because generation checks use its private generation methods.
- `publish` invokes callbacks in registration order; callbacks are expected to be small invalidation handlers.
- LearnedIndex uses recursive greedy splitting at the worst rank error. It guarantees the stated rank bound, but it does not prove a globally minimum segment count. Model construction scans candidate spans and is intended for the practice workload, not a highly optimized production index.
- The insertion buffer is merged and rebuilt at `buffer_limit`; there is no deletion API.
- Recommendation tie-breaking uses the string form of item names. No item metadata, time decay, category diversity, or explicit cold-start content model is included.
- Public `test_student.py`, course B+tree implementation, and the exact course recommender fixture were not supplied in the conversation; those course-specific validations remain to be run locally.
