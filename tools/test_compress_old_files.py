"""
run with: python -m unittest discover -s tools
"""

import pathlib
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


if __name__ == "__main__":
    unittest.main()
