"""
run with: python -m unittest discover -s tools
"""

import pathlib
import stat
import tempfile
import unittest
import zipfile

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


if __name__ == "__main__":
    unittest.main()
