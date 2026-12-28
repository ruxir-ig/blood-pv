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

![With 256 MiB between two pipes, blood-pv reached 17.88 GiB/s and pv reached 17.25 GiB/s.](docs/benchmark.png)

On Linux, `blood-pv` uses `splice` for pipes and tries `copy_file_range` between files. Unsupported transfers continue through a 128 KiB buffer. Avoid changing an input file while the reader is using it, since `splice` can share the file’s pages with the reader.

Between two ordinary pipes with no live progress line, the program checks for input before letting `splice` wait for room downstream. This avoids repeatedly checking the number of bytes left in the pipe. The live display uses nonblocking transfers so that it can keep redrawing. The program can increase the output pipe capacity to 512 KiB when allowed. Pipes smaller than 64 KiB keep their existing capacity.

Use a single reader for the input pipe. If another reader consumes the last bytes after the readiness check while the output stays full, the copy can wait for the downstream reader. Append mode (`>>`) uses buffered copying.

On the primary 256 MiB pipe-to-pipe workload, the current build beat stock pv in 39 of 60 rounds. A repeat gave 47 wins in 60 rounds. At 1 GiB the paired throughput ratio was effectively 1. The previous Blood build also edged out stock at 256 MiB. **The most consistent benefit of this change was lower CPU time.** In the first 256 MiB run the tool used 4.06 ms, down from 5.16 ms for the previous build and 5.74 ms for stock. At 1 GiB it used 8.53 ms against 11.63 ms and 13.43 ms respectively. These are process CPU medians for `-q`, excluding both `cat` processes.

| Workload | Stock | Previous | Current | Rounds | Wins vs stock | Paired ratio, 95% interval |
|---|---:|---:|---:|---:|---:|---:|
| Pipe to pipe, 256 MiB | 17.25 | 17.76 | 17.88 | 60 | 39 | 1.055× (1.010–1.077) |
| Pipe to pipe, 512 MiB | 19.64 | 22.75 | 23.50 | 48 | 35 | 1.081× (1.021–1.163) |
| Pipe to pipe, 64 MiB | 11.40 | 12.71 | 12.68 | 36 | 29 | 1.107× (1.063–1.162) |
| Pipe to pipe, 1 GiB | 24.81 | 24.91 | 25.38 | 60 | 31 | 1.001× (0.975–1.073) |
| Pipe to pipe, 256 MiB repeat | 16.43 | 17.40 | 17.30 | 60 | 47 | 1.059× (1.029–1.077) |
| Pipe to file, 256 MiB | 3.40 | 3.46 | 3.32 | 12 | 5 | 0.964× (0.834–1.081) |
| File to pipe, 256 MiB | 11.08 | 19.35 | 20.84 | 12 | 12 | 1.908× (1.748–1.975) |
| File to file, 256 MiB | 3.15 | 3.11 | 3.04 | 12 | 4 | 0.970× (0.925–1.037) |

Throughput columns show median GiB/s. Each round ran stock [pv](https://www.ivarch.com/programs/pv.shtml) 1.12.7, the [previous build](https://github.com/ruxir-ig/blood-pv/tree/133f805c1232ca48e8c468756f8acb8f860f1365) and this build in quiet mode. The ratio uses the median of the current rate divided by the stock rate within each round. The interval uses 10,000 bootstrap samples of those ratios.

Each test used two warmups and a randomized, balanced order of commands. All 24 combinations passed separate SHA-256 checks. I used random data on tmpfs with `cat` at each pipe end and included process startup. Real disks, pipe sizes and downstream processing can change the results. For a shorter local comparison, try `python3 bench/compare.py 256 24`.

The host ran CachyOS, Linux 7.4 and Blood 0.0.25 on a Core i7-13620H with the balanced profile on AC power.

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
