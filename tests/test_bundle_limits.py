import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lamassu.archive import Archive, MAX_BUNDLE_BYTES
from test_archive import fixture


class BundleLimitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = Archive(self.root / "source.sqlite")
        self.addCleanup(self.source.close)

    def assert_round_trip(self, collection):
        raw = self.source.export()
        self.assertLess(len(raw), MAX_BUNDLE_BYTES)
        bundle = json.loads(raw)
        self.assertEqual(len(bundle[collection]), 10_000)
        with Archive(self.root / "restored.sqlite") as restored:
            bundle[collection].append(None)
            with self.assertRaisesRegex(ValueError, f"10000 {collection}"):
                restored.restore(json.dumps(bundle).encode())
            self.assertEqual(restored.stats()["revisions"], 0)
            restored.restore(raw)
            self.assertTrue(restored.verify()["ok"])
            self.assertEqual(restored.export(), raw)

    def assert_export_refused(self, collection):
        before = self.source.path.read_bytes()
        files = set(self.root.iterdir())
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "lamassu",
                "--database",
                str(self.source.path),
                "export",
                str(self.root / "bundle.json"),
            ],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"10000 {collection}", result.stderr)
        self.assertEqual(set(self.root.iterdir()), files)
        self.assertEqual(self.source.path.read_bytes(), before)

    def test_record_limit(self):
        # Batch the synthetic revisions in one transaction.
        with self.source.connection:
            for i in range(10_000):
                self.source._ingest(fixture(external_id=str(i)), "2026-01-01T00:00:00Z")
        self.assert_round_trip("records")
        self.source.ingest(fixture(external_id="extra"))
        self.assert_export_refused("records")

    def test_link_limit(self):
        a = self.source.ingest(fixture())["record_id"]
        b = self.source.ingest(fixture(external_id="second"))["record_id"]
        # Restore valid links in bulk to avoid scanning every prior link per insert.
        bundle = json.loads(self.source.export())
        for i in range(10_000):
            key = json.dumps([a, b, "supports", str(i)])
            bundle["links"].append(
                dict(
                    link_id=hashlib.sha256(key.encode()).hexdigest(),
                    source_id=a,
                    target_id=b,
                    relation="supports",
                    reason=str(i),
                    created_at="2026-01-01T00:00:00Z",
                )
            )
        self.source.restore(json.dumps(bundle).encode())
        self.assert_round_trip("links")
        self.source.link(a, b, "supports", "extra")
        self.assert_export_refused("links")
