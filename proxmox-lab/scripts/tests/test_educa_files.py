"""Run with python3 -B -m unittest discover -s tests, where bash, flock and rclone are installed; elsewhere it is skipped.

The three scripts run whole, against a bucket and an encrypted remote that are local directories of their own: no host
tool, no network and no key of anybody's.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
ORGANIZATION = "documents/o/0192f0c2aaaa7000800000000000000a"
HOUR = 3600
DAY = 24 * HOUR


@unittest.skipUnless(all(map(shutil.which, ("bash", "flock", "rclone"))) and not shutil.which("qm"), "needs bash, flock and rclone, off a Proxmox node")
class EducaFilesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.bucket = self.root / "r2/educa-storage/educa"
        self.bin = self.root / "bin"
        self.bin.mkdir(parents=True)
        self.tool("qm", "echo status: running")
        (self.root / "digi").mkdir()
        obscured = [subprocess.run(["rclone", "obscure", word], capture_output=True, text=True, check=True).stdout.strip()
                    for word in ("not a real password", "not a real salt")]
        (self.root / "rclone.conf").write_text(
            f"[r2-educa]\ntype = alias\nremote = {self.root}/r2\n\n[r2-educa-restore]\ntype = alias\nremote = {self.root}/r2\n\n"
            f"[digi-crypt]\ntype = crypt\nremote = {self.root}/digi\npassword = {obscured[0]}\npassword2 = {obscured[1]}\n")
        for name in ("a.pdf", "b.pdf", "c.pdf"):
            self.put(f"{ORGANIZATION}/{name}", name * 100)
        self.put("prospects/0192/0001/brosura.pdf", "brochure")
        self.put("media/0192/logo.webp", "public")
        self.put("probes/1.txt", "probe")

    # ── the scene ──────────────────────────────────────────────────────────────
    def tool(self, name, body):
        (self.bin / name).write_text(f"#!/bin/sh\n{body}\n")
        (self.bin / name).chmod(0o755)

    def put(self, path, content, age=2 * HOUR):
        file = self.bucket / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        os.utime(file, (time.time() - age,) * 2)

    def run_script(self, name, *arguments):
        environment = {**os.environ, "PATH": f"{os.environ['PATH']}:{self.bin}", "RCLONE_CONFIG": str(self.root / "rclone.conf"),
                       "EDUCA_FILES_LOG": str(self.root / "log"), "EDUCA_FILES_LOCK": str(self.root / "lock"), "EDUCA_FILES_LOCK_WAIT_S": "1"}
        return subprocess.run(["bash", str(SCRIPTS / f"{name}.sh"), *map(str, arguments)], capture_output=True, text=True, env=environment)

    def rclone(self, *arguments, content=None):
        return subprocess.run(["rclone", "--config", str(self.root / "rclone.conf"), *arguments], capture_output=True, text=True, input=content)

    def copied(self, tree):
        return sorted(self.rclone("lsf", "-R", "--files-only", f"digi-crypt:educa/{tree}").stdout.split())

    def nightly(self, *arguments, code=0):
        result = self.run_script("educa-files-offsite", *arguments)
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return result.stdout

    def listed(self, *paths, sums=True):
        """What stored-files writes of these files, as the bucket holds them now."""
        path = self.root / "list"
        path.write_text("".join(
            f"educa/{name}\t{(self.bucket / name).stat().st_size}\t{hashlib.sha256((self.bucket / name).read_bytes()).hexdigest() if sums else '-'}\n"
            for name in paths))
        return path

    def in_bucket(self):
        return sorted(str(file.relative_to(self.bucket)) for file in self.bucket.rglob("*") if file.is_file())

    def private(self):
        return [name for name in self.in_bucket() if not name.startswith(("media/", "probes/"))]

    def verified(self, check):
        return next(line for line in self.run_script("backup-verify").stdout.splitlines() if f"] {check}: " in line)

    # ── the nightly copy ───────────────────────────────────────────────────────
    def test_the_private_files_are_copied_encrypted_and_the_public_ones_are_not(self):
        output = self.nightly()
        self.assertIn("4 file(s)", output)
        self.assertEqual(self.private(), self.copied("files"))
        stored = [file for file in (self.root / "digi").rglob("*") if file.is_file()]
        self.assertEqual(5, len(stored))
        self.assertFalse([file for file in stored if b"a.pdf" in file.read_bytes() or "pdf" in str(file) or "0192" in str(file)])
        self.assertIn("[ OK ] educa-files: 4 file(s)", self.verified("educa-files"))

    def test_a_second_run_sends_nothing_again_even_after_a_restore_gave_the_files_a_new_time(self):
        self.nightly()
        before = {file: file.stat().st_mtime_ns for file in (self.root / "digi").rglob("*") if file.is_file()}
        self.put(f"{ORGANIZATION}/a.pdf", "a.pdf" * 100, age=0)
        self.nightly()
        self.assertEqual(4, sum(file.stat().st_mtime_ns == written for file, written in before.items() if file.exists()))
        self.assertEqual([], self.copied("removed"))

    def test_a_deleted_file_leaves_the_copy_for_removed_and_goes_after_its_days(self):
        self.nightly()
        (self.bucket / ORGANIZATION / "a.pdf").unlink()
        self.assertIn("1 left the bucket", self.nightly())
        self.assertNotIn(f"{ORGANIZATION}/a.pdf", self.copied("files"))
        [kept] = self.copied("removed")
        self.assertRegex(kept, rf"^\d{{8}}-\d{{6}}/{ORGANIZATION}/a\.pdf$")

        def aged(days):
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - days * DAY))
            [run] = self.rclone("lsf", "--dirs-only", "digi-crypt:educa/removed").stdout.split()
            self.rclone("moveto", f"digi-crypt:educa/removed/{run}", f"digi-crypt:educa/removed/{stamp}")
            self.nightly()
            return self.copied("removed")

        self.assertEqual(1, len(aged(191)))
        self.assertEqual([], aged(193))

    def test_an_emptied_bucket_does_not_empty_its_copy_whatever_a_person_says(self):
        self.nightly()
        shutil.rmtree(self.bucket)
        (self.bucket / "documents").mkdir(parents=True)
        for arguments in ([], ["--accept-removals"]):
            output = self.nightly(*arguments, code=1)
            self.assertIn("4 of the copy's 4 file(s) are gone from the bucket, which holds 0", output)
            self.assertNotIn("--accept-removals", output)
            self.assertEqual((4, []), (len(self.copied("files")), self.copied("removed")))

    def test_most_of_the_files_gone_waits_for_a_person_and_still_copies_what_is_new(self):
        for number in range(200):
            self.put(f"documents/o/0192bbbb/{number}.pdf", str(number))
        self.nightly()
        shutil.rmtree(self.bucket / "documents/o/0192bbbb")
        self.put(f"{ORGANIZATION}/new.pdf", "new")
        output = self.nightly(code=1)
        self.assertIn("documents/o/0192bbbb (200)", output)
        self.assertEqual((205, []), (len(self.copied("files")), self.copied("removed")))
        self.assertIn(f"{ORGANIZATION}/new.pdf", self.copied("files"))
        self.assertIn("200 left the bucket", self.nightly("--accept-removals"))
        self.assertEqual((self.private(), 200), (self.copied("files"), len(self.copied("removed"))))

    def test_a_bucket_that_does_not_answer_fails_and_the_copy_is_as_it_was(self):
        self.nightly()
        shutil.move(self.root / "r2", self.root / "away")
        self.assertIn("[FAIL]", self.nightly(code=1))
        self.assertEqual(4, len(self.copied("files")))

    def test_a_digi_that_takes_nothing_fails_both_copies(self):
        self.put("documents/erased-spaces/01.json", "{}")
        shutil.rmtree(self.root / "digi")
        (self.root / "digi").write_text("no directory")
        self.assertIn("[FAIL] educa-files: cannot write", self.nightly(code=1))
        self.assertIn("[FAIL] educa-files: the list of erasures did not reach", self.nightly("--erasures", code=1))

    def test_the_other_node_does_nothing_and_says_so(self):
        self.tool("qm", "echo status: stopped")
        self.assertIn("the node running 1022 copies them", self.nightly())
        self.assertEqual([], list((self.root / "digi").iterdir()))

    def test_no_copy_starts_while_a_restore_holds_the_lock(self):
        holder = subprocess.Popen(["flock", str(self.root / "lock"), "sleep", "30"])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.terminate)
        time.sleep(0.5)
        self.assertIn("another run or a restore holds", self.nightly(code=1))

    # ── the list of erasures ───────────────────────────────────────────────────
    def test_a_line_is_added_and_written_anew_and_never_taken_out_with_the_buckets(self):
        self.put("documents/erased-spaces/01.json", '{"again":false}')
        self.assertEqual("", self.nightly("--erasures"))
        self.assertEqual(["erased-spaces/01.json"], self.copied("erasures"))
        self.put("documents/erased-spaces/01.json", '{"again":true}', age=0)
        self.put("documents/erased-records/02.json", "{}")
        self.put("documents/erased-of-a-new-kind/03.json", "{}")
        self.nightly("--erasures")
        self.assertEqual('{"again":true}', self.rclone("cat", "digi-crypt:educa/erasures/erased-spaces/01.json").stdout)
        shutil.rmtree(self.bucket / "documents/erased-spaces")
        shutil.rmtree(self.bucket / "documents/erased-records")
        self.nightly()
        self.assertEqual(["erased-of-a-new-kind/03.json", "erased-records/02.json", "erased-spaces/01.json"], self.copied("erasures"))
        self.assertFalse([name for name in self.copied("files") if "erased" in name])

        self.assertEqual(0, self.run_script("educa-files-restore", "--erasures").returncode)
        self.assertTrue({"documents/erased-records/02.json", "documents/erased-spaces/01.json"} <= set(self.in_bucket()))

    def test_a_restore_keeps_the_line_that_stands_in_the_bucket(self):
        self.put("documents/erased-spaces/01.json", "older")
        self.nightly("--erasures")
        self.put("documents/erased-spaces/01.json", "newer")
        self.run_script("educa-files-restore", "--erasures")
        self.assertEqual("newer", (self.bucket / "documents/erased-spaces/01.json").read_text())

    def test_a_line_past_every_copy_expires(self):
        self.put("documents/erased-spaces/01.json", "{}", age=287 * DAY)
        self.put("documents/erased-spaces/02.json", "{}", age=289 * DAY)
        self.nightly("--erasures")
        for line in ("01", "02"):
            (self.bucket / f"documents/erased-spaces/{line}.json").unlink()
        self.nightly()
        self.assertEqual(["erased-spaces/01.json"], self.copied("erasures"))

    # ── the restore ────────────────────────────────────────────────────────────
    def test_an_emptied_bucket_gets_back_what_the_database_names_and_nothing_else(self):
        self.nightly()
        named = [f"{ORGANIZATION}/b.pdf", f"{ORGANIZATION}/c.pdf", "prospects/0192/0001/brosura.pdf"]
        wanted = self.listed(*named)
        shutil.rmtree(self.bucket)
        result = self.run_script("educa-files-restore", wanted)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertEqual(named, self.in_bucket())
        self.assertIn("[NOTE] left: 1 file(s)", result.stdout)
        self.assertIn("3 of 3 file(s) have the size and 3 of 3 the SHA-256", result.stdout)
        self.assertEqual("b.pdf" * 100, (self.bucket / named[0]).read_text())

    def test_one_file_is_a_list_of_one_line_and_one_that_was_erased_is_on_none(self):
        self.nightly()
        one = self.listed(f"{ORGANIZATION}/a.pdf", sums=False)
        shutil.rmtree(self.bucket)
        self.assertEqual(0, self.run_script("educa-files-restore", one).returncode)
        self.assertEqual([f"{ORGANIZATION}/a.pdf"], self.in_bucket())
        one.write_text("")
        self.assertEqual(2, self.run_script("educa-files-restore", one).returncode)

    def test_a_file_a_nightly_run_found_deleted_comes_back_only_when_asked(self):
        self.nightly()
        wanted = self.listed(f"{ORGANIZATION}/a.pdf", f"{ORGANIZATION}/b.pdf")
        (self.bucket / ORGANIZATION / "a.pdf").unlink()
        self.nightly()
        result = self.run_script("educa-files-restore", wanted)
        self.assertEqual(1, result.returncode)
        self.assertIn("[FAIL] removed: 1 file(s)", result.stdout)
        self.assertNotIn(f"{ORGANIZATION}/a.pdf", self.in_bucket())
        result = self.run_script("educa-files-restore", wanted, "--removed")
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn(f"{ORGANIZATION}/a.pdf", self.in_bucket())

    def test_a_file_of_the_bucket_without_a_row_is_told(self):
        self.nightly()
        wanted = self.listed(*[name for name in self.private() if not name.startswith("prospects")])
        self.assertIn("[NOTE] unnamed: 1 file(s)", self.run_script("educa-files-restore", wanted).stdout)
        self.assertEqual("prospects/0192/0001/brosura.pdf\n", Path(f"{wanted}.unnamed").read_text())

    def test_a_file_that_is_nowhere_and_one_with_another_content_are_told(self):
        self.nightly()
        wanted = self.listed(f"{ORGANIZATION}/a.pdf")
        wanted.write_text(wanted.read_text() + "educa/documents/u/01/lost.pdf\t5\t-\n")
        result = self.run_script("educa-files-restore", wanted)
        self.assertEqual(1, result.returncode)
        self.assertIn("[FAIL] missing: 1 file(s)", result.stdout)
        self.assertEqual("documents/u/01/lost.pdf\n", Path(f"{wanted}.missing").read_text())
        self.put(f"{ORGANIZATION}/a.pdf", "x" * 500)
        self.assertIn("[FAIL] verify: 1 of 1 file(s) have the size and 0 of 1 the SHA-256", self.run_script("educa-files-restore", wanted).stdout)

    def test_a_drill_goes_to_a_directory_and_leaves_the_bucket_alone(self):
        self.nightly()
        before = self.in_bucket()
        drill = self.root / "drill"
        self.assertEqual(0, self.run_script("educa-files-restore", self.listed(*self.private()), "--to", drill).returncode)
        self.assertEqual((before, 4), (self.in_bucket(), sum(file.is_file() for file in drill.rglob("*"))))

    # ── the morning's verification ─────────────────────────────────────────────
    def test_the_verification_sees_a_copy_that_never_ran_stopped_or_lacks_something(self):
        self.assertIn("[FAIL] educa-files: no copy of Educa's private files was ever completed", self.verified("educa-files"))
        self.nightly()
        self.assertIn("[ OK ]", self.verified("educa-files"))
        self.assertIn("[ OK ]", self.verified("educa-erasures"))

        self.put("documents/erased-spaces/01.json", "{}")
        self.assertIn("[FAIL] educa-erasures: 1 line(s)", self.verified("educa-erasures"))
        self.put(f"{ORGANIZATION}/late.pdf", "in the bucket before the run began", age=3 * HOUR)
        self.assertIn("[FAIL] educa-files: 1 file(s) the bucket held", self.verified("educa-files"))
        self.put(f"{ORGANIZATION}/late.pdf", "written since", age=0)
        self.assertIn("[ OK ]", self.verified("educa-files"))

        self.rclone("deletefile", f"digi-crypt:educa/files/{ORGANIZATION}/a.pdf")
        self.assertIn("[FAIL] educa-files: 1 file(s) the bucket held", self.verified("educa-files"))
        self.nightly()
        self.rclone("rcat", "digi-crypt:educa/files/documents/u/01/half-a-run.pdf", content="x")
        self.assertIn("[FAIL] educa-files: the run of", self.verified("educa-files"))
        self.assertIn("1 left the bucket", self.nightly())
        stamp, count, size = self.rclone("cat", "digi-crypt:educa/last-complete-run").stdout.split()
        old = time.strftime("%Y%m%d-%H%M%S", time.localtime(time.time() - 26.5 * HOUR))
        self.rclone("rcat", "digi-crypt:educa/last-complete-run", content=f"{old} {count} {size}\n")
        self.assertIn("[FAIL] educa-files: the copy was last completed 26h ago", self.verified("educa-files"))

    def test_the_verification_tells_the_oldest_copy_before_it_passes_its_term(self):
        self.nightly()
        (self.bucket / "prospects/0192/0001/brosura.pdf").unlink()
        self.nightly()
        line = next(line for line in self.run_script("backup-verify").stdout.splitlines() if "copy-age: " in line and "on Digi" in line)
        self.assertRegex(line, r"^\[ OK \] copy-age: the oldest copy on Digi is educa/removed/\d{8}-\d{6}, 0 day")
        for days, verdict in ((184, "[ OK ]"), (225, "[WARN]"), (257, "[FAIL]")):
            image = f"vzdump-qemu-1022-{time.strftime('%Y_%m_%d-%H_%M_%S', time.localtime(time.time() - days * DAY - HOUR))}.vma.zst"
            self.rclone("rcat", f"digi-crypt:vzdump/{image}", content="image")
            line = next(line for line in self.run_script("backup-verify").stdout.splitlines() if "copy-age: " in line and "on Digi" in line)
            self.assertTrue(line.startswith(verdict) and image in line and f"{days} day" in line, line)


if __name__ == "__main__":
    unittest.main()
