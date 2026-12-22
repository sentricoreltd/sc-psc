"""Tests for sc-psc. Run: python -m unittest discover -s tests"""
import io
import json
import os
import socketserver
import struct
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
psc = SourceFileLoader("sc_psc", os.path.join(HERE, "..", "sc-psc")).load_module()
BASE = os.path.join(HERE, "baseline.json")
GOOD = os.path.join(HERE, "snapshot-good.json")
DRIFT = os.path.join(HERE, "snapshot-drift.json")


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def run(*args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = psc.main(list(args))
    return rc, buf.getvalue().splitlines()


class Check(unittest.TestCase):
    def test_good_snapshot_is_quiet(self):
        rc, lines = run("check", "-b", BASE, "--format", "text", GOOD)
        self.assertEqual(rc, 0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("OK pumphouse-plc: 4 registers"))

    def test_drift_missing_new(self):
        rc, lines = run("check", "-b", BASE, "--format", "json", DRIFT)
        self.assertEqual(rc, 1)
        got = {(f["rule"], f["register"]) for f in map(json.loads, lines)}
        self.assertEqual(got, {("PSC-DRIFT", "hr:1"), ("PSC-MISSING", "coil:0"),
                               ("PSC-NEW", "coil:5")})

    def test_within_tolerance_is_quiet(self):
        base = load(BASE)
        self.assertEqual(psc.compare(base, {"registers": {
            "hr:0": 1, "hr:1": 450, "hr:2": 115, "coil:0": 1}}), [])

    def test_only_new_registers_exit_zero(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"registers": {"hr:0": 1, "hr:1": 450, "hr:2": 120,
                                     "coil:0": 1, "hr:9": 7}}, f)
        try:
            rc, lines = run("check", "-b", BASE, "--format", "text", f.name)
            self.assertEqual(rc, 0)
            self.assertTrue(lines[0].startswith("NOTE PSC-NEW"))
        finally:
            os.unlink(f.name)

    def test_baseline_round_trip(self):
        rc, lines = run("baseline", "--tol", "2", GOOD)
        self.assertEqual(rc, 0)
        base = json.loads("\n".join(lines))
        self.assertEqual(base["registers"]["hr:1"], {"value": 450, "tol": 2, "name": ""})
        self.assertEqual(psc.compare(base, load(GOOD)), [])


class FakePLC(socketserver.BaseRequestHandler):
    """Answers Modbus TCP read requests with fixed values."""
    HR = [1, 450, 120]
    COILS = [1, 0, 1]

    def handle(self):
        hdr = self.request.recv(7)
        tid, _, length, unit = struct.unpack(">HHHB", hdr)
        func, start, count = struct.unpack(">BHH", self.request.recv(length - 1))
        if func == 3:
            data = struct.pack(">%dH" % count, *self.HR[start:start + count])
        else:
            byte = sum(b << i for i, b in enumerate(self.COILS[start:start + count]))
            data = bytes([byte])
        pdu = bytes([func, len(data)]) + data
        self.request.sendall(struct.pack(">HHHB", tid, 0, len(pdu) + 1, unit) + pdu)


class Read(unittest.TestCase):
    def test_read_from_fake_plc(self):
        srv = socketserver.TCPServer(("127.0.0.1", 0), FakePLC)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            rc, lines = run("read", "--host", "127.0.0.1", "--port", str(port),
                            "--name", "pumphouse-plc", "--hr", "0:3",
                            "--coils", "0:1")
            self.assertEqual(rc, 0)
            snap = json.loads("\n".join(lines))
            self.assertEqual(snap["registers"],
                             {"hr:0": 1, "hr:1": 450, "hr:2": 120, "coil:0": 1})
            self.assertEqual(psc.compare(load(BASE), snap), [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_write_function_refused(self):
        with self.assertRaises(ValueError):
            psc.modbus_read("127.0.0.1", 1, 1, 6, 0, 1)


if __name__ == "__main__":
    unittest.main()
