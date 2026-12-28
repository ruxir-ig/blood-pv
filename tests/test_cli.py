"""Black-box tests for blood-pv on Linux."""

import fcntl
import hashlib
import os
from pathlib import Path
import pty
import re
import select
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
