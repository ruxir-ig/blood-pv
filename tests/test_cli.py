"""Black-box tests for blood-pv on Linux."""

import fcntl
import hashlib
import os
from pathlib import Path
import pty
import re
import resource
import select
import signal
import socket
import struct
import subprocess
import tempfile
import termios
import threading
import time
import tty
import unittest
from contextlib import contextmanager
from subprocess import PIPE

BIN = Path(os.environ.get("BLOOD_PV", Path(__file__).resolve().parents[1] / "blood-pv")).absolute()
MIB = 1024 ** 2
CLOCK = rb"[0-9]+:[0-5][0-9]:[0-5][0-9]"
HUMAN = rb"(?:[0-9]+ B|[0-9]+\.[0-9] [KMGT]iB)"
RATE = HUMAN + rb"/s"


def setUpModule():
    if not BIN.is_file() or not os.access(BIN, os.X_OK):
        raise RuntimeError(f"Missing executable {BIN}. Build blood-pv or set BLOOD_PV.")


@contextmanager
def child(*args, **kwargs):
    streams = dict(stdin=PIPE, stdout=PIPE, stderr=PIPE)
    with subprocess.Popen([BIN, *args], **(streams | kwargs)) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2)


def read_until(fd, pattern, timeout=1):
    end = time.monotonic() + timeout
    data = b""
    while not re.search(pattern, data):
        if not select.select([fd], [], [], max(0, end - time.monotonic()))[0]:
            raise AssertionError(f"Timed out waiting for {pattern!r}, got {data!r}")
        chunk = os.read(fd, 8192)
        if not chunk:
            raise AssertionError(f"Premature EOF after {data!r}")
        data += chunk
    return data


class CLI(unittest.TestCase):
    def copy(self, data, *args):
        result = subprocess.run([BIN, *args], input=data, capture_output=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, data)
        return result.stderr

    def in_kernel(self, proc):
        # rchar counts bytes from read(2) but not splice(2).
        try:
            counters = Path(f"/proc/{proc.pid}/io").read_text()
        except OSError:
            self.skipTest("no I/O accounting")
        self.assertLess(int(re.search(r"rchar: (\d+)", counters)[1]), MIB)

    def summary(self, line, count, human=None, percent=None):
        amount = re.escape(human) if human else HUMAN
        suffix = b"" if percent is None else f", {percent}%".encode()
        pattern = str(count).encode() + rb" bytes \(" + amount + rb"\) in " + CLOCK
        self.assertRegex(line, rb"\A" + pattern + rb", " + RATE + suffix + rb"\n\Z")

    def test_binary(self):
        for data in (b"", b"a\0b\0c", bytes(range(256)), bytes(1023), bytes(1024)):
            human = f"{len(data)} B".encode() if len(data) < 1024 else b"1.0 KiB"
            self.summary(self.copy(data), len(data), human)
        for n in (65535, 65536, 65537, 131071, 131072, 131073):
            with self.subTest(n=n):
                self.summary(self.copy(os.urandom(n)), n)

    def test_random_hash(self):
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as dest:
            expected = hashlib.sha256()
            for _ in range(64):
                block = os.urandom(MIB)
                source.write(block)
                expected.update(block)
            source.seek(0)
            result = subprocess.run([BIN], stdin=source, stdout=dest, stderr=PIPE, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.summary(result.stderr, 64 * MIB, b"64.0 MiB")
            dest.seek(0)
            actual = hashlib.sha256()
            for block in iter(lambda: dest.read(MIB), b""):
                actual.update(block)
            self.assertEqual(expected.digest(), actual.digest())

    def test_file_offsets(self):
        data = os.urandom(2 * MIB + 71)
        with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as dest:
            source.write(data)
            source.seek(31)
            dest.write(b"keep")
            dest.flush()
            result = subprocess.run([BIN], stdin=source, stdout=dest, stderr=PIPE, timeout=3)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.summary(result.stderr, len(data) - 31)
            self.assertEqual(os.lseek(source.fileno(), 0, os.SEEK_CUR), len(data))
            self.assertEqual(os.lseek(dest.fileno(), 0, os.SEEK_CUR), len(data) - 31 + 4)
            dest.seek(0)
            self.assertEqual(dest.read(), b"keep" + data[31:])

    def test_append_fallback(self):
        # Linux rejects splice and copy_file_range on append-only outputs.
        data = os.urandom(MIB + 1)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "output"
            path.write_bytes(b"prefix")
            with path.open("ab") as dest, tempfile.TemporaryFile() as source:
                source.write(data)
                source.seek(0)
                for mode in (dict(input=data), dict(stdin=source)):
                    result = subprocess.run([BIN], stdout=dest, stderr=PIPE, timeout=3, **mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.summary(result.stderr, len(data))
            self.assertEqual(path.read_bytes(), b"prefix" + data * 2)

    def test_virtual_input(self):
        # A zero stat size need not mean an empty input.
        with open("/proc/version", "rb") as source, tempfile.TemporaryFile() as dest:
            result = subprocess.run([BIN], stdin=source, stdout=dest, stderr=PIPE, timeout=3)
            self.assertEqual(result.returncode, 0, result.stderr)
            dest.seek(0)
            self.assertEqual(dest.read(), Path("/proc/version").read_bytes())

    def test_pipe_to_file(self):
        data = os.urandom(2 * MIB + 3)
        with tempfile.TemporaryFile() as dest:
            result = subprocess.run([BIN], input=data, stdout=dest, stderr=PIPE, timeout=3)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.summary(result.stderr, len(data))
            dest.seek(0)
            self.assertEqual(dest.read(), data)

    def test_bounded_memory(self):
        # Keep both pipes moving while the main thread owns wait4 and its deadline.
        with child() as proc:
            zero = bytes(MIB)
            def produce():
                with proc.stdin:
                    for _ in range(1024):
                        proc.stdin.write(zero)

            counts = []
            def consume():
                counts.append(sum(len(b) for b in iter(lambda: proc.stdout.read(MIB), b"")))

            workers = [threading.Thread(target=f) for f in (produce, consume)]
            for worker in workers:
                worker.start()
            deadline = time.monotonic() + 12
            while True:
                pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
                if pid:
                    proc.returncode = os.waitstatus_to_exitcode(status)
                    break
                self.assertLess(time.monotonic(), deadline, "1 GiB copy timed out")
                time.sleep(.01)
            for worker in workers:
                worker.join(1)
                self.assertFalse(worker.is_alive())
            err = proc.stderr.read()
            self.assertEqual(proc.returncode, 0, err)
            self.summary(err, 1024 * MIB, b"1.0 GiB")
            self.assertEqual(counts, [1024 * MIB])
            self.assertLessEqual(usage.ru_maxrss, 32 * 1024)

    def test_slow_reader(self):
        data = os.urandom(MIB + 17)
        for nonblocking in (False, True):
            with self.subTest(nonblocking=nonblocking), tempfile.TemporaryFile() as source:
                source.write(data)
                source.seek(0)
                r, w = os.pipe()
                with os.fdopen(r, "rb", buffering=0) as reader, os.fdopen(w, "wb") as writer:
                    fcntl.fcntl(w, fcntl.F_SETPIPE_SZ, 4096)
                    os.set_blocking(w, not nonblocking)
                    with child(stdin=source, stdout=writer) as proc:
                        writer.close()
                        output = bytearray()
                        end = time.monotonic() + 4
                        while True:
                            time.sleep(.001)
                            self.assertTrue(select.select([r], [], [], max(0, end-time.monotonic()))[0])
                            chunk = reader.read(4096)
                            if not chunk:
                                break
                            output.extend(chunk)
                            self.assertLess(time.monotonic(), end)
                        self.assertEqual(proc.wait(timeout=1), 0, proc.stderr.read())
                        self.assertEqual(output, data)

    def test_live_forwarding(self):
        for nonblocking in (False, True):
            r, w = os.pipe()
            with os.fdopen(r, "rb") as reader, os.fdopen(w, "wb", buffering=0) as writer:
                os.set_blocking(r, not nonblocking)
                with child(stdin=reader) as proc:
                    reader.close()
                    time.sleep(.1)
                    writer.write(b"hello")
                    self.assertEqual(read_until(proc.stdout.fileno(), b"hello"), b"hello")
                    writer.close()
                    output, err = proc.communicate(timeout=2)
                    self.assertEqual(proc.returncode, 0, err)
                    self.assertEqual(output, b"")
                    self.summary(err, 5, b"5 B")

    def test_closed_reader(self):
        for live in (False, True):
            with child() as proc:
                proc.stdout.close()
                if live:
                    os.set_blocking(proc.stdin.fileno(), False)
                    end = time.monotonic() + 2
                    while proc.poll() is None and time.monotonic() < end:
                        try:
                            os.write(proc.stdin.fileno(), bytes(8192))
                        except BlockingIOError:
                            time.sleep(.005)
                        except BrokenPipeError:
                            break
                else:
                    proc.stdin.write(b"test")
                    proc.stdin.close()
                self.assertEqual(proc.wait(timeout=1), 0)
                # The summary counts delivered bytes, and nothing else is reported.
                self.summary(proc.stderr.read(), 0, b"0 B")

    def test_sizes(self):
        for args, count, pct in [
            (("-s", "0"), 5, None), (("--size", "10"), 5, 50),
            (("--size=2",), 5, 250), (("-s", str(2**64-1)), 1, 0),
            (("--size=1K",), 512, 50), (("-s", "1m"), MIB, 100),
        ]:
            self.summary(self.copy(bytes(count), *args), count, percent=pct)
        for suffix in "kKmMgGtT":
            self.summary(self.copy(b"x", "--size=1" + suffix), 1, percent=0)

    def test_usage(self):
        invalid = ["", "-1", "1.5M", "12X", "K", str(2**64), "16777216T"]
        cases = [["file"], ["--bad"], ["-z"], ["-s"], ["--size"], ["--size="]]
        for args in cases + [["-s", s] for s in invalid]:
            with self.subTest(args=args):
                result = subprocess.run([BIN, *args], input=b"sentinel", capture_output=True, timeout=2)
                self.assertEqual(result.returncode, 2)
                self.assertTrue(result.stderr.strip())
                self.assertEqual(result.stdout, b"")

    def test_information(self):
        for flag in ("-h", "--help", "-V", "--version"):
            with child(flag) as proc:
                self.assertEqual(proc.wait(timeout=2), 0)  # stdin still open
                self.assertTrue(proc.stdout.read().strip())

    def test_io_errors(self):
        directory = os.open(".", os.O_DIRECTORY)
        try:
            with open("/dev/full", "wb") as full:
                for streams in (dict(stdin=directory), dict(input=b"x", stdout=full)):
                    for args in ([], ["-q"]):
                        result = subprocess.run([BIN, *args], stderr=PIPE, timeout=2, **streams)
                        self.assertEqual(result.returncode, 1)
                        self.assertTrue(result.stderr.strip())
        finally:
            os.close(directory)

    def test_quiet(self):
        for flag in ("-q", "--quiet"):
            self.assertEqual(self.copy(b"hello", flag), b"")

    def test_terminal(self):
        for args in ([], ["-s", "10"], ["--quiet"]):
            master, slave = pty.openpty()
            try:
                tty.setraw(slave)
                with self.subTest(args=args), child(*args, stderr=slave) as proc:
                    proc.stdin.write(b"hello")
                    proc.stdin.flush()
                    self.assertEqual(read_until(proc.stdout.fileno(), b"hello"), b"hello")
                    if "--quiet" in args:
                        self.assertFalse(select.select([master], [], [], 1.3)[0])
                    else:
                        fields = [rb"5 B", CLOCK, RATE]
                        if args:
                            fields.extend([rb"50%", rb"ETA (?:" + CLOCK + rb"|-:--:--)"])
                        pattern = b"".join(rb"(?=[^\r\n]*" + f + b")" for f in fields)
                        progress = read_until(master, pattern, 2.5)
                        progress += read_until(master, pattern, 2.5)
                        self.assertIn(b"\r", progress)
                        self.assertNotIn(b"\n", progress)
                    output, _ = proc.communicate(timeout=2)
                    self.assertEqual((proc.returncode, output), (0, b""))
                    if "--quiet" in args:
                        self.assertFalse(select.select([master], [], [], 0)[0])
                    else:
                        final = read_until(master, rb"\n")
                        self.assertIn(b"\r", final)
                        self.summary(final[final.index(b"5 bytes"):], 5, b"5 B", 50 if args else None)
            finally:
                os.close(master)
                os.close(slave)

    def test_narrow_terminal(self):
        master, slave = pty.openpty()
        try:
            tty.setraw(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("4H", 24, 20, 0, 0))
            with child("-s", "10", stderr=slave) as proc:
                proc.stdin.write(b"hello")
                proc.stdin.flush()
                drawn = read_until(master, rb"\r\x1b\[K5 B [^\r]*", 2.5)
                self.assertLess(len(drawn.removeprefix(b"\r\x1b[K")), 20)
                proc.communicate(timeout=2)
                self.assertEqual(proc.returncode, 0)
        finally:
            os.close(master)
            os.close(slave)

    def test_lost_stderr(self):
        r, w = os.pipe()
        os.close(r)
        with os.fdopen(w, "wb") as broken:
            result = subprocess.run([BIN], input=b"hello", stdout=PIPE, stderr=broken, timeout=2)
        self.assertEqual((result.returncode, result.stdout), (0, b"hello"))

    def test_sockets(self):
        data = os.urandom(MIB + 9)
        for side in ("stdin", "stdout"):
            with self.subTest(side=side):
                ours, theirs = socket.socketpair()
                with ours, theirs, child(**{side: theirs}) as proc:
                    theirs.close()
                    sink = ours if side == "stdin" else proc.stdin
                    def produce():
                        if side == "stdin":
                            ours.sendall(data)
                            ours.shutdown(socket.SHUT_WR)
                        else:
                            with sink:
                                sink.write(data)
                    worker = threading.Thread(target=produce)
                    worker.start()
                    ours.settimeout(3)
                    source = proc.stdout if side == "stdin" else ours.makefile("rb")
                    with source:
                        self.assertEqual(source.read(), data)
                    worker.join(1)
                    self.assertEqual(proc.wait(timeout=2), 0)
                    self.summary(proc.stderr.read(), len(data))

    def test_reset_input(self):
        # An idle socket must not hold back bytes already sent, and a reset, which the kernel
        # reports only once, must not be mistaken for end of input.
        with socket.create_server(("127.0.0.1", 0)) as server:
            ours = socket.create_connection(server.getsockname())
            theirs, _ = server.accept()
        with ours, theirs, child(stdin=theirs) as proc:
            theirs.close()
            ours.sendall(b"hello")
            self.assertEqual(read_until(proc.stdout.fileno(), b"hello"), b"hello")
            ours.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            ours.close()
            self.assertEqual(proc.wait(timeout=2), 1)
            self.assertIn(b"read error: Connection reset", proc.stderr.read())

    def test_terminal_input(self):
        # One Ctrl+D ends the input.
        for output in (PIPE, subprocess.DEVNULL):
            master, slave = pty.openpty()
            try:
                with child(stdin=slave, stdout=output) as proc:
                    os.write(master, b"hi\n\x04")
                    self.assertEqual(proc.wait(timeout=2), 0)
                    self.summary(proc.stderr.read(), 3, b"3 B")
            finally:
                os.close(master)
                os.close(slave)

    def test_size_limit(self):
        # A write that fails part way: the summary must match what reached the file.
        limit = 1_500_001
        data = os.urandom(2 * MIB)

        def restrict():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

        with tempfile.TemporaryFile() as source:
            source.write(data)
            for mode in ("file", "pipe"):
                with self.subTest(mode=mode), tempfile.TemporaryFile() as dest:
                    source.seek(0)
                    stdin = dict(stdin=source) if mode == "file" else dict(input=data)
                    result = subprocess.run([BIN], stdout=dest, stderr=PIPE, timeout=3,
                                            preexec_fn=restrict, **stdin)
                    self.assertEqual(result.returncode, 1)
                    summary, error = result.stderr.splitlines(keepends=True)
                    self.summary(summary, limit)
                    self.assertIn(b"write error: File too large", error)
                    dest.seek(0)
                    self.assertEqual(dest.read(), data[:limit])

    def test_reader_leaves_midway(self):
        with tempfile.TemporaryFile() as source:
            source.truncate(64 * MIB)
            source.seek(0)
            with child(stdin=source) as proc:
                self.assertEqual(len(proc.stdout.read(100_000)), 100_000)
                proc.stdout.close()
                self.assertEqual(proc.wait(timeout=2), 0)
                self.assertEqual(proc.stderr.read().count(b"\n"), 1)

    def test_virtual_input_to_pipe(self):
        for path in ("/proc/version", "/proc/self/mounts", "/sys/kernel/mm/transparent_hugepage/enabled"):
            if os.path.exists(path):
                with self.subTest(path=path), open(path, "rb") as source:
                    result = subprocess.run([BIN, "-q"], stdin=source, capture_output=True, timeout=2)
                    self.assertEqual((result.returncode, result.stdout), (0, Path(path).read_bytes()))

    def test_stays_in_kernel(self):
        # Pauses must not end the fast path. Linux gives a busy user pipes of only 8 KiB.
        block = os.urandom(4096)
        for nonblocking in (False, True):
            in_r, in_w = os.pipe()
            out_r, out_w = os.pipe()
            with (self.subTest(nonblocking=nonblocking),
                  os.fdopen(in_r, "rb") as stdin, os.fdopen(in_w, "wb") as feed,
                  os.fdopen(out_r, "rb") as drain, os.fdopen(out_w, "wb") as stdout):
                for fd in (in_r, out_w):
                    os.set_blocking(fd, not nonblocking)
                with child("-q", stdin=stdin, stdout=stdout) as proc:
                    stdin.close()
                    stdout.close()
                    for _ in range(512):
                        feed.write(block)
                        feed.flush()
                        self.assertEqual(drain.read(len(block)), block)
                    self.in_kernel(proc)
                    feed.close()
                    self.assertEqual(proc.wait(timeout=2), 0, proc.stderr.read())

    def test_pipe_size(self):
        # Only a pipe of ordinary size is enlarged.
        for size, expected in ((4096, 4096), (MIB, MIB)):
            r, w = os.pipe()
            with os.fdopen(r, "rb") as reader, os.fdopen(w, "wb") as writer:
                fcntl.fcntl(w, fcntl.F_SETPIPE_SZ, size)
                with child("-q", stdout=writer) as proc:
                    writer.close()
                    proc.communicate(b"x", timeout=2)
                self.assertEqual(fcntl.fcntl(reader, fcntl.F_GETPIPE_SZ), expected)
                self.assertEqual(reader.read(), b"x")

    def test_stop_and_continue(self):
        with child() as proc:
            proc.stdin.write(b"one")
            proc.stdin.flush()
            self.assertEqual(read_until(proc.stdout.fileno(), b"one"), b"one")
            proc.send_signal(signal.SIGSTOP)
            time.sleep(.05)
            proc.send_signal(signal.SIGCONT)
            time.sleep(.05)
            output, err = proc.communicate(b"two", timeout=2)
            self.assertEqual((proc.returncode, output), (0, b"two"), err)
            self.summary(err, 6, b"6 B")

    def test_switch_to_nonblocking(self):
        # The flag belongs to the open pipe, so another program can set it during the copy.
        data = os.urandom(3 * MIB)
        in_r, in_w = os.pipe()
        out_r, out_w = os.pipe()
        with (os.fdopen(in_r, "rb") as stdin, os.fdopen(in_w, "wb") as feed,
              os.fdopen(out_r, "rb") as drain, os.fdopen(out_w, "wb") as stdout,
              child(stdin=stdin, stdout=stdout) as proc):
            feed.write(b"one")
            feed.flush()
            self.assertEqual(read_until(out_r, b"one"), b"one")
            for fd in (in_r, out_w):
                os.set_blocking(fd, False)
            stdin.close()
            stdout.close()
            def produce():
                with feed:
                    feed.write(data)
            worker = threading.Thread(target=produce)
            worker.start()
            time.sleep(.1)
            received = drain.read(2 * MIB)
            self.in_kernel(proc)
            self.assertEqual(received + drain.read(), data)
            worker.join(1)
            self.assertEqual(proc.wait(timeout=2), 0)
            self.summary(proc.stderr.read(), 3 + len(data))

    def test_stalled_socket_frees_the_writer(self):
        # Waiting on the socket must not lock the input pipe: a non-blocking writer would hang.
        ours, theirs = socket.socketpair()
        with ours, theirs, child("-q", stdout=theirs) as proc:
            theirs.close()
            fd = proc.stdin.fileno()
            os.set_blocking(fd, False)
            sent = []
            def produce():
                deadline = time.monotonic() + .5
                while time.monotonic() < deadline:
                    try:
                        sent.append(os.write(fd, bytes(65536)))
                    except BlockingIOError:
                        time.sleep(.01)
            worker = threading.Thread(target=produce, daemon=True)
            worker.start()
            worker.join(1.5)
            stuck = worker.is_alive()
            ours.settimeout(2)
            received = len(ours.recv(65536))
            worker.join(2)
            proc.stdin.close()
            while chunk := ours.recv(65536):
                received += len(chunk)
            self.assertFalse(stuck)
            self.assertEqual(received, sum(sent))
            self.assertEqual(proc.wait(timeout=2), 0)

    def test_display_moves_with_full_output(self):
        master, slave = pty.openpty()
        try:
            tty.setraw(slave)
            with child(stderr=slave) as proc:
                fd = proc.stdin.fileno()
                os.set_blocking(fd, False)
                deadline = time.monotonic() + .3
                while time.monotonic() < deadline:
                    try:
                        os.write(fd, bytes(65536))
                    except BlockingIOError:
                        time.sleep(.01)
                for _ in range(2):
                    read_until(master, rb"KiB[^\r\n]*/s", 1.5)
        finally:
            os.close(master)
            os.close(slave)

    def test_small_writes(self):
        # Naps between small writes must neither lose nor reorder anything.
        data = os.urandom(MIB)
        for step in (1000, 4096):
            with self.subTest(step=step), child(stdin=PIPE) as proc:
                fd = proc.stdin.fileno()
                def produce():
                    with proc.stdin:
                        for at in range(0, len(data), step):
                            os.write(fd, data[at:at + step])
                worker = threading.Thread(target=produce)
                worker.start()
                self.assertEqual(proc.stdout.read(), data)
                worker.join(1)
                self.assertEqual(proc.wait(timeout=2), 0)
                self.summary(proc.stderr.read(), len(data))

    def test_stop_and_go(self):
        # One byte at a time, each sent only after the last arrived.
        with child("-q") as proc:
            for i in range(2000):
                byte = bytes([i % 256])
                proc.stdin.write(byte)
                proc.stdin.flush()
                self.assertEqual(read_until(proc.stdout.fileno(), re.escape(byte)), byte)
            self.assertEqual(proc.communicate(timeout=2), (b"", b""))

    def test_append_sizes(self):
        # The buffer grows after the first full read, so check around both sizes.
        for size in (0, 1, 4095, 4096, 4097, 131071, 135168, 135169):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as folder:
                path = Path(folder, "out")
                path.write_bytes(b"head")
                data = os.urandom(size)
                with path.open("ab") as out:
                    result = subprocess.run([BIN, "-q"], input=data, stdout=out, timeout=2)
                self.assertEqual((result.returncode, path.read_bytes()), (0, b"head" + data))

    def test_buffer_grows_once(self):
        # A packet pipe hands over one 4 KiB write per read, however large the buffer is.
        data, count = os.urandom(4096), 20_000
        source, feed = os.pipe2(os.O_DIRECT)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "out")
            with path.open("ab") as out:
                proc = subprocess.Popen([BIN, "-q"], stdin=source, stdout=out)
            os.close(source)
            with os.fdopen(feed, "wb", buffering=0) as stdin:
                for _ in range(count):
                    stdin.write(data)
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(path.read_bytes(), data * count)
        # Clearing a new buffer for every read takes longer than the system calls do.
        self.assertLess(usage.ru_utime, usage.ru_stime / 2)

    def test_end_of_input_with_full_output(self):
        # Nothing is left to write, so an undrained pipe must not hold the program up.
        for source in ("file", "pipe", "nonblocking pipe"):
            in_r, in_w = os.pipe()
            out_r, out_w = os.pipe()
            with (self.subTest(source=source), tempfile.TemporaryFile() as file,
                  os.fdopen(in_r, "rb") as stdin, os.fdopen(in_w, "wb") as feed,
                  os.fdopen(out_r, "rb") as drain, os.fdopen(out_w, "wb") as stdout):
                size = fcntl.fcntl(out_w, fcntl.F_SETPIPE_SZ, MIB)
                data = os.urandom(size)
                file.write(data)
                file.seek(0)
                os.set_blocking(in_r, source != "nonblocking pipe")
                with child(stdin=file if source == "file" else stdin, stdout=stdout) as proc:
                    stdin.close()
                    stdout.close()
                    if source != "file":
                        feed.write(data)
                        feed.flush()
                        time.sleep(.1)
                    feed.close()
                    self.assertEqual(proc.wait(timeout=2), 0)
                    self.summary(proc.stderr.read(), size)
                    self.assertEqual(drain.read(), data)
