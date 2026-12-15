"""Backup/restore guard regressions using temporary SQLite files only."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts import psx_activation_audit as audit


class ActivationAuditSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='psx-backup-guard-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def database(self, path):
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE users(id INTEGER PRIMARY KEY, payload BLOB)')
            db.execute('CREATE TABLE history(id INTEGER PRIMARY KEY, value TEXT)')
            db.execute('INSERT INTO users VALUES(1, ?)', (b'\x00\xff',))
            db.execute('INSERT INTO history VALUES(1, ?)', ('original history',))
            db.commit()

    def test_readonly_never_creates_a_missing_database(self):
        missing = self.root/'missing.sqlite3'
        with self.assertRaises(sqlite3.OperationalError):
            audit.readonly(missing)
        self.assertFalse(missing.exists())

    def test_readonly_connection_rejects_writes(self):
        path = self.root/'source.sqlite3'
        self.database(path)
        before = audit.digest(path)
        with closing(audit.readonly(path)) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('DELETE FROM history')
        self.assertEqual(audit.digest(path), before)

    def test_consistent_backup_and_restoration_preserve_all_tables_and_blobs(self):
        source, backup, restored = [self.root/n for n in ('source.sqlite3','backup.sqlite3','restored.sqlite3')]
        self.database(source)
        source_hash = audit.digest(source)
        with closing(audit.readonly(source)) as src, closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
        with closing(audit.readonly(backup)) as src, closing(sqlite3.connect(restored)) as dst:
            src.backup(dst)
        with closing(audit.readonly(source)) as src, closing(audit.readonly(restored)) as dst:
            self.assertEqual(audit.inventory(src), audit.inventory(dst))
            self.assertEqual(dst.execute('SELECT payload FROM users').fetchone()[0], b'\x00\xff')
        self.assertEqual(source_hash, audit.digest(source))

    def test_evidence_files_cannot_overwrite_earlier_artifacts(self):
        target = self.root/'evidence.json'
        audit.write_json(target, {'original':True})
        before = audit.digest(target)
        with self.assertRaises(FileExistsError):
            audit.write_json(target, {'replacement':True})
        self.assertEqual(audit.digest(target), before)

    def test_rehearsal_refuses_directories_outside_backup_area(self):
        with patch.object(audit, 'configured', return_value=(None, self.root/'live.sqlite3')):
            with self.assertRaisesRegex(RuntimeError, 'backup directory'):
                audit.rehearse(self.root)

    def test_rehearsal_refuses_application_database_as_backup(self):
        directory = self.root/'backups'/'psx-session05a'/'test'
        directory.mkdir(parents=True)
        source = directory/'database.sqlite3'
        self.database(source)
        audit.write_json(directory/'backup-verification.json', {'sha256':audit.digest(source)})
        audit.write_json(directory/'inspection.json', {})
        before = audit.digest(source)
        with patch.object(audit, 'ROOT', self.root), patch.object(audit, 'configured', return_value=(None, source)):
            with self.assertRaisesRegex(RuntimeError, 'Unsafe target'):
                audit.rehearse(directory)
        self.assertEqual(audit.digest(source), before)
        self.assertFalse((directory/'restored-rehearsal.sqlite3').exists())


if __name__ == '__main__':
    unittest.main()
