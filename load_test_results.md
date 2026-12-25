# PluckURL Load Test & Caching Benchmark Results

**Command:**
```bash
python load_test.py --base-url http://127.0.0.1:8765 --concurrency 200
```
**Environment:** Gunicorn (`--workers 1 --threads 8`), Django 5.2.20, SQLite + LocMemCache.

## 1. Competing Alias Creation (200 Simultaneous Requests)
- **Alias:** `race_ad009e33`
- **Total Requests:** `200`
- **Created (`201`):** `1`
- **Conflicts (`409`):** `199`
- **Unexpected Errors:** `0`

**Safeguard:** `ShortLink.short_code` has a database-level `UNIQUE` constraint wrapped in `transaction.atomic()`, catching `IntegrityError` to return `409 Conflict` cleanly.

## 2. Redirect Latency: Uncached vs. Cached (200 Simultaneous Requests)
| Metric | Without Cache (`?nocache=1`) | With Cache (`X-Cache: HIT`) | Improvement |
|---|---:|---:|---:|
| Total Requests | 200 | 200 | — |
| Successful `302` | 200 | 200 | 100% |
| Cache Hits | 0 | 200 | 100% hit rate |
| Average Latency | 110.85 ms | 88.78 ms | -19.9% |
| p95 Latency | 184.55 ms | 127.79 ms | -30.8% |

## 3. Click Tracking Integrity
- **Expected Clicks:** `401` (200 uncached + 1 warmup + 200 cached)
- **Recorded Clicks:** `401`
- **Lost or Double-Counted Clicks:** `0`

**Safeguard:** Atomic `F("click_count") + 1` SQL updates prevent lost updates under concurrent load.
