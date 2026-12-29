# Five optimization rounds, 2026-12-29

Each round starts from the best safe result of the one before. "Before" for the whole series is
`f5de642`.

## Protocol

- i7-13620H, Linux 7.4, coreutils 9.12, pv 1.12.7, Blood 0.0.25. Nothing pinned, no host settings
  changed. Other work was running (load 2 to 5), so compare only numbers from the same table.
- Random data on tmpfs unless noted. Every round of a trial runs all programs once in shuffled order.
  Speed is the median of the per-round ratios with a 95% bootstrap interval; times and CPU are medians.
  CPU is user plus system time of the tool alone, from `wait4`.
- `cat` pipes are 512 KiB because `cat` asks for that. `dd` and most programs keep the default 64 KiB.
- `bench/compare.py` repeats the basic shapes. The other harnesses were throwaway scripts.

## 1. Enlarge the input pipe: rejected

Bottleneck: 4,095 wake-ups for 256 MiB written 64 KiB at a time, one per write.
Tried 512 KiB and 1 MiB input pipes, the latter with a 1 MiB output pipe.

| 25 runs | speed, 512 KiB | speed, 1 MiB | wake-ups |
|---|---|---|---|
| `cat`, 256 MiB | 0.971 [0.913, 1.062] | 1.004 [0.915, 1.063] | 514 to 515, 512 |
| 64 KiB writes, 256 MiB | 1.017 [0.977, 1.041] | 0.999 [0.971, 1.034] | 4,095 to 4,077, 4,076 |
| 4 KiB writes, 64 MiB | 1.000 [0.993, 1.050] | 1.007 [0.989, 1.045] | 7,533 to 7,335, 7,452 |

The pipe is nearly always empty, because this program drains it faster than the writer fills it. The
same trial showed `pv` 1.10x faster on 4 KiB writes: each wake-up also costs the writer.

## 2. Nap while small writes pile up: kept

After eight transfers of at most 32 KiB, sleep for the shortest time Linux allows (about 55 us) and look
again. Go on only while a nap gathers at least four times as much as one wake-up did. Otherwise wait 16
transfers for the next try, then 32, up to 4,096. The input pipe grows to 512 KiB at the first nap.
Data in hand is always forwarded before a nap.

| 4 KiB writes, 64 MiB, 20 runs | before | after | `pv -q` |
|---|---|---|---|
| speed | 1 | 1.274 [1.053, 1.395] | 1.055 [0.879, 1.110] |
| CPU | 13.15 ms | 1.76 ms | 23.02 ms |
| wake-ups | 7,034 | 383 | 288 |

300,000 records of 64 bytes sent flat out took 42 to 51 ms instead of 131 to 157 (`pv`: 109 to 122).

The cost is delay, only while small writes arrive back to back:

| 64-byte records | median age before | after | p99 before | after |
|---|---|---|---|---|
| flat out | 1.7 to 2.2 us | 32 to 34 us | 19 to 30 us | 73 to 180 us |
| one every 10 us | 4.0 us | 28.0 us | 16 us | 66 us |
| one every 50 us | 4.3 us | 4.3 us | 17 us | 16 us |
| one every 1 ms | 45 us | 32 us (noise) | 141 us | 144 us |
| next sent after the last arrived | 3.4 us | 3.5 us | 4.9 us | 9.2 us |

A reader slower than the writer can also find a longer queue, as the input pipe now holds up to 512 KiB.
A first run of the 50 us case had a p99 of 696 us, which the second did not repeat (`pv` had 323 us).

## 3. Startup: kept

An empty Blood program takes 439 us, an empty C program 412 us, this one 664 us.

- The copy allocated and cleared 128 KiB only to have `read` confirm the end of a file. It now starts
  with 4 KiB and takes the full buffer once data fills that: 684 to 621 us, 119 to 88 page faults.
- `--lto full` in the Makefile: 621 to 585 us. `--opt 3`, `s` and `z` gave 2% or less and were rejected.
- The command-line parser costs about 37 us and stays.

100 bytes from a file to `cat`, 40 runs: 1.227x [1.086, 1.321]. Appending 256 MiB: unchanged.

## 4. Larger ranges for file to file: kept

btrfs shares the blocks of a copied range, so 1 MiB at a time meant 1,026 calls for 1 GiB where `pv` makes
2. The range now doubles up to 256 MiB while calls take under 5 ms, and halves when one takes over 50 ms,
which leaves time to redraw and to stop.

| file to file | before | after | `pv -q` |
|---|---|---|---|
| btrfs, 1 GiB, 15 runs | 5.73 ms | 0.76 ms (7.5x) | 0.95 ms |
| tmpfs, 256 MiB, 15 runs | 71.75 ms | 72.63 ms | 73.56 ms |

tmpfs cannot share blocks, so there the copy itself is the limit.

## 5. Fewer polls, longer naps, and the floor: rejected

| | result | why not |
|---|---|---|
| no second `poll` after EAGAIN, live mode | 0.995 [0.895, 1.056], CPU 2.35 to 2.48 ms | EAGAIN came 4 times in 1,558 calls |
| nap for 64 KiB writes too, to `cat` | 1.015 [0.955, 1.075], CPU 9.03 to 8.05 ms | adds delay for no speed |
| the same, to `wc -c` | 1.014 [0.934, 1.047], CPU 9.54 to 9.61 ms | no gain |

The floor for pipe to pipe, 1 GiB with `cat` at both ends, 25 runs:

| | speed | CPU |
|---|---|---|
| blood-pv | 1 | 6.72 ms |
| C, nothing but blocking `splice` (can hang at the end of input) | 1.014 [0.977, 1.071] | 5.46 ms |
| no tool at all | 1.022 [0.979, 1.112] | |
| `pv -q` | 0.978 [0.889, 1.075] | 9.96 ms |

## Final build against the start

| | speed | CPU before | after | `pv -q` CPU |
|---|---|---|---|---|
| `cat` to `cat`, 16 MiB | 1.061 [0.966, 1.167] | 0.73 ms | 0.60 ms | 0.99 ms |
| `cat` to `cat`, 64 MiB | 1.172 [1.022, 1.284] | 1.09 ms | 1.00 ms | 1.62 ms |
| `cat` to `cat`, 256 MiB | 0.978 [0.909, 1.052] | 2.44 ms | 2.39 ms | 3.40 ms |
| `cat` to `cat`, 1 GiB | 0.976 [0.920, 1.038] | 6.68 ms | 6.44 ms | 9.57 ms |
| 4 KiB writes, 64 MiB | 1.199 [1.094, 1.311] | 12.11 ms | 1.62 ms | 21.69 ms |
| 64 KiB writes, 256 MiB | 0.971 [0.938, 1.022] | 8.16 ms | 8.33 ms | 13.16 ms |
| file to `cat`, 256 MiB | 1.076 [0.961, 1.197] | 10.04 ms | 8.75 ms | 14.08 ms |
| `cat` to `cat`, live display, 256 MiB | 1.037 [0.963, 1.090] | 2.57 ms | 2.31 ms | 3.59 ms |
| 100 bytes, file to `cat` | 1.105 [1.049, 1.184] | 0.67 ms | 0.57 ms | 0.87 ms |
| btrfs file to file, 1 GiB | 6.54 | 4.88 ms | 0.67 ms | 0.86 ms |
| `cat` to tmpfs file, 256 MiB | 1.004 [0.960, 1.040] | 64.56 ms | 64.04 ms | 63.18 ms |
| `cat` to appended file, 256 MiB | 0.994 [0.949, 1.017] | 75.75 ms | 77.02 ms | 78.61 ms |

Large pipe-to-pipe copies did not get faster: with `cat` at both ends, the two `cat`s set the pace, and
blood-pv, `pv` and no tool at all are within each other's noise. Copies into tmpfs and appends spend their
time copying pages. These are the limits of this machine and these workloads, not absolute ones.
