# blood-pv

A small pipe viewer written in [Blood](https://github.com/anomalyco/blood). It copies stdin to
stdout unchanged and shows how much has passed, how fast and, when you give it the total, how
long is left. The model is [pv](https://www.ivarch.com/programs/pv.shtml), with only its core
feature.

```console
$ blood-pv -s "$(stat -c %s disk.img)" < disk.img | gzip > disk.img.gz
4.0 MiB 0:00:02 [1.9 MiB/s] 50% ETA 0:00:02
```

## Build and test

You need Linux on x86-64 with AVX2, Blood 0.0.25 and Clang 16 or newer. The tests also need Python 3,
standard library only.

```sh
make build    # writes ./blood-pv
make test     # check, lint, unit tests, then black-box tests in tests/
```

`BLOOD_JOBS=2 make build` limits the compiler's worker threads.

## Usage

```text
blood-pv [-s SIZE] [-q]

-s, --size SIZE   expected bytes, for the percentage and ETA
-q, --quiet       no progress and no summary; errors are still reported
-h, --help        print help
-V, --version     print the version
```

`SIZE` is a whole number of bytes with an optional `K`, `M`, `G` or `T` in either case. These are
powers of 1024. `0` means the total is unknown. Input always comes from stdin; there are no file
arguments.

```sh
# Watch a copy with a known size
./blood-pv -s 64M < input.bin > output.bin

# Measure how fast a command produces data
tar -cf - src | ./blood-pv > /dev/null

# Keep a one-line record in a script
./blood-pv < input.bin 2> copy.log > output.bin

# Stop early: the closed pipe is not an error
yes | ./blood-pv -q | head -n 3
```

## What it prints

The input bytes go to stdout. Progress, the final summary and diagnostics go to stderr.

- **On a terminal** one line is redrawn every second, even while the input is stalled. It shows
  bytes so far, elapsed time, the rate since the last redraw, and with `-s` the percentage and
  ETA. The ETA uses the average rate since the start.
- **At the end** a summary replaces that line. It has the exact byte count and the average rate.
- **When stderr is a file or a pipe** you get only the summary:

```text
67108864 bytes (64.0 MiB) in 0:00:01, 1.2 GiB/s, 100%
```

The percentage can pass 100 if the real size was larger than `SIZE`.

| Exit code | Meaning |
|---|---|
| 0 | All input was copied, or the reader closed the pipe early |
| 1 | A read or write failed |
| 2 | Bad option or size |

## How it works

One 128 KiB buffer is read and written in a loop, so memory use does not grow with the stream.
Bytes are passed on as soon as they arrive. Partial writes continue where they stopped, and
non-blocking descriptors are waited on with `poll`. The source is in `src/`: `main.blood` for the
command line, `copy.blood` for the loop and display, `meter.blood` for the arithmetic and text.

## Speed compared with pv

`pv` is much faster into a pipe, because it moves the data inside the kernel with `splice`. With
that turned off (`pv -C`), the two are close.

Median GiB/s over 15 alternating runs with 512 MiB of random data (range in brackets):

| | `blood-pv -q` | `pv -q` | `pv -q -C` |
|---|---|---|---|
| file to pipe | 3.68 (3.30 to 3.93) | 13.20 (8.67 to 16.71) | 3.38 (3.02 to 3.88) |
| pipe to pipe | 3.98 (3.33 to 4.47) | 21.33 (15.37 to 24.21) | 4.31 (3.78 to 4.92) |
| file to file | 3.09 (2.86 to 3.25) | 3.60 (2.71 to 3.76) | 3.12 (2.78 to 3.28) |

Measured with pv 1.12.7 on an i7-13620H laptop, Linux 7.4, files on tmpfs, other work running.
The times include starting the processes and the `cat` at each pipe end. Reproduce with
`python3 bench/compare.py`.

## Limitations

- Linux only. Other systems are untested.
- No rate limiting, `splice`, file arguments, custom formats or progress bar.
- While the reader is blocked, the line can stop updating until the current write finishes.
- If stdin or stdout is closed outright (`<&-`, `>&-`), it behaves like `/dev/null`, with no error.
- Interrupting with Ctrl+C leaves the last progress line in place and prints no summary.
