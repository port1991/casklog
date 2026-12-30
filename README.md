# casklog

[![CI](https://github.com/port1991/casklog/actions/workflows/ci.yml/badge.svg)](https://github.com/port1991/casklog/actions/workflows/ci.yml)

A small embedded key-value database with a command-line interface. Data lives in one append-only log file, every record carries a CRC-32 checksum, and opening the database rebuilds an in-memory index and discards a torn or corrupt tail.

casklog is an independent project by zatoshi.dev, built with the Blood programming language. It is not affiliated with or endorsed by the Blood project.

## Features

- **Append-only log.** Every \`put\` and \`delete\` appends one record; nothing already written is modified in place.
- **Checksums.** Each record stores a CRC-32 of its contents.
- **Crash recovery.** On open, records are replayed in order. At the first incomplete record, bad checksum, invalid length or invalid UTF-8, replay stops and the file is truncated to the end of the last good record. A warning on standard error reports how many bytes were dropped.
- **Tombstone deletes.** A delete appends a tombstone record, so the deletion survives restarts.
- **Compaction.** \`compact\` writes the newest record of each live key to a temporary file, syncs it and renames it over the database, so a crash during compaction leaves either the old or the new file.
- **Exclusive lock.** The database file is locked while open, so a second casklog process fails with a clear error instead of interleaving writes.
- **Durability.** By default every write is followed by \`fsync\`. \`--no-sync\` skips it for faster bulk loads.
- **JSON Lines import and export** for backups and moving data.
- **Built-in benchmark** (\`bench\`).

## Related projects

The design is the classic log-structured key-value store (Bitcask style). Other Blood projects work in nearby areas, for example [bsqlite](https://github.com/anomalyco/blood/tree/dev/apps/bsqlite) among Blood's official apps, and community stores such as [brd651/Blood-storage-ext](https://github.com/brd651/Blood-storage-ext). casklog is written independently and is not a wrapper around any of them.

## Install

Install Blood 0.0.26:

~~~sh
curl -fsSL https://blood-lang.org/install.sh | sh -s -- --version 0.0.26
~~~

Then build:

~~~sh
git clone https://github.com/port1991/casklog
cd casklog
blood pkg fetch
blood build casklog.main -o casklog
~~~

## Usage

~~~
usage: casklog [OPTIONS] DB COMMAND [ARGS...]

Commands:
  put KEY VALUE        store VALUE under KEY (use '-' as VALUE to read it from standard input)
  get KEY              print the value; exit 1 if KEY is missing
  delete KEY           delete KEY; exit 1 if KEY is missing
  exists KEY           exit 0 if KEY exists, 1 if not
  list [PREFIX]        print live keys, sorted, optionally filtered by PREFIX
  scan [PREFIX]        print live keys and values as KEY<TAB>VALUE
  compact              rewrite the log, dropping overwritten and deleted records
  stats                show key count, record count, file size and live size
  export [FILE]        write all pairs as JSON Lines (default: standard output)
  import [FILE]        read JSON Lines {"key":...,"value":...} and store them (default: standard input)
  verify               check every record's checksum and report the result
  bench [N]            time N puts, N overwrites, N gets and N random gets (default 100000)

Options:
      --no-sync        do not fsync after each write (faster, less durable)
  -h, --help           show this help
  -V, --version        show version

Exit codes: 0 ok, 1 missing key or failed verification, 2 usage, I/O or data error.
~~~

## Demo

Real output from a run on Linux:

~~~
$ casklog app.db put user:1 Alice
$ casklog app.db put user:2 Bob
$ casklog app.db put user:3 Carol
$ casklog app.db put config:theme dark
$ casklog app.db put user:2 'Bob B.'
$ casklog app.db delete user:3
$ casklog app.db get user:2
Bob B.
$ casklog app.db get user:3
$ echo $?
1
$ casklog app.db scan user:
user:1	Alice
user:2	Bob B.
$ casklog app.db stats
keys: 3
records: 6
stale records: 3
file bytes: 151
live bytes: 86
$ casklog app.db export backup.jsonl
$ cat backup.jsonl
{"key":"config:theme","value":"dark"}
{"key":"user:1","value":"Alice"}
{"key":"user:2","value":"Bob B."}
$ printf '{"key":"user:4","value":"Dan\\u00f1"}\n' > more.jsonl
$ casklog app.db import more.jsonl
imported 1 records
$ casklog app.db compact
compacted: 175 -> 110 bytes, removed 3 stale records
$ casklog app.db stats
keys: 4
records: 4
stale records: 0
file bytes: 110
live bytes: 110
~~~

Crash recovery: cut the last 5 bytes off the file (a torn write), then open it again:

~~~
$ truncate -s -5 app.db
$ casklog app.db list
config:theme
user:1
user:2
casklog: warning: dropped 19 bytes of torn or corrupt tail while opening 'app.db'
$ casklog app.db stats
keys: 3
records: 3
stale records: 0
file bytes: 86
live bytes: 86
~~~

The torn record for \`user:4\` is gone; everything written before it is intact.

## File format

~~~
file   := "CSKLOG01" record*
record := crc32:u32 kind:u8 key_len:u32 value_len:u32 key value
kind   := 1 (put) | 2 (delete, value_len = 0)
~~~

Integers are little-endian. The CRC-32 (IEEE) covers everything from \`kind\` to the end of the value. Keys are 1 to 65,535 bytes; keys and values are UTF-8 text.

## Benchmarks

Measured on this project's development box (Intel Xeon, 8 vCPUs, ext4), Blood 0.0.26 release build, SQLite 3.46.1 and Python 3.13.5 through Python's \`sqlite3\` and \`dbm\` modules (this \`dbm\` uses the \`dbm.sqlite3\` backend). Workload: 100,000 keys \`key:00000000\`..., 100-byte values, then 100,000 overwrites, 100,000 sequential gets and 100,000 gets in a fixed pseudo-random order. Numbers are the median of 3 runs, in operations per second. Reproduce with \`python3 bench/compare.py 100000 3\`.

| engine | put | overwrite | get sequential | get random | compact | file bytes before -> after compact |
|---|---:|---:|---:|---:|---:|---:|
| casklog (fsync each write) | 10,040 | 10,097 | 1,389,178 | 1,249,048 | 103 ms | 25,000,008 -> 12,500,008 |
| casklog --no-sync | 752,355 | 789,971 | 1,053,485 | 919,853 | 147 ms | 25,000,008 -> 12,500,008 |
| sqlite3 rollback journal, synchronous=FULL, one transaction | 462,478 | 215,134 | 152,706 | 100,260 | 109 ms (VACUUM) | 13,680,640 -> 12,075,008 |
| sqlite3 WAL, synchronous=FULL, one transaction | 342,805 | 364,414 | 271,036 | 149,755 | 138 ms (VACUUM) | 27,449,712 -> 12,075,008 |
| sqlite3 WAL, synchronous=NORMAL, one transaction | 364,752 | 248,186 | 157,734 | 174,596 | 86 ms (VACUUM) | 27,449,712 -> 12,075,008 |
| sqlite3 WAL, synchronous=FULL, one commit per write | 9,515 | 10,999 | 175,822 | 145,119 | - | 13,680,640 |
| dbm (dbm.sqlite3) | 7,388 | 5,571 | 145,879 | 100,981 | - | 14,839,808 |

How to read this:

- The SQLite rows marked "one transaction" write all 100,000 rows in a single commit, which is much cheaper per row than syncing every write. With one commit per write, SQLite lands at about the same write rate as casklog with fsync (about 10,000 writes/s); both are limited by fsync.
- casklog \`--no-sync\` is fastest for writes, but a crash or power loss can lose recent writes that the OS had not flushed.
- casklog reads are fast because they are an in-memory hash lookup plus one positioned read. They include the time to open the database and rebuild the index from the log.
- Python \`dbm\` and \`sqlite3\` pay Python call overhead on every operation.
- Results vary between runs (fsync latency in particular); treat them as rough orders of magnitude.

## Tests

~~~sh
blood check
blood lint
blood test
~~~

21 unit tests cover record encoding, put/get/overwrite, persistence across reopen, tombstones, sorted prefix scans, recovery from a tail torn mid-record, torn in the header, torn tombstone, a bad checksum, and garbage bytes, rejection of foreign files, compaction correctness, idempotence and recovery after compaction, locking, and JSON Lines escaping.

## Limits

- Single process at a time; the file lock rejects concurrent opens. There is no server or network protocol.
- Keys and values are UTF-8 text, not arbitrary bytes. Values printed by \`get\`, \`scan\` and \`list\` are followed by a newline, and \`scan\` separates key and value with a tab, so values containing newlines or tabs are best read through \`export\`.
- The whole log is read once on open to rebuild the index, so open time grows with the log size. Compact regularly if you overwrite or delete a lot.
- Each CLI command opens the database, rebuilds the index, does its work and exits. For bulk loading use \`import\` or \`--no-sync\`.
- Recovery stops at the first bad record and drops everything after it, even if later bytes happen to be valid.
- After \`compact\` renames the new file into place, the directory entry is not separately synced.
- Tested on Linux x86-64.

## License

MIT. Copyright (c) 2026 MadScientist / zatoshi.dev.
