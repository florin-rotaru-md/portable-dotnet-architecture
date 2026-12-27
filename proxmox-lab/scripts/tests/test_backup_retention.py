"""Run with python3 -B -m unittest discover -s tests. No host tools are executed."""
import calendar
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

spec = importlib.util.spec_from_file_location("retention", Path(__file__).resolve().parents[1] / "backup-retention.py")
retention = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retention)


class WalTests(unittest.TestCase):
    def test_segment_name_matches_postgres_naming(self):
        self.assertEqual("000000010000000000000012", retention.segment_name(1, "0/12000028"))
        self.assertEqual("0000000200000001000000A0", retention.segment_name(2, "1/A0000000"))
        self.assertEqual("000000010000000200000000", retention.segment_name(1, "2/0"))

    def test_base_start_uses_the_lowest_range(self):
        manifest = {"WAL-Ranges": [{"Timeline": 2, "Start-LSN": "0/30000000", "End-LSN": "0/31000000"},
                                   {"Timeline": 1, "Start-LSN": "0/2A000028", "End-LSN": "0/30000000"}]}
        self.assertEqual("00000001000000000000002A", retention.base_start_segment(manifest))

    def test_prune_keeps_the_cutoff_later_files_and_history(self):
        names = ["000000010000000000000010.zst", "000000010000000000000011.partial.zst",
                 "000000010000000000000011.00000028.backup.zst", "000000010000000000000012.zst",
                 "000000020000000000000013.zst", "00000002.history.zst", "cron.log", "x.zst.diverged-1"]
        pruned = list(retention.wal_prune(names, "000000010000000000000012"))
        self.assertEqual(["000000010000000000000010.zst", "000000010000000000000011.partial.zst",
                          "000000010000000000000011.00000028.backup.zst"], pruned)

    def test_prune_ignores_the_timeline_like_pg_archivecleanup(self):
        self.assertEqual(["000000010000000000000011.zst"],
                         list(retention.wal_prune(["000000010000000000000011.zst"], "000000020000000000000012")))

    def test_prune_refuses_a_cutoff_that_is_not_a_wal_name(self):
        with self.assertRaises(ValueError):
            list(retention.wal_prune(["000000010000000000000011.zst"], ""))


class RetentionTests(unittest.TestCase):
    def test_vzdump_keeps_newest_per_vm_and_takes_siblings(self):
        names = ["vzdump-qemu-1022-2026_04_01-04_15_00.vma.zst", "vzdump-qemu-1022-2026_04_01-04_15_00.log",
                 "vzdump-qemu-1022-2026_04_01-04_15_00.vma.zst.notes",
                 "vzdump-qemu-1022-2026_07_01-04_15_00.vma.zst", "vzdump-qemu-1022-2026_09_13-08_02_34.vma.zst",
                 "vzdump-qemu-1021-2026_04_01-04_15_00.vma.zst"]
        self.assertEqual(["vzdump-qemu-1022-2026_04_01-04_15_00.vma.zst",
                          "vzdump-qemu-1022-2026_04_01-04_15_00.log",
                          "vzdump-qemu-1022-2026_04_01-04_15_00.vma.zst.notes"],
                         list(retention.vzdump_prune(names, 2)))

    def test_newest_prune_accepts_rclone_directory_listing(self):
        names = ["20260906T004500Z/", "20260913T004500Z/", "20260830T004500Z/", "incoming/"]
        self.assertEqual(["20260830T004500Z"], list(retention.newest_prune(names, 2)))

    def test_older_than(self):
        now = time.mktime(time.strptime("20260913-120000", "%Y%m%d-%H%M%S"))
        names = ["globals_20260801-001501.sql.gz", "waa_ro_app_20260912-001501.dump", "cron.log"]
        self.assertEqual(["globals_20260801-001501.sql.gz"], list(retention.older_than(names, 30, now)))

    def test_newest_age_per_kind(self):
        now = time.mktime(time.strptime("20260913-120000", "%Y%m%d-%H%M%S"))
        vzdumps = ["vzdump-qemu-1022-2026_09_13-08_00_00.vma.zst", "vzdump-qemu-1022-2026_07_01-04_15_00.vma.zst",
                   "vzdump-qemu-1021-2026_09_13-11_00_00.vma.zst"]
        name, hours = retention.newest_age(vzdumps, "vzdump", "1022", now)
        self.assertEqual(("vzdump-qemu-1022-2026_09_13-08_00_00.vma.zst", 4.0), (name, round(hours, 1)))
        self.assertIsNone(retention.newest_age(vzdumps, "vzdump", "1020", now))
        name, _ = retention.newest_age(["20260906T004500Z/", "20260913T004500Z/"], "base", "", now)
        self.assertEqual("20260913T004500Z", name)
        name, hours = retention.newest_age(["pve-config-pve1-20260913-024001.tar.gz",
                                            "pve-config-pve2-20260913-114001.tar.gz"], "stamped", "pve-config-pve1-", now)
        self.assertEqual(("pve-config-pve1-20260913-024001.tar.gz", 9.3), (name, round(hours, 1)))


class OldestCopyTests(unittest.TestCase):
    NOW = time.mktime(time.strptime("20260913-120000", "%Y%m%d-%H%M%S"))

    def test_a_copy_is_as_old_as_its_name_says_whenever_it_was_uploaded(self):
        uploaded = "2026-09-13 05:00:00"
        for path, days in (("vzdump/vzdump-qemu-1022-2026_01_01-04_15_00.vma.zst", 255), ("postgres/logical/globals_20260913-001501.sql.gz", 0),
                           ("config/pve1/pve-config-pve1-20260913-024001.tar.gz", 0), ("educa/removed/20260301-050000/documents/u/01/02.pdf", 196)):
            found, age = retention.oldest_age([f"{uploaded};{path}"], self.NOW)
            self.assertEqual((path, days), (found, int(age)))
        _, age = retention.oldest_age([f"{uploaded};postgres/base/20260906T120000Z/base.tar.zst"], calendar.timegm((2026, 9, 13, 12, 0, 0)))
        self.assertEqual(7, age)

    def test_a_name_without_a_date_is_as_old_as_its_file(self):
        for modified in ("2026-09-12 12:00:00", "2026-09-12 12:00:00.123456", str(int(self.NOW - 86400)), f"{self.NOW - 86400:.10f}"):
            _, age = retention.oldest_age([f"{modified};postgres/wal/000000010000000000000010.zst"], self.NOW)
            self.assertEqual(1, round(age, 3))
        _, age = retention.oldest_age(["2026-09-12 12:00:00;a/20269999-999999.bin"], self.NOW)
        self.assertEqual(1, age)

    def test_the_oldest_of_all_is_told_and_nothing_is_told_of_nothing(self):
        lines = ["2026-09-13 05:00:00;b_20260901-000000.dump", "2026-09-13 05:00:00;a;b_20260801-000000.dump", "2026-09-10 05:00:00;c"]
        self.assertEqual("a;b_20260801-000000.dump", retention.oldest_age(lines, self.NOW)[0])
        out = io.StringIO()
        self.assertEqual((0, ""), (retention.main(["x", "oldest-age"], stdin=io.StringIO("\n"), stdout=out, now=self.NOW), out.getvalue()))
        self.assertEqual(0, retention.main(["x", "oldest-age"], stdin=io.StringIO("\n".join(lines)), stdout=out, now=self.NOW))
        self.assertEqual("a;b_20260801-000000.dump\t43.5\n", out.getvalue())


class RestorePlanTests(unittest.TestCase):
    def plan(self, *named, there=(), files=(), removed=()):
        return list(retention.restore_plan("educa", named, there, files, removed))

    def test_each_file_the_database_names_is_found_once(self):
        self.assertEqual(
            [("there", "a"), ("files", "b"), ("removed/20260902-050000", "c"), ("nowhere", "d")],
            self.plan("educa/a\t1\tx", "educa/b\t2\t-", "educa/c\t-\t-", "educa/d\t4\tx",
                      there=["1;a"], files=["1;a", "2;b", "9;not named"],
                      removed=["3;20260901-050000/c", "3;20260902-050000/c", "4;20260902-050000/not named"]))

    def test_a_file_of_another_size_is_not_the_one_the_database_names(self):
        self.assertEqual([("files", "a"), ("removed/20260901-050000", "b"), ("nowhere", "c")],
                         self.plan("educa/a\t5\t-", "educa/b\t5\t-", "educa/c\t5\t-", there=["0;a", "4;b"], files=["5;a", "4;b", "4;c"],
                                   removed=["5;20260901-050000/b", "4;20260902-050000/b"]))

    def test_a_file_that_is_no_such_list_restores_nothing(self):
        for line in ("educa/a", "educa/a 1 x", "other/a\t1\tx", "educa/a\tone\tx", "<html>"):
            with self.assertRaises(ValueError):
                self.plan(line)

    def test_the_command_reads_its_four_files(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [os.path.join(directory, name) for name in ("list", "there", "files", "removed")]
            for path, content in zip(paths, ("educa/a\t1\tx\neduca/b\t2\tx\n", "", "1;a\n", "")):
                with open(path, "w", encoding="utf-8", newline="\n") as file:
                    file.write(content)
            out = io.StringIO()
            self.assertEqual(0, retention.main(["x", "restore-plan", "educa", *paths], stdout=out))
            self.assertEqual("files\ta\nnowhere\tb\n", out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(1, retention.main(["x", "restore-plan", "other", *paths], stdout=out))


class CliTests(unittest.TestCase):
    def test_wal_start_reads_a_manifest_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as manifest:
            json.dump({"WAL-Ranges": [{"Timeline": 1, "Start-LSN": "0/12000028", "End-LSN": "0/12000158"}]}, manifest)
        try:
            out = io.StringIO()
            self.assertEqual(0, retention.main(["x", "wal-start", manifest.name], stdout=out))
            self.assertEqual("000000010000000000000012\n", out.getvalue())
        finally:
            os.unlink(manifest.name)

    def test_prune_commands_read_stdin(self):
        out = io.StringIO()
        stdin = io.StringIO("000000010000000000000010.zst\n000000010000000000000013.zst\n")
        self.assertEqual(0, retention.main(["x", "wal-prune", "000000010000000000000012"], stdin=stdin, stdout=out))
        self.assertEqual("000000010000000000000010.zst\n", out.getvalue())

    def test_unknown_command_is_a_usage_error(self):
        self.assertEqual(2, retention.main(["x", "nope"], stdin=io.StringIO(""), stdout=io.StringIO()))


if __name__ == "__main__":
    unittest.main()
