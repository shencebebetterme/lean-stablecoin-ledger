"""Offline acceptance, rejection, incompleteness and binding tests for real RPC exports."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "examples/rpc"
sys.path.insert(0, str(ROOT / "scripts"))
import export_sqlite
import from_rpc
import merchant
import model
import rpc_fixtures
import rpc_input


def invoke(script, status, *args, error=""):
    run = subprocess.run([sys.executable, "-B", "-S", ROOT / "scripts" / script, *args],
                         capture_output=True, timeout=300)
    assert run.returncode == status, (script, args, run.returncode, run.stderr[-1500:])
    assert error in run.stderr.decode("utf-8")
    return run.stdout


def read(folder):
    return {n: (folder / n).read_bytes() for n in rpc_input.INPUTS}


def partial(folder, last):
    """Retain complete raw receipts and SQL snapshots through the specified cut."""
    inputs = read(folder)
    inputs["views.json"] = from_rpc.render(dict(views=json.loads(inputs["views.json"])["views"][:last+1]))
    for file in ("journal.csv", "balances.csv"):
        rows = inputs[file].splitlines(keepends=True)
        inputs[file] = rows[0] + b"".join(r for r in rows[1:] if int(r.split(b",")[0]) <= last)
    return inputs


def materialize(folder, inputs):
    folder.mkdir()
    for key, data in inputs.items():
        (folder / key).write_bytes(data)
    return folder


def check_live(folder, kind):
    expected = read(FIX / kind)
    assert read(folder / "good") == expected
    expected["journal.csv"] = (FIX / "controls" / (kind + "-by-amount.csv")).read_bytes()
    assert read(folder / "by-amount") == expected
    assert read(folder / "duplicate") == read(FIX / (kind + "-duplicate"))
    assert read(folder / "refund-pending") == partial(FIX / kind, 3)
    print(f"Four native {kind} RPC and SQLite exports reproduced byte for byte.")


class Native(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="receipt-export-")
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)

    def test_proof_and_replay(self):
        for label in ("openzeppelin", "circle"):
            original = FIX / label
            out = self.path / label
            report = json.loads(invoke("from_rpc.py", 0, original, out))
            self.assertEqual(report, json.loads((out / "report.json").read_bytes()))
            self.assertEqual(report, json.loads(invoke("from_rpc.py", 0, original, out, "--verify")))
            self.assertTrue(report["verified"] and report["accepted"] and report["allReceipts"])
            self.assertEqual(report["ledger"]["qualified"], [0, 2, 2, 2, 3])
            self.assertEqual(report["ledger"]["lastPosted"], [984566, 1234567])
            self.assertEqual([o["state"] for o in report["orders"]], ["partiallyRefunded", "paid"])
            self.assertEqual(report["inputs"], {k: sha256(v).hexdigest() for k, v in read(original).items()})
            self.assertEqual(json.loads(invoke("verify.py", 0, out / "trace.json", "--verify",
                                               out / "Proof.lean")), report["ledger"])
            native = (out / "Evidence.lean").read_text()
            self.assertIn("theorem settled", native)
            x, y = report["orders"]
            a, b = x["events"][0], y["events"][0]
            self.assertEqual((a["logIndex"], b["logIndex"]), (1, 0))
            self.assertEqual(a["txHash"], b["txHash"])
            for current, old in ((a, x["orphaned"][0]), (b, y["orphaned"][0])):
                self.assertEqual(old["txHash"], current["txHash"])
                self.assertNotEqual(old["blockHash"], current["blockHash"])

    def test_local_faults_and_refunds(self):
        for name in ("openzeppelin", "circle"):
            files = read(FIX / name)
            files["journal.csv"] = (FIX / "controls" / (name + "-by-amount.csv")).read_bytes()
            src = materialize(self.path / name, files)
            status, report, proofs = from_rpc.reconcile(src)
            self.assertEqual((status, report["reason"]), (1, "journal"))
            self.assertEqual(report["ledger"]["frame"], 1)
            diff = report["ledger"]["discrepancy"]
            self.assertEqual((diff["extra"]["orderId"], diff["missing"]["orderId"]), (4101, 4102))
            self.assertIn(b"theorem refused", proofs["Evidence.lean"])
            self.assertIn(b"theorem refuted", proofs["Proof.lean"])
            status, report, _ = from_rpc.reconcile(FIX / (name + "-duplicate"))
            self.assertEqual((status, report["reason"]), (1, "limit"))
            pending = materialize(self.path / ("pending-" + name), partial(FIX / name, 3))
            status, report, proofs = from_rpc.reconcile(pending)
            self.assertEqual(status, 3)
            self.assertTrue(report["verified"] and report["ledger"]["accepted"] and not report["accepted"])
            item = report["orders"][0]
            self.assertEqual((item["state"], item["posted"], item["wallet"]), ("refundPending", 1234567, 984566))
            self.assertNotIn(b"theorem settled", proofs["Evidence.lean"])
            self.assertIn(b"theorem noUnconfirmedCredit", proofs["Evidence.lean"])

    def test_mints(self):
        for label, index in (("mint", 0), ("mint-circle", 1)):
            src = self.path / label
            invoke("capture_mint.py", 0, FIX / label / "views.json", src)
            self.assertEqual(read(src), read(FIX / label))
            status, report, proofs = from_rpc.reconcile(src)
            self.assertEqual(status, 0)
            self.assertEqual({x["events"][0]["logIndex"] for x in report["orders"]}, {index})
            self.assertIn(b"Rpc.MintValid", proofs["Proof.lean"])
            self.assertIn(b"theorem settled", proofs["Evidence.lean"])
            raw = json.loads(proofs["trace.json"])
            self.assertTrue(all(o["payer"] == "0x" + "0" * 40 for o in raw["policy"]["orders"]))
            raw["profile"] = "stablecoin-ledger/1"
            self.assertEqual(model.issue(raw)[0]["reason"], "policy")
        for label, args, code, reason in [
            ("swapped", ["--swap-orders"], 0, None),
            ("pending", ["--pending"], 3, "confirmations"),
            ("rollback", ["--rollback", FIX / "controls/rollback.json"], 3, "orphaned"),
        ]:
            source, out = self.path / label, self.path / (label + "-out")
            invoke("capture_mint.py", 0, FIX / "mint/views.json", source, *args)
            report = json.loads(invoke("from_rpc.py", code, source, out))
            self.assertEqual(report["reason"], reason)
            self.assertTrue(report["verified"] and report["ledger"]["accepted"])
            invoke("verify.py", 0, out / "trace.json", "--verify", out / "Proof.lean")
            if code == 3:
                self.assertEqual(report["ledger"]["lastPosted"], [0, 0])
            if label == "rollback":
                self.assertEqual(report["ledger"]["batchRows"], 4)
                self.assertEqual(len(report["orders"][0]["orphaned"]), 1)

    def test_missing_evidence(self):
        for missing in [None, {"views": []}, {"views": [None]}]:
            files = read(FIX / "mint")
            files["views.json"] = from_rpc.render(missing)
            with self.assertRaises(rpc_input.Pending):
                rpc_input.load(files)
        for i, edit in enumerate([
                lambda v: v["receipts"].pop(),
                lambda v: v.update(receipts=[None]),
                lambda v: v["balances"].pop(),
                lambda v: v["balances"].__setitem__(0, None),
                lambda v: v["blocks"].pop(0),
                lambda v: v["receipts"][0].pop("logs"),
                lambda v: v.update(chainId={"jsonrpc": "2.0", "id": 1, "error": {"code": -1}}),
                lambda v: v.update(anchor=None),
                lambda v: v["decimals"].pop("result")]):
            files = read(FIX / "mint")
            raw = json.loads(files["views.json"])
            edit(raw)
            files["views.json"] = from_rpc.render(raw)
            with self.subTest(i=i), self.assertRaises(rpc_input.Pending):
                rpc_input.load(files)
        for i, item in enumerate(["absent", "account"]):
            files = read(FIX / "mint")
            if item == "absent":
                del files["journal.csv"]
            else:
                files["balances.csv"] = files["balances.csv"].splitlines(keepends=True)[0]
            source = materialize(self.path / str(i), files)
            out = self.path / f"out{i}"
            report = json.loads(invoke("from_rpc.py", 3, source, out))
            self.assertEqual(report["reason"], "missingEvidence")
            self.assertFalse(report["accepted"] or report["verified"])
            self.assertEqual([x.name for x in out.iterdir()], ["report.json"])
            self.assertEqual(report, json.loads(invoke("from_rpc.py", 3, source, out, "--verify")))

    def test_invalid_rpc(self):
        def first(v):
            return v["receipts"][0]["logs"][0]

        tests = [
            lambda v: v.update(chainId="0x07a69"),
            lambda v: v.update(chainId="0x7a68"),
            lambda v: v["decimals"].update(result="0x" + "00"*31 + "05"),
            lambda v: v["decimals"].update(blockHash=v["blocks"][0]["hash"]),
            lambda v: v["blocks"][0].update(parentHash=v["blocks"][1]["hash"]),
            lambda v: v["blocks"][0]["transactions"].clear(),
            lambda v: v["receipts"].append(v["receipts"][0]),
            lambda v: v["receipts"][0].update(status="0x0"),
            lambda v: v["receipts"][0].update(blockHash=v["blocks"][1]["hash"]),
            lambda v: v["transactions"][0].update(transactionIndex="0x1"),
            lambda v: first(v).update(transactionHash=v["receipts"][1]["transactionHash"]),
            lambda v: first(v).update(transactionIndex="0x1"),
            lambda v: first(v).update(blockNumber="0x1"),
            lambda v: first(v).update(removed=True),
            lambda v: first(v).update(removed=0),
            lambda v: first(v).update(logIndex="0x1"),
            lambda v: first(v)["topics"].__setitem__(1, "0x" + "aa"*32),
            lambda v: first(v)["topics"].pop(),
            lambda v: first(v).update(data="0x01"),
            lambda v: v["balances"][0].update(result="0x" + "0"*63 + "1"),
            lambda v: v["balances"][3].update(result="0x" + "0"*64),
            lambda v: v["balances"].append(v["balances"][0]),
        ]
        for i, edit in enumerate(tests):
            files = read(FIX / "mint")
            raw = json.loads(files["views.json"])
            edit(raw)
            files["views.json"] = from_rpc.render(raw)
            with self.subTest(i=i), self.assertRaises(ValueError) as err:
                rpc_input.load(files)
            self.assertNotIsInstance(err.exception, rpc_input.Pending)
        files = read(FIX / "mint")
        original = rpc_input.load(files)[0]
        raw = json.loads(files["views.json"])
        raw["receipts"].reverse()
        raw.pop("transactions")
        raw["anchor"] = {"jsonrpc": "2.0", "id": 21, "result": raw["anchor"]}
        files["views.json"] = from_rpc.render(raw)
        self.assertEqual(rpc_input.load(files)[0], original)

    def test_amount_and_journal(self):
        self.assertEqual(rpc_input.decimal("-0.000001", 6, "example", True)[0], -1)
        self.assertEqual(rpc_input.decimal("9223372036854.775807", 6, "x")[0], (1 << 63) - 1)
        self.assertEqual(rpc_input.decimal("-9223372036854.775808", 6, "x", True)[0], -(1 << 63))
        for bad in ["1.0000000", "1,000", "1e-6", "-0", "+1", "1.", ".1", "00", "1_0", " 1",
                    "１２", "9223372036854.775808", "-9223372036854.775809", 1.5]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rpc_input.decimal(bad, 6, "csv", True)
        for path, change in [
            ("policy.json", lambda raw: raw.replace(b'"version": 1', b'"version": 1, "version": 1')),
            ("policy.json", lambda raw: raw.replace(b'"1.000000"', b'1.0')),
            ("balances.csv", lambda raw: raw + raw.splitlines(keepends=True)[1]),
            ("journal.csv", lambda raw: raw.replace(b"1.000000", b"1.0000001")),
            ("journal.csv", lambda raw: raw.replace(b"delta", b"order_id")),
        ]:
            files = read(FIX / "mint")
            files[path] = change(files[path])
            with self.assertRaises(ValueError):
                rpc_input.load(files)
        files = read(FIX / "mint")
        files["journal.csv"] += files["journal.csv"].splitlines(keepends=True)[1]
        src = materialize(self.path / "duplicate", files)
        out = self.path / "out"
        report = json.loads(invoke("from_rpc.py", 1, src, out))
        self.assertEqual(report["reason"], "journal")
        self.assertIsNotNone(report["ledger"]["discrepancy"]["extra"])
        self.assertIn("theorem refused", (out / "Evidence.lean").read_text())
        self.assertEqual(report, json.loads(invoke("from_rpc.py", 1, src, out, "--verify")))

    def test_binding(self):
        src = materialize(self.path / "source", read(FIX / "mint"))
        out = self.path / "proof"
        invoke("from_rpc.py", 0, src, out)
        invoke("from_rpc.py", 2, src, out, error="already exists")
        raw = (src / "policy.json").read_bytes()
        (src / "policy.json").write_bytes(raw + b" ")
        invoke("from_rpc.py", 2, src, out, "--verify", error="certificate mismatch")
        (src / "policy.json").write_bytes(raw)
        for name in ("Proof.lean", "Evidence.lean", "trace.json", "report.json"):
            old = (out / name).read_bytes()
            (out / name).write_bytes(old + b"\n")
            invoke("from_rpc.py", 2, src, out, "--verify", error="certificate mismatch")
            (out / name).write_bytes(old)
        (out / "extra.txt").write_text("stale")
        invoke("from_rpc.py", 2, src, out, "--verify", error="file set mismatch")

    def test_sqlite_exports(self):
        folder = FIX / "openzeppelin"
        inputs = read(folder)
        _, _, p, _ = rpc_input.read_policy(inputs["policy.json"])
        dbfile = self.path / "live.sqlite"
        merchant.initialize(dbfile, p["orders"])
        copies = []
        for i, branch in enumerate(json.loads(inputs["views.json"])["views"]):
            merchant.refresh(dbfile, p, rpc_fixtures.merchant_view(branch, p))
            copies.append(self.path / f"cut-{i}.db")
            self.assertFalse(Path(str(dbfile) + "-wal").exists())
            shutil.copyfile(dbfile, copies[-1])
        before = [sha256(k.read_bytes()).digest() for k in copies]
        out = self.path / "external"
        invoke("export_sqlite.py", 0, folder / "policy.json", folder / "views.json", out, *copies)
        self.assertEqual(read(out), inputs)
        self.assertEqual(before, [sha256(k.read_bytes()).digest() for k in copies])
        invoke("export_sqlite.py", 2, folder / "policy.json", folder / "views.json",
               self.path / "incomplete", *copies[:-1], error="one backup")
        sidecar = Path(str(copies[-1]) + "-wal")
        sidecar.touch()
        with self.assertRaisesRegex(ValueError, "sidecar"):
            export_sqlite.exports(inputs["policy.json"], copies)
        sidecar.unlink()
        db = sqlite3.connect(copies[-1])
        try:
            with db:
                db.execute("UPDATE journal SET delta = delta - 1 WHERE seq = 1")
        finally:
            db.close()
        with self.assertRaisesRegex(ValueError, "prefix"):
            export_sqlite.exports(inputs["policy.json"], copies)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("tests require assertions")
    if len(sys.argv) == 4 and sys.argv[1] == "--compare":
        check_live(Path(sys.argv[2]), sys.argv[3])
    else:
        unittest.main(verbosity=2)
