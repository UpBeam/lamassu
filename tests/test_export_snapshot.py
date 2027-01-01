import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lamassu.archive import Archive
from test_archive import fixture


class ExportSnapshotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.writer = Archive(self.root / "source.sqlite")
        self.addCleanup(self.writer.close)
        self.first = self.writer.ingest(fixture())["record_id"]

    def test_commit_between_record_and_link_reads_appears_on_next_export(self):
        # WAL lets the writer commit while the read-only CLI connection is active.
        mode = self.writer.connection.execute("PRAGMA journal_mode=WAL").fetchone()
        self.assertEqual(mode[0], "wal")
        before = self.writer.export()
        with Archive(self.writer.path, readonly=True) as reader:
            links = reader.links
            reads = 0

            def read_links():
                nonlocal reads
                reads += 1
                # Verification reads links first. Bundle assembly reads them again.
                if reads == 2:
                    new = self.writer.ingest(fixture(external_id="second"))
                    self.writer.link(self.first, new["record_id"], "supports", "new")
                return links()

            with patch.object(reader, "links", side_effect=read_links):
                during = reader.export()
            after = reader.export()

        self.assertEqual(self.writer.stats()["links"], 1)
        self.assertEqual(after, self.writer.export())
        self.assertNotEqual(before, after)
        for name, raw in [("during", during), ("after", after)]:
            with self.subTest(name=name), Archive(self.root / name) as restored:
                restored.restore(raw)
                self.assertTrue(restored.verify()["ok"])
                self.assertEqual(restored.export(), raw)
        self.assertEqual(during, before)

    def test_refused_export_releases_its_read_transaction(self):
        with self.writer.connection as db:
            db.execute("UPDATE messages SET text='altered'")
        with Archive(self.writer.path, readonly=True) as reader:
            with self.assertRaisesRegex(ValueError, "verification failed"):
                reader.export()
            self.assertFalse(reader.connection.in_transaction)

    def test_export_leaves_the_callers_transaction_open(self):
        db = self.writer.connection
        before = self.writer.export()
        db.execute("BEGIN")
        self.writer._ingest(fixture(external_id="pending"), "2026-01-01T00:00:00Z")
        self.assertNotEqual(self.writer.export(), before)
        self.assertTrue(db.in_transaction)
        db.rollback()
        self.assertEqual(self.writer.export(), before)
