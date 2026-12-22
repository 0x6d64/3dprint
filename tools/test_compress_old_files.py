"""
run with: python -m unittest discover -s tools
"""

import datetime
import pathlib
import stat
import tempfile
import unittest
import zipfile
from unittest import mock

import compress_old_files as cof


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.basedir = pathlib.Path(tmp.name)
        self.project = self.basedir / "2020" / "2020-01" / "box v1.2"
        self.project.mkdir(parents=True)

    def write(self, relative: str, content: str) -> pathlib.Path:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def read_zip(self, name: str) -> dict:
        with zipfile.ZipFile(self.project / name) as arch:
            return {
                x.filename: arch.read(x).decode()
                for x in arch.infolist()
                if not x.is_dir()
            }


class InputFolderTest(TempDirTestCase):
    def test_folder_is_archived_and_removed(self):
        self.write("input/a.stl", "a")
        self.write("input/sub/b.stl", "b")

        stats = cof.compress_input_folders(self.basedir)

        self.assertEqual(1, stats.count)
        self.assertFalse((self.project / "input").exists())
        self.assertEqual({"a.stl": "a", "sub/b.stl": "b"}, self.read_zip("input.zip"))

    def test_second_run_does_not_overwrite_archive(self):
        self.write("input/a.stl", "old")
        cof.compress_input_folders(self.basedir)
        new_file = self.write("input/b.stl", "new")

        stats = cof.compress_input_folders(self.basedir)

        self.assertEqual(0, stats.count)
        self.assertTrue(new_file.exists())
        self.assertEqual({"a.stl": "old"}, self.read_zip("input.zip"))


class GroupedProjectTest(TempDirTestCase):
    def test_projects_in_group_folders_are_covered(self):
        month = self.project.parent
        for group in ("_stuff", "not-a-group"):
            project = month / group / "part"
            (project / "input").mkdir(parents=True)
            (project / "input" / "a.stl").write_text("a")
            (project / "a.gcode").write_text("a")

        inputs = cof.compress_input_folders(self.basedir)
        gcode = cof.compress_and_delete_gcode_files(self.basedir)

        self.assertEqual((1, 1), (inputs.count, gcode.count))
        self.assertTrue((month / "_stuff" / "part" / "input.zip").exists())
        self.assertTrue((month / "not-a-group" / "part" / "input").exists())


class GcodeTest(TempDirTestCase):
    archive = "box v1.2-gcodearchive.zip"

    def run_compression(self):
        return cof.compress_and_delete_gcode_files(self.basedir)

    def test_gcode_and_bgcode_are_archived_and_removed(self):
        files = [self.write("a.gcode", "a"), self.write("b.BGCODE", "b")]
        other = self.write("model.stl", "s")

        stats = self.run_compression()

        self.assertEqual(2, stats.count)
        self.assertEqual([False, False], [f.exists() for f in files])
        self.assertTrue(other.exists())
        self.assertEqual({"a.gcode": "a", "b.BGCODE": "b"}, self.read_zip(self.archive))

    def test_archive_can_be_opened_by_windows(self):
        self.write("a.gcode", "a")

        self.run_compression()

        with zipfile.ZipFile(self.project / self.archive) as arch:
            self.assertEqual(zipfile.ZIP_DEFLATED, arch.infolist()[0].compress_type)

    def test_changed_file_with_same_name_is_kept_as_well(self):
        for content in ("v1", "v2", "v2"):
            self.write("a.gcode", content)
            self.run_compression()

        self.assertFalse((self.project / "a.gcode").exists())
        self.assertEqual(
            {"a.gcode": "v1", "a_2.gcode": "v2"}, self.read_zip(self.archive)
        )

    def test_read_only_file_is_removed(self):
        g_file = self.write("a.gcode", "a")
        g_file.chmod(stat.S_IREAD)

        self.run_compression()

        self.assertFalse(g_file.exists())


class RunTest(TempDirTestCase):
    def run_main(self, *extra: str) -> int:
        argv = ["x", "--basedir", str(self.basedir), *extra]
        with mock.patch("sys.argv", argv):
            return cof.run_main(cof.get_parsed_args())

    def snapshot(self):
        return sorted(p.relative_to(self.basedir) for p in self.basedir.rglob("*"))

    def test_dry_run_changes_nothing(self):
        self.write("input/a.stl", "a")
        self.write("a.gcode", "a")
        before = self.snapshot()

        self.assertEqual(0, self.run_main("--dry-run"))

        self.assertEqual(before, self.snapshot())

    def test_failure_keeps_source_and_continues(self):
        source = self.write("input/a.stl", "a")
        g_file = self.write("a.gcode", "a")

        with mock.patch.object(
            cof, "_write_folder_archive", side_effect=OSError("boom")
        ):
            self.assertEqual(1, self.run_main())

        self.assertTrue(source.exists())
        self.assertFalse((self.project / "input.zip").exists())
        self.assertFalse(g_file.exists())

    def test_min_age_zero_includes_current_month(self):
        today = datetime.date.today()
        current = self.basedir / str(today.year) / f"{today:%Y-%m}" / "p"
        current.mkdir(parents=True)
        g_file = current / "a.gcode"
        g_file.write_text("a")

        self.run_main()
        self.assertTrue(g_file.exists())
        self.run_main("--min-age", "0")
        self.assertFalse(g_file.exists())

    def test_negative_min_age_is_rejected(self):
        with self.assertRaises(SystemExit):
            self.run_main("--min-age", "-1")

    def test_month_folder_names(self):
        for name in ("2023-1", "2023-01", "2023-12 xmas"):
            self.assertIsNotNone(cof._get_date_from_path(pathlib.Path(name)), name)
        for name in ("2023-0", "2023-13", "2023-045", "misc"):
            self.assertIsNone(cof._get_date_from_path(pathlib.Path(name)), name)


if __name__ == "__main__":
    unittest.main()
