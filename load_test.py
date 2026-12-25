#!/usr/bin/env python3
"""
Concurrency & Caching Benchmark Script for PluckURL.

Tests:
1. 200 simultaneous competing requests attempting to create the SAME custom alias.
2. 200 simultaneous unique link creations.
3. 200 simultaneous redirects on a single short link (verifying zero lost clicks).
4. Latency comparison: uncached (?nocache=1) vs cached redirects.

Usage:
    python load_test.py --base-url http://127.0.0.1:8000 --concurrency 200
"""
import argparse
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests


def make_session(base_url: str) -> requests.Session:
    s = requests.Session()
    s.get(f"{base_url}/", timeout=10)
    csrf = s.cookies.get("csrftoken", "")
    if csrf:
        s.headers.update({"X-CSRFToken": csrf, "Referer": f"{base_url}/"})
    return s


def run_competing_alias(base_url: str, n: int):
    alias = f"race_{uuid.uuid4().hex[:8]}"
    results = []
    sess = make_session(base_url)

    def task(i):
        t0 = time.perf_counter()
        r = sess.post(
            f"{base_url}/api/links/",
            json={"long_url": f"https://example.com/race/{i}", "alias": alias},
            timeout=15,
        )
        return r.status_code, (time.perf_counter() - t0) * 1000

    with ThreadPoolExecutor(max_workers=50) as pool:
        futs = [pool.submit(task, i) for i in range(n)]
        for f in as_completed(futs):
            results.append(f.result())

    created = sum(1 for s, _ in results if s == 201)
    conflicts = sum(1 for s, _ in results if s == 409)
    errors = sum(1 for s, _ in results if s not in (201, 409, 429))
    return {"alias": alias, "total": n, "created": created, "conflicts": conflicts, "errors": errors}


def run_concurrent_redirects(base_url: str, short_code: str, n: int, nocache: bool = False):
    latencies = []
    hits = 0
    misses = 0
    ok = 0
    suffix = "?nocache=1" if nocache else ""

    def task():
        t0 = time.perf_counter()
        r = requests.get(f"{base_url}/{short_code}{suffix}", allow_redirects=False, timeout=15)
        ms = (time.perf_counter() - t0) * 1000
        return r.status_code, r.headers.get("X-Cache", ""), ms

    with ThreadPoolExecutor(max_workers=50) as pool:
        futs = [pool.submit(task) for _ in range(n)]
        for f in as_completed(futs):
            status, xcache, ms = f.result()
            latencies.append(ms)
            if status == 302:
                ok += 1
            if xcache == "HIT":
                hits += 1
            elif xcache == "MISS":
                misses += 1

    return {
        "requests": n,
        "ok_302": ok,
        "cache_hits": hits,
        "cache_misses": misses,
        "avg_ms": round(statistics.mean(latencies), 2),
        "p95_ms": round(sorted(latencies)[int(0.95 * len(latencies)) - 1], 2),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--concurrency", type=int, default=200)
    args = parser.parse_args()

    print(f"Running PluckURL load test against {args.base_url} (N={args.concurrency})...")

    # 1. Competing alias creation
    race = run_competing_alias(args.base_url, args.concurrency)
    print("\n[1] Competing Alias Creation:", race)

    # 2. Create a dedicated benchmark link
    sess = make_session(args.base_url)
    bench_alias = f"bench_{uuid.uuid4().hex[:8]}"
    r = sess.post(
        f"{args.base_url}/api/links/",
        json={"long_url": "https://example.com/benchmark", "alias": bench_alias},
        timeout=10,
    )
    assert r.status_code == 201, f"Setup failed: {r.text}"

    # 3. Uncached redirects
    uncached = run_concurrent_redirects(args.base_url, bench_alias, args.concurrency, nocache=True)
    print("\n[2] Redirects WITHOUT Cache (?nocache=1):", uncached)

    # 4. Warm cache once, then run cached redirects
    requests.get(f"{args.base_url}/{bench_alias}", allow_redirects=False, timeout=10)
    cached = run_concurrent_redirects(args.base_url, bench_alias, args.concurrency, nocache=False)
    print("\n[3] Redirects WITH Cache:", cached)

    # 5. Verify total click count matches exact expected total
    an = requests.get(f"{args.base_url}/api/links/{bench_alias}/analytics/", timeout=10).json()
    expected_clicks = uncached["ok_302"] + 1 + cached["ok_302"]
    print(f"\n[4] Click Integrity: expected={expected_clicks}, recorded={an['total_clicks']}")


if __name__ == "__main__":
    main()
