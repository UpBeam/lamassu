"""Synthetic coverage baseline for the neutral v1 archive."""

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from lamassu.archive import Archive

CORPUS = Path(__file__).parent / "fixtures" / "compatibility"


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def assert_revisions(self, archive, sources):
        self.assertTrue(archive.verify()["ok"])
        stats = archive.stats()
        self.assertEqual(stats["conversations"], 1)
        self.assertEqual(stats["revisions"], 2)
        self.assertEqual(stats["messages"], 8)
        for record_id, raw in sources.items():
            record = archive.get(record_id)
            self.assertEqual(record["digest"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(record["provider"], "synthetic")
            self.assertEqual(record["external_id"], "garden")
            # Derive the expected projection independently of the archive parser.
            self.assertEqual(
                record["messages"],
                [
                    dict(
                        message_id=m["id"],
                        role=m["role"],
                        text=m["text"],
                        at=m.get("at"),
                    )
                    for m in json.loads(raw)["messages"]
                ],
            )

    def test_repeated_and_edited_sources_survive_restore(self):
        sources = {}
        with Archive(self.root / "source.sqlite") as archive:
            for name in ("original.json", "edited.json"):
                raw = (CORPUS / name).read_bytes()
                first = archive.ingest(raw)
                self.assertTrue(first["added"])
                sources[first["record_id"]] = raw
                self.assertEqual(archive.ingest(raw), {**first, "added": False})

            self.assert_revisions(archive, sources)
            bundle = archive.export()
        self.assertEqual(
            {
                r["record_id"]: base64.b64decode(r["raw_base64"], validate=True)
                for r in json.loads(bundle)["records"]
            },
            sources,
        )
        with Archive(self.root / "restored.sqlite") as restored:
            self.assertEqual(restored.restore(bundle)["records_added"], 2)
            self.assertEqual(restored.export(), bundle)
            self.assertEqual(restored.restore(bundle)["records_added"], 0)
            for record_id, raw in sources.items():
                repeat = restored.ingest(raw)
                self.assertFalse(repeat["added"])
                self.assertEqual(repeat["record_id"], record_id)
            self.assert_revisions(restored, sources)
            self.assertEqual(restored.export(), bundle)

    def test_unsupported_and_invalid_inputs_leave_no_partial_evidence(self):
        control = (CORPUS / "original.json").read_bytes()
        for name, nodes, edges, attachments in (
            ("fork.json", 3, 2, 0),
            ("attachments.json", 2, 0, 2),
            ("duplicate-id.json", 2, 0, 0),
            ("missing-offset.json", 1, 0, 0),
            ("truncated.txt", None, 0, 0),
        ):
            path = self.root / f"{name}.sqlite"
            with self.subTest(name=name), Archive(path) as archive:
                raw = (CORPUS / name).read_bytes()
                if nodes is not None:
                    messages = json.loads(raw)["messages"]
                    self.assertEqual(len(messages), nodes)
                    self.assertEqual(sum("parent_id" in m for m in messages), edges)
                    count = sum(len(m.get("attachments", [])) for m in messages)
                    self.assertEqual(count, attachments)

                archive.ingest(control)
                before = archive.export()
                stats = archive.stats()
                error = ValueError if nodes is not None else json.JSONDecodeError
                with self.assertRaises(error):
                    archive.ingest(raw)
                self.assertEqual(archive.stats(), stats)
                self.assertEqual(archive.export(), before)
