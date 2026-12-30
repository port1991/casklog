#!/usr/bin/env python3
"""Compare casklog with SQLite and Python dbm on the same workload.

Usage: python3 bench/compare.py [N] [RUNS]
Each engine stores N keys ("key:00000000"...) with a 100-byte value, overwrites
all N keys, reads all N keys in order, reads N keys in a fixed pseudo-random
order, then (where supported) compacts. Timings are wall-clock seconds.
"""
import dbm
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

N = int(sys.argv[1]) if len(sys.argv) > 1 else 100000
RUNS = int(sys.argv[2]) if len(sys.argv) > 2 else 3
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(HERE, "casklog")
VALUE = b"x" * 100
KEYS = [f"key:{i:08d}".encode() for i in range(N)]


def order():
    state = 88172645463325252
    mask = (1 << 64) - 1
    out = []
    for _ in range(N):
        state ^= (state << 13) & mask
        state ^= state >> 7
        state ^= (state << 17) & mask
        out.append(state % N)
    return out


ORDER = order()


def size_of(path):
    total = 0
    for suffix in ("", "-wal", "-journal", ".db", ".dir", ".pag", ".dat"):
        p = path + suffix
        if os.path.exists(p):
            total += os.path.getsize(p)
    return total


def bench_sqlite(path, synchronous, journal):
    con = sqlite3.connect(path, isolation_level=None)
    con.execute(f"PRAGMA journal_mode={journal}")
    con.execute(f"PRAGMA synchronous={synchronous}")
    con.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v BLOB) WITHOUT ROWID")
    sql = "INSERT OR REPLACE INTO kv VALUES (?, ?)"
    t0 = time.perf_counter()
    con.execute("BEGIN")
    con.executemany(sql, zip(KEYS, [VALUE] * N))
    con.execute("COMMIT")
    t1 = time.perf_counter()
    con.execute("BEGIN")
    con.executemany(sql, zip(KEYS, [VALUE] * N))
    con.execute("COMMIT")
    t2 = time.perf_counter()
    get = "SELECT v FROM kv WHERE k = ?"
    found = 0
    for k in KEYS:
        if con.execute(get, (k,)).fetchone() is not None:
            found += 1
    t3 = time.perf_counter()
    for i in ORDER:
        if con.execute(get, (KEYS[i],)).fetchone() is not None:
            found += 1
    t4 = time.perf_counter()
    before = size_of(path)
    con.execute("VACUUM")
    t5 = time.perf_counter()
    con.close()
    assert found == 2 * N
    return dict(put=t1 - t0, overwrite=t2 - t1, seq=t3 - t2, rnd=t4 - t3,
                compact=t5 - t4, before=before, after=size_of(path))


def bench_sqlite_autocommit(path):
    """One committed transaction per write, like one casklog CLI/library put."""
    con = sqlite3.connect(path, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    con.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v BLOB) WITHOUT ROWID")
    sql = "INSERT OR REPLACE INTO kv VALUES (?, ?)"
    t0 = time.perf_counter()
    for k in KEYS:
        con.execute(sql, (k, VALUE))
    t1 = time.perf_counter()
    for k in KEYS:
        con.execute(sql, (k, VALUE))
    t2 = time.perf_counter()
    found = 0
    for k in KEYS:
        if con.execute("SELECT v FROM kv WHERE k = ?", (k,)).fetchone() is not None:
            found += 1
    t3 = time.perf_counter()
    for i in ORDER:
        if con.execute("SELECT v FROM kv WHERE k = ?", (KEYS[i],)).fetchone() is not None:
            found += 1
    t4 = time.perf_counter()
    con.close()
    assert found == 2 * N
    return dict(put=t1 - t0, overwrite=t2 - t1, seq=t3 - t2, rnd=t4 - t3,
                compact=None, before=size_of(path), after=None)


def bench_dbm(path):
    d = dbm.open(path, "n")
    t0 = time.perf_counter()
    for k in KEYS:
        d[k] = VALUE
    t1 = time.perf_counter()
    for k in KEYS:
        d[k] = VALUE
    t2 = time.perf_counter()
    found = 0
    for k in KEYS:
        if k in d:
            found += 1
    t3 = time.perf_counter()
    for i in ORDER:
        if KEYS[i] in d:
            found += 1
    t4 = time.perf_counter()
    d.close()
    assert found == 2 * N
    s = size_of(path)
    return dict(put=t1 - t0, overwrite=t2 - t1, seq=t3 - t2, rnd=t4 - t3,
                compact=None, before=s, after=None)


def bench_casklog(path, sync):
    cmd = [BIN] + ([] if sync else ["--no-sync"]) + [path, "bench", str(N)]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    res = {}
    for line in out.splitlines():
        name, rest = line.split(":", 1)
        if name in ("put", "overwrite", "get sequential", "get random"):
            res[{"get sequential": "seq", "get random": "rnd"}.get(name, name)] = float(rest.split("ms")[0]) / 1000
        elif name == "compact":
            ms, sizes = rest.split(" ms, ")
            res["compact"] = float(ms) / 1000
            b, a = sizes.replace(" bytes", "").split(" -> ")
            res["before"], res["after"] = int(b), int(a)
    return res


def main():
    engines = [
        ("casklog (fsync each write)", lambda p: bench_casklog(p, True)),
        ("casklog --no-sync", lambda p: bench_casklog(p, False)),
        ("sqlite3 rollback journal, synchronous=FULL", lambda p: bench_sqlite(p, "FULL", "DELETE")),
        ("sqlite3 WAL, synchronous=FULL", lambda p: bench_sqlite(p, "FULL", "WAL")),
        ("sqlite3 WAL, synchronous=NORMAL", lambda p: bench_sqlite(p, "NORMAL", "WAL")),
        ("sqlite3 WAL, synchronous=FULL, one commit per write", bench_sqlite_autocommit),
        ("dbm (dbm.sqlite3)", bench_dbm),
    ]
    try:
        backend = dbm.open(os.path.join(tempfile.gettempdir(), "casklog-dbm-probe"), "n")
        name = type(backend).__module__
        backend.close()
    finally:
        for s in ("", ".db", ".dir", ".pag", ".dat"):
            q = os.path.join(tempfile.gettempdir(), "casklog-dbm-probe") + s
            if os.path.exists(q):
                os.remove(q)
    engines[-1] = ("dbm (" + name + ")", bench_dbm)
    print(f"N={N}, runs={RUNS}, value=100 bytes, sqlite {sqlite3.sqlite_version}, python {sys.version.split()[0]}")
    print("| engine | put ops/s | overwrite ops/s | get seq ops/s | get random ops/s | compact ms | bytes before -> after |")
    print("|---|---:|---:|---:|---:|---:|---:|")
    for label, fn in engines:
        results = []
        for _ in range(RUNS):
            d = tempfile.mkdtemp(prefix="casklog-bench-")
            try:
                results.append(fn(os.path.join(d, "db")))
            finally:
                shutil.rmtree(d)
        med = lambda key: statistics.median(r[key] for r in results)
        rate = lambda key: f"{N / med(key):,.0f}"
        comp = "-" if results[0]["compact"] is None else f"{med('compact') * 1000:,.0f}"
        after = "-" if results[0]["after"] is None else f"{results[0]['after']:,}"
        print(f"| {label} | {rate('put')} | {rate('overwrite')} | {rate('seq')} | {rate('rnd')} | {comp} | {results[0]['before']:,} -> {after} |")


if __name__ == "__main__":
    main()
