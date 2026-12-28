# blood-pv

Put `blood-pv` in a pipeline to see how many bytes have passed and how fast they are moving. It copies stdin to stdout and writes the progress line to stderr, so the next command receives just the data.

```sh
make build
tar -cf - src | ./blood-pv | gzip > source.tar.gz
```

Build on Linux x86-64 with AVX2, Blood 0.0.25, Clang 16 or newer and Make. To limit compiler parallelism, run `BLOOD_JOBS=2 make build`. Run `make test` with Python 3.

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

![Between pipes pv reached 17.65 GiB/s and blood-pv reached 3.62 GiB/s.](docs/benchmark.png)

For fast local pipes, use [pv](https://www.ivarch.com/programs/pv.shtml). On Linux it can use `splice` to move data inside the kernel. This implementation reads and writes through one 128 KiB buffer. With `splice` disabled using `pv -C`, the gap shrinks considerably.

| Median throughput | blood-pv -q | pv -q | pv -q -C |
|---|---:|---:|---:|
| Pipe to pipe | 3.62 GiB/s | 17.65 GiB/s | 4.09 GiB/s |
| File to pipe | 3.28 GiB/s | 10.37 GiB/s | 3.12 GiB/s |
| File to file | 3.10 GiB/s | 3.45 GiB/s | 2.97 GiB/s |

I timed 18 runs per case after two warmups, rotating command order. Each copy used 256 MiB of random data on tmpfs, with `cat` at each pipe end. Times include process startup. All nine combinations passed a separate SHA-256 check. The host ran CachyOS, Linux 7.4 and pv 1.12.7 on a Core i7-13620H. A slow disk or network can dominate the result.

For a local comparison, install pv and run `python3 bench/compare.py 256 18`. That script uses the same three paths and a simpler timing loop with one warmup.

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
