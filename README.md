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

![File to pipe throughput was 21.39 GiB/s with blood-pv and 12.17 GiB/s with pv.](docs/benchmark.png)

On Linux, `blood-pv` uses `splice` for pipes and tries `copy_file_range` between files. If the kernel cannot use those paths, copying continues through a 128 KiB buffer. The program asks Linux to grow output pipes between 64 and 512 KiB to 512 KiB when permitted. Smaller pipes keep their existing limit. Do not modify an input file while the reader is using it, since `splice` can share the file’s pages with the reader.

Append mode (`>>`) uses the buffered loop. If the output stalls with exactly a multiple of 4 GiB left in a file, the kernel’s 32-bit pending byte count can wrap to zero. The copy continues through the buffer in that case.

| Median throughput | blood-pv | [pv](https://www.ivarch.com/programs/pv.shtml) | pv -C | Earlier blood-pv |
|---|---:|---:|---:|---:|
| Pipe to pipe | 23.02 GiB/s | 23.38 GiB/s | 2.39 GiB/s | 3.69 GiB/s |
| File to pipe | 21.39 GiB/s | 12.17 GiB/s | 3.45 GiB/s | 3.58 GiB/s |
| Pipe to file | 4.04 GiB/s | 3.86 GiB/s | 3.35 GiB/s | 3.36 GiB/s |
| File to file | 3.55 GiB/s | 3.54 GiB/s | 3.11 GiB/s | 3.07 GiB/s |

The largest gain over stock pv was from a file to a pipe, where this build won 23 of 24 rounds. Between pipes, this build reached 6.23× the throughput of the [original buffered version](https://github.com/ruxir-ig/blood-pv/tree/4620d0f9f5ece6c42c4f5cf9a41170e11c561d70). Results depend on pipe capacity, the filesystem and the processes at either end.

I ran 24 copies per case after two warmups, using every ordering of the four programs once. Each run copied 256 MiB of random data in quiet mode (`-q`) on tmpfs. Times include startup and `cat` at each pipe end. All 16 combinations passed a separate SHA-256 check. The host ran CachyOS, Linux 7.4 and pv 1.12.7 on a Core i7-13620H. The `-C` flag disables splice in stock pv.

For a quick local comparison, install pv and run `python3 bench/compare.py 256 24`. That script compares the current build against stock pv with and without splice.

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
