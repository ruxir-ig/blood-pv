# blood-pv

Put `blood-pv` in a pipeline to see how many bytes have passed and how fast they are moving. It copies stdin to stdout and writes the progress line to stderr, so the next command receives just the data.

```sh
make build
tar -cf - src | ./blood-pv | gzip > source.tar.gz
```

Build on Linux x86-64 with AVX2, Blood 0.0.25, Clang 16 or newer and Make. To limit compiler parallelism, run `BLOOD_JOBS=2 make build`. Run `make test` with Python 3.

With `ld.lld` installed, `make build` enables full link-time optimization. To disable it, run `make build LTO=off`.

## Give it a total for an ETA

```sh
./blood-pv -s "$(stat -c %s disk.img)" < disk.img | gzip > disk.img.gz
```

```text
4.0 MiB 0:00:02 [1.9 MiB/s] 50% ETA 0:00:02
```

`-s` or `--size` takes a whole number of bytes. The optional suffixes `K`, `M`, `G` and `T` use powers of 1024 in either case. A size of zero means unknown. The total is an estimate, so a larger stream can pass 100% and copying continues.

On a terminal the line updates every second. The displayed speed covers the latest interval and the ETA uses the average since startup. A stalled input still gets updates. A blocked write can pause them.

- Redirect stderr to keep just the final summary with the exact byte count and average speed.
- Use `-q` or `--quiet` to suppress progress and the summary. Errors still go to stderr.
- `-h` or `--help` shows usage. `-V` or `--version` prints the version.

```sh
./blood-pv < input.bin > output.bin 2> copy.log
cmp input.bin output.bin
```

## Throughput compared with pv

![blood-pv. 86.6% less CPU relaying 4 KiB writes. Median relay cpu time. Current Blood 1.81 ms, Previous Blood 13.53 ms. Bulk pipe throughput barely changed at 256 MiB. 24 pairs  /  64 MiB  /  quiet mode.](docs/benchmark.png)

With a producer writing 4 KiB at a time, the relay used **86.6% less CPU** than its previous build. It forwards the bytes it has, then briefly waits to see whether the next small writes can be handled together. It backs off when that fails. Individual writes may wait longer.

| 64 MiB transfer | System pv | Before | After |
|---|---:|---:|---:|
| 4 KiB writes, relay CPU in ms | 21.21 | 13.53 | 1.81 |
| 4 KiB writes, GiB/s | 2.61 | 2.36 | 2.93 |
| 64 KiB writes, relay CPU in ms | 7.60 | 4.50 | 4.57 |
| 64 KiB writes, GiB/s | 2.25 | 2.43 | 2.30 |

The table uses 24 rounds with `dd` and `cat`. A separate one-byte request and response test gave median latencies of 10.83 / 9.38 / 9.93 µs and p95 latencies of 11.90 / 10.68 / 10.99 µs in the same order.

### Bulk throughput in GiB/s

| Workload | Stock | Before | After | Rounds |
|---|---:|---:|---:|---:|
| Pipe to pipe, 256 MiB | 16.84 | 17.60 | 18.04 | 60 |
| 256 MiB repeat | 16.49 | 17.28 | 17.62 | 60 |
| Pipe to pipe, 64 MiB | 11.86 | 14.31 | 13.51 | 36 |
| Pipe to pipe, 512 MiB | 18.95 | 18.94 | 20.51 | 48 |
| Pipe to pipe, 1 GiB | 24.98 | 24.53 | 25.37 | 60 |
| File to pipe, 256 MiB | 9.64 | 17.31 | 20.28 | 12 |
| Pipe to file, 256 MiB | 3.27 | 3.24 | 3.24 | 12 |
| File to file, 256 MiB | 3.03 | 2.90 | 2.99 | 12 |

Stock is pv 1.12.7. These are quiet-mode medians on tmpfs with `cat` at each pipe end. Timing includes process startup and the endpoints. Each route passed a separate checksum check. The 256 MiB pipe test gave a paired throughput ratio of 1.00× (0.96–1.04) against the previous build, with a 95% bootstrap interval. The small-write CPU result does not predict bulk throughput.

On Btrfs, copying a 1 GiB file took 1.652 / 9.645 / 1.247 ms for stock, previous Blood and current Blood. The new build requests larger ranges on fast copies. The filesystem can share data blocks and timing excludes destination sync. For a local throughput check, run `python3 bench/compare.py 256 24`.

Measurements include the [starting build](https://github.com/ruxir-ig/blood-pv/tree/f5de642c61b0ef7f8add0ac6c0c2ecba18a42a20) and the updated build on a Core i7-13620H running CachyOS and Blood 0.0.25. See [five optimization rounds](bench/rounds.md) for the changes and rejected experiments.

## What happens at the ends of the pipe

Input comes from stdin only. There are no filename arguments, rate limits or custom display formats. The copy loop handles partial writes and waits on nonblocking descriptors with `poll`. Memory use stays bounded as the stream grows.

| Exit code | Meaning |
|---|---|
| 0 | Copy finished or the downstream reader closed early |
| 1 | Read or write failed |
| 2 | Invalid option or size |

An already closed stdin or stdout behaves like `/dev/null`. Ctrl+C leaves the latest progress line in place without a final summary.

The command line lives in [main.blood](src/main.blood), the transfer loop in [copy.blood](src/copy.blood) and the rate calculations in [meter.blood](src/meter.blood).

[Measurement details](docs/measurements.json) · [Blood compiler](https://github.com/anomalyco/blood)
