"""Reproducible seeded LearnedIndex benchmark; writes practice_dashboard.html."""
import random, time, math, json
from student import LearnedIndex

def datasets(n=20000):
    rng = random.Random(20261219)
    sequential = list(range(n))
    uniform = sorted(rng.sample(range(0, n*100), n))
    # Integer lognormal keys, deduplicated then replenished to n.
    vals = set()
    while len(vals) < n:
        vals.add(int(rng.lognormvariate(8.0, 1.15) * 100))
    lognormal = sorted(vals)
    return {'Sequential': sequential, 'Uniform': uniform, 'Lognormal': lognormal}

def run():
    rows=[]
    for name, keys in datasets().items():
        for eps in (8, 32):
            t0=time.perf_counter(); ix=LearnedIndex(keys, eps=eps); build=time.perf_counter()-t0
            sample=keys[::max(1,len(keys)//2000)]
            probes=[]; t0=time.perf_counter()
            for k in sample:
                pos=ix.lookup(k)
                if pos is None or keys[pos] != k: raise AssertionError((name,eps,k,pos))
                probes.append(ix.last_probes)
            elapsed=time.perf_counter()-t0
            rows.append({'distribution':name,'n':len(keys),'eps':eps,'segments':len(ix.segments),
                         'avg_probes':round(sum(probes)/len(probes),3),
                         'max_probes':max(probes),'binary_log2_n':round(math.log2(len(keys)),3),
                         'build_ms':round(build*1000,2),'lookup_us':round(elapsed/len(sample)*1e6,2),
                         'sample_size':len(sample)})
    # Required large sequential sanity check.
    large=LearnedIndex(range(200000), eps=32)
    assert len(large.segments)==1
    payload=json.dumps(rows, indent=2)
    with open('benchmark_results.json','w') as f: f.write(payload+'\n')
    html='''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Practice 11 Benchmark Dashboard</title><style>body{font:15px system-ui;margin:32px auto;max-width:1100px;padding:0 18px;color:#172033}h1{margin-bottom:4px}.muted{color:#667085}table{border-collapse:collapse;width:100%;margin:22px 0}th,td{padding:10px;border-bottom:1px solid #d8dee8;text-align:right}th:first-child,td:first-child{text-align:left}th{background:#f2f5f9} .cards{display:flex;gap:12px;flex-wrap:wrap}.card{border:1px solid #d8dee8;border-radius:10px;padding:14px 18px;min-width:190px}.big{font-size:25px;font-weight:700}</style></head><body><h1>Practice 11 — Learned Index Benchmark</h1><p class="muted">Abdelrahman Ashraf · 202201176 · Seed 20261219 · 20,000 keys per distribution · 2,000 sampled lookups per run</p><div class="cards"><div class="card"><div class="muted">Large sequential check</div><div class="big">1 segment</div><div>200,000 keys, eps=32</div></div><div class="card"><div class="muted">Distributions</div><div class="big">3</div><div>Sequential · Uniform · Lognormal</div></div><div class="card"><div class="muted">Error bounds</div><div class="big">8 and 32</div><div>Rank positions</div></div></div><table><thead><tr><th>Distribution</th><th>n</th><th>eps</th><th>Segments</th><th>Avg probes</th><th>Max probes</th><th>log₂(n)</th><th>Build ms</th><th>Lookup µs</th></tr></thead><tbody>'''
    for r in rows:
        html += '<tr>'+''.join(f'<td>{r[k]}</td>' for k in ('distribution','n','eps','segments','avg_probes','max_probes','binary_log2_n','build_ms','lookup_us'))+'</tr>'
    html+='''</tbody></table><p class="muted">Probe counts are the comparisons performed by the bounded lower-bound search and final equality check. Timings are single-run measurements and are machine-dependent; use them as observations, not universal performance claims.</p></body></html>'''
    with open('practice_dashboard.html','w') as f: f.write(html)
    print(payload)
if __name__=='__main__': run()
