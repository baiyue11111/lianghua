"""A commit is either visible or absent, and a missing part is not a dead store.

Three failures are pinned here, all from the same root cause: the manifest and
the Parquet folder used to be two authorities that could disagree.

* A commit that dies between ``COPY`` and ``COMMIT`` leaves a file no manifest
  names. Opening must not treat it as garbage it can delete at once -- the
  writer may still be about to name it -- and the store must stay readable.
* A manifest entry whose file vanished used to abort every open. The other
  tables have nothing to do with that part, and the damaged one must refuse to
  answer instead of answering with a short table.
* A file the manifest names must never be deleted by the sweep. An earlier
  version compared path spellings, and when they differed it deleted the whole
  table it was supposed to protect.
"""
import errno
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import storage
from market import build_data
from protocol import DataError, SQLQuery


ROOT = Path(__file__).resolve().parents[1]


def write_day(data, day, code='sh.600000'):
    data.put_rows('fx_bars', [{'code': code, 'date': f'2025-01-{day:02d}'}],
                  keys=('code', 'date'), updates=(), storage='parquet')


class DegradedOpenTests(unittest.TestCase):
    def test_a_missing_part_opens_and_only_that_table_refuses(self):
        with TemporaryDirectory() as root:
            data = build_data(Path(root))
            write_day(data, 1)
            write_day(data, 2)
            data.put_rows('fx_other', [{'code': 'sh.600001'}], keys=('code',),
                          updates=(), storage='parquet')
            data.close()

            parts = sorted((Path(root) / 'data/parquet/fx_bars').glob('*.parquet'))
            self.assertEqual(len(parts), 2)
            parts[0].unlink()

            reopened = storage.DataStore(root)
            try:
                self.assertIn('fx_bars', reopened.degraded())
                with self.assertRaises(DataError) as caught:
                    reopened.scan(SQLQuery('SELECT * FROM fx_bars'))
                self.assertEqual(caught.exception.code, 'data_corrupt')
                other = reopened.scan(SQLQuery('SELECT code FROM fx_other')).table.to_pylist()
                self.assertEqual(other, [{'code': 'sh.600001'}])
            finally:
                reopened.close()

    def test_a_degraded_table_refuses_writes_too(self):
        with TemporaryDirectory() as root:
            data = build_data(Path(root))
            write_day(data, 1)
            data.close()
            next((Path(root) / 'data/parquet/fx_bars').glob('*.parquet')).unlink()

            reopened = build_data(Path(root))
            try:
                with self.assertRaises(DataError):
                    reopened.put_rows('fx_bars', [{'code': 'sh.600000', 'date': '2025-01-09'}],
                                      keys=('code', 'date'), updates=(), storage='parquet')
            finally:
                reopened.close()


class StrayFileTests(unittest.TestCase):
    def test_a_new_stray_is_left_alone_on_open(self):
        # This is the window a live writer occupies: the file exists and the
        # manifest row is one COMMIT away. Deleting it here loses a write that
        # succeeded.
        with TemporaryDirectory() as root:
            data = build_data(Path(root))
            write_day(data, 1)
            data.close()
            stray = Path(root) / 'data/parquet/fx_bars/part-deadbeef.parquet'
            stray.write_bytes(b'not committed yet')

            reopened = storage.DataStore(root)
            try:
                self.assertTrue(stray.is_file())
                self.assertEqual(reopened.strays(), [str(stray.resolve())])
            finally:
                reopened.close()

    def test_a_stray_past_the_retention_window_is_reclaimed(self):
        with TemporaryDirectory() as root:
            data = build_data(Path(root))
            write_day(data, 1)
            data.close()
            stray = Path(root) / 'data/parquet/fx_bars/part-deadbeef.parquet'
            stray.write_bytes(b'debris')
            old = 0  # 1970: older than any retention window
            os.utime(stray, (old, old))

            reopened = storage.DataStore(root)
            try:
                self.assertFalse(stray.exists())
                self.assertEqual(reopened.strays(), [])
            finally:
                reopened.close()

    def test_a_file_the_manifest_names_is_never_swept(self):
        # The incident: the sweep compared spellings, and when they disagreed it
        # deleted every part the manifest still claimed.
        with TemporaryDirectory() as root:
            data = build_data(Path(root))
            write_day(data, 1)
            data.close()
            part = next((Path(root) / 'data/parquet/fx_bars').glob('*.parquet'))
            os.utime(part, (0, 0))

            reopened = storage.DataStore(root)
            try:
                self.assertTrue(part.is_file())
                self.assertEqual(reopened.verify('fx_bars'), 1)
            finally:
                reopened.close()


class CrashWindowTests(unittest.TestCase):
    def test_a_kill_between_copy_and_manifest_leaves_a_readable_store(self):
        with TemporaryDirectory() as root:
            data = build_data(Path(root))
            write_day(data, 1)
            data.close()

            child = f'''
import os, sys
sys.path.insert(0, {str(ROOT / "src")!r})
import storage
from market import build_data
storage.file_digest = lambda path: os._exit(137)
data = build_data({root!r})
data.put_rows("fx_bars", [{{"code": "sh.600000", "date": "2025-01-02"}}],
              keys=("code", "date"), updates=(), storage="parquet")
os._exit(0)
'''
            done = subprocess.run([sys.executable, '-c', child], capture_output=True, text=True)
            # 137 is the exit code of a write that died before its commit.
            self.assertEqual(done.returncode, 137, done.stderr)

            reopened = storage.DataStore(root)
            try:
                rows = reopened.scan(SQLQuery('SELECT date FROM fx_bars ORDER BY date')).table.to_pylist()
                self.assertEqual(rows, [{'date': '2025-01-01'}])
                self.assertEqual(reopened.verify('fx_bars'), 1)
                # The half-written part is debris, and open repaired nothing by
                # deleting it: it is too new to reclaim.
                self.assertEqual(len(reopened.strays()), 1)
            finally:
                reopened.close()


class DurableCommitTests(unittest.TestCase):
    def test_directory_sync_error_rolls_back_append_and_compaction(self):
        fsync = os.fsync

        def sync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, 'directory sync failed')
            fsync(fd)

        with TemporaryDirectory() as root:
            data = build_data(Path(root))
            try:
                write_day(data, 1)
                write_day(data, 2)
                with patch.object(os, 'fsync', sync):
                    with self.assertRaises(OSError):
                        write_day(data, 3)
                    with self.assertRaises(OSError):
                        data._store.compact('fx_bars')
            finally:
                data.close()
            reopened = storage.DataStore(root)
            try:
                self.assertEqual(reopened.verify('fx_bars'), 2)
                self.assertEqual(reopened.strays(), [])
                self.assertEqual(reopened.scan(SQLQuery(
                    'SELECT date FROM fx_bars ORDER BY date')).table.column(0).to_pylist(),
                    ['2025-01-01', '2025-01-02'])
            finally:
                reopened.close()

    def test_every_part_is_flushed_to_disk_before_the_manifest_names_it(self):
        calls = []
        original = storage.durable
        storage.durable = lambda path: calls.append(str(path))
        try:
            with TemporaryDirectory() as root:
                data = build_data(Path(root))
                write_day(data, 1)
                write_day(data, 2)
                data.close()
        finally:
            storage.durable = original
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(path.endswith('.parquet') for path in calls))


if __name__ == '__main__':
    unittest.main()
