"""
Archive and delete "input*" folders and gcode files of projects in old month folders.

Expected layout: <basedir>/<year>/<YYYY-MM...>/<project>
Projects may be grouped one level deeper in a folder starting with "_":
<basedir>/<year>/<YYYY-MM...>/_<group>/<project>

    python compress_old_files.py --basedir <folder> --dry-run
"""

import argparse
import datetime
import logging
import os
import pathlib
import re
import shutil
import stat
import sys
import zipfile
import zlib
from collections import namedtuple
from dataclasses import dataclass
from typing import Iterator

_log = logging.getLogger(__name__)

FolderDate = namedtuple("FolderDate", ["year", "month"])
GCODE_SUFFIXES = {".gcode", ".bgcode"}
DEFAULT_MIN_AGE_MONTHS = 2


@dataclass
class CompressionStats:
    uncompressed: float = 0.0
    compressed: float = 0.0
    count: int = 0
    failed: int = 0

    @property
    def ratio(self):
        return self.compressed / self.uncompressed if self.uncompressed else None

    @property
    def saved(self):
        return self.uncompressed - self.compressed

    def __add__(self, other: "CompressionStats") -> "CompressionStats":
        return CompressionStats(
            uncompressed=self.uncompressed + other.uncompressed,
            compressed=self.compressed + other.compressed,
            count=self.count + other.count,
            failed=self.failed + other.failed,
        )


def remove_readonly(func, path, excinfo_ignored):
    # Using os.chmod with stat.S_IWRITE to allow write permissions
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _remove_tree(folder: pathlib.Path):
    # "onerror" is deprecated since python 3.12
    handler = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(folder, **{handler: remove_readonly})


def sizeof_fmt(num: int | float, suffix="B") -> str:
    for unit in ["", "Ki", "Mi", "Gi", "Ti", "Pi", "Ei", "Zi"]:
        if abs(num) < 1024.0:
            return f"{num:3.1f}{unit}{suffix}"
        num /= 1024.0
    return f"{num:.1f}Yi{suffix}"


def _non_negative_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return number


def get_parsed_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--basedir",
        help="folder to search, layout: <basedir>/<year>/<YYYY-MM...>/<project>",
        required=True,
    )
    parser.add_argument(
        "--min-age",
        help="compress from month folders that are this many months old. "
        "(default: %(default)s)",
        type=_non_negative_int,
        default=DEFAULT_MIN_AGE_MONTHS,
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="only show what would be archived and deleted",
    )
    return parser.parse_args()


def month_difference(year_a: int, month_a: int, year_b: int, month_b: int) -> int:
    """

    >>> month_difference(2023, 4, 2023, 4)
    0
    >>> month_difference(2023, 4, 2023, 3)
    1
    >>> month_difference(2023, 4, 2022, 4)
    12
    """
    diff = 12 * (year_a - year_b) + (month_a - month_b)
    return diff


def _get_date_from_path(path: pathlib.Path) -> FolderDate | None:
    folder_pattern = r"(?P<year>[0-9]{4})-(?P<month>1[0-2]|0?[1-9])(?![0-9])"
    match = re.match(folder_pattern, path.name)
    if not match:
        return None
    return FolderDate(year=int(match["year"]), month=int(match["month"]))


def _subfolders(folder: pathlib.Path) -> Iterator[pathlib.Path]:
    return (x for x in folder.iterdir() if x.is_dir())


def _iter_month_folders(
    basedir: pathlib.Path,
) -> Iterator[tuple[pathlib.Path, FolderDate]]:
    for year_folder in _subfolders(basedir):
        for folder in _subfolders(year_folder):
            date = _get_date_from_path(folder)
            if date:
                yield folder, date


def iter_old_projects(
    basedir: pathlib.Path, min_age_months=DEFAULT_MIN_AGE_MONTHS
) -> Iterator[pathlib.Path]:
    today = datetime.date.today()
    for month_folder, date in _iter_month_folders(basedir):
        age = month_difference(today.year, today.month, date.year, date.month)
        if age < min_age_months:
            _log.debug(f"folder too young: {month_folder}")
            continue
        _log.info(f"found candidate: {month_folder}")
        for folder in _subfolders(month_folder):
            yield folder
            if folder.name.startswith("_"):  # group of projects
                yield from _subfolders(folder)


def discover_old_input_directories(
    basedir: pathlib.Path, min_age_months=DEFAULT_MIN_AGE_MONTHS
) -> list[pathlib.Path]:
    return [
        folder
        for project in iter_old_projects(basedir, min_age_months)
        for folder in _subfolders(project)
        if folder.name.startswith("input")
    ]


def get_folder_size(folder: pathlib.Path) -> int:
    size = sum(f.stat().st_size for f in folder.glob("**/*") if f.is_file())
    return size


def _check_archive_for_errors(a: pathlib.Path):
    with zipfile.ZipFile(a) as arch:
        archive_check_has_error = arch.testzip()
        if archive_check_has_error:
            raise RuntimeError(f"bad zipfile {a}")
        else:
            _log.debug(f"success: {str(a)}")


def _write_folder_archive(folder: pathlib.Path, archive_path: pathlib.Path):
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as arch:
        for root, dirs, files in os.walk(folder):
            for name in sorted(dirs) + sorted(files):
                path = pathlib.Path(root, name)
                arch.write(path, arcname=path.relative_to(folder).as_posix())


def _check_archive_is_complete(folder: pathlib.Path, archive_path: pathlib.Path):
    """every file of the folder must be in the archive with the same size."""
    with zipfile.ZipFile(archive_path) as arch:
        archived = {x.filename: x.file_size for x in arch.infolist()}
    for f in folder.rglob("*"):
        name = f.relative_to(folder).as_posix()
        if f.is_file() and archived.get(name) != f.stat().st_size:
            raise RuntimeError(f"{name} is missing or incomplete in {archive_path}")


def _create_verified_archive(folder: pathlib.Path, target: pathlib.Path):
    """build the archive under a temporary name, so that a failed run never
    leaves a partial file under the final name."""
    temporary = target.with_name(target.name + ".tmp")
    try:
        _write_folder_archive(folder, temporary)
        _check_archive_for_errors(temporary)
        _check_archive_is_complete(folder, temporary)
        temporary.rename(target)
    finally:
        temporary.unlink(missing_ok=True)


def _compress_and_delete_one_folder(
    item: pathlib.Path, dry_run: bool
) -> CompressionStats:
    archive_path = item.with_name(item.name + ".zip")
    if archive_path.exists():
        _log.warning(f"skipping {item}: {archive_path.name} already exists")
        return CompressionStats()
    item_uncompressed = get_folder_size(item)
    if dry_run:
        _log.info(f"would archive and delete folder: {item}")
        return CompressionStats(uncompressed=item_uncompressed, count=1)

    _create_verified_archive(item, archive_path)
    item_compressed = archive_path.stat().st_size
    _log.debug(
        f"uncompressed: {sizeof_fmt(item_uncompressed)}, compressed: {sizeof_fmt(item_compressed)}"
    )
    _remove_tree(item)
    return CompressionStats(
        uncompressed=item_uncompressed, compressed=item_compressed, count=1
    )


def compress_and_delete_folder(
    input_list: list[pathlib.Path], dry_run=False
) -> CompressionStats:
    stats = CompressionStats()
    for item in input_list:
        try:
            stats += _compress_and_delete_one_folder(item, dry_run)
        except Exception:
            _log.exception(f"failed to compress folder: {item}")
            stats.failed += 1
    return stats


def compress_input_folders(
    basedir: pathlib.Path, min_age_months=DEFAULT_MIN_AGE_MONTHS, dry_run=False
) -> CompressionStats:
    input_dirs_to_compress = discover_old_input_directories(
        basedir, min_age_months=min_age_months
    )
    return compress_and_delete_folder(input_dirs_to_compress, dry_run=dry_run)


def _file_fingerprint(path: pathlib.Path) -> tuple[int, int]:
    size, crc = 0, 0
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            size += len(chunk)
            crc = zlib.crc32(chunk, crc)
    return size, crc


def _plan_archive_names(
    gcode_files: list[pathlib.Path], archive_name: pathlib.Path
) -> dict[pathlib.Path, tuple[str, bool]]:
    """
    map each file to its name in the archive and whether it needs to be added.
    A file with the same name but other content gets a numbered name.
    """
    archived = {}
    if archive_name.exists():
        with zipfile.ZipFile(archive_name) as arch:
            archived = {x.filename: (x.file_size, x.CRC) for x in arch.infolist()}

    plan = {}
    for g_file in gcode_files:
        fingerprint = _file_fingerprint(g_file)
        name, number = g_file.name, 1
        while name in archived and archived[name] != fingerprint:
            number += 1
            name = f"{g_file.stem}_{number}{g_file.suffix}"
        plan[g_file] = (name, name not in archived)
        archived[name] = fingerprint
    return plan


def _add_to_archive(
    archive_name: pathlib.Path, new_files: dict[pathlib.Path, str]
) -> None:
    """append to a copy, so that a failed run cannot damage the existing archive."""
    temporary = archive_name.with_name(archive_name.name + ".tmp")
    try:
        if archive_name.exists():
            shutil.copyfile(archive_name, temporary)
        # deflate, because Windows Explorer cannot extract LZMA
        with zipfile.ZipFile(temporary, "a", compression=zipfile.ZIP_DEFLATED) as arch:
            for g_file, name in new_files.items():
                arch.write(g_file, arcname=name)
        _check_archive_for_errors(temporary)
        temporary.replace(archive_name)
    finally:
        temporary.unlink(missing_ok=True)


def _remove_file(path: pathlib.Path):
    try:
        path.unlink()
    except PermissionError:  # read-only files on windows
        remove_readonly(os.unlink, path, None)


def _archive_and_delete_gcode_in_dir(
    input_folder: pathlib.Path, archive_name: pathlib.Path, dry_run=False
) -> CompressionStats:
    all_gcode_files = sorted(
        f
        for f in input_folder.iterdir()
        if f.is_file() and f.suffix.lower() in GCODE_SUFFIXES
    )
    if not all_gcode_files:
        return CompressionStats()

    if dry_run:
        for g_file in all_gcode_files:
            _log.info(f"would archive and delete file: {g_file}")
        return CompressionStats(
            uncompressed=sum(f.stat().st_size for f in all_gcode_files),
            count=len(all_gcode_files),
        )

    plan = _plan_archive_names(all_gcode_files, archive_name)
    new_files = {f: name for f, (name, is_new) in plan.items() if is_new}
    if new_files:
        _add_to_archive(archive_name, new_files)

    # only delete what is verifiably in the archive
    with zipfile.ZipFile(archive_name) as arch:
        entries = {x.filename: x for x in arch.infolist()}
    for g_file, (name, _) in plan.items():
        entry = entries.get(name)
        if not entry or (entry.file_size, entry.CRC) != _file_fingerprint(g_file):
            raise RuntimeError(f"{g_file} is not correctly stored in {archive_name}")

    s = CompressionStats(
        uncompressed=sum(entries[name].file_size for name, _ in plan.values()),
        compressed=sum(entries[name].compress_size for name, _ in plan.values()),
        count=len(all_gcode_files),
    )
    for g_file in all_gcode_files:
        _remove_file(g_file)
    return s


def compress_and_delete_gcode_files(
    basedir: pathlib.Path, min_age_months=DEFAULT_MIN_AGE_MONTHS, dry_run=False
) -> CompressionStats:
    stats = CompressionStats()
    for project in iter_old_projects(basedir, min_age_months):
        archive_name = project / f"{project.name}-gcodearchive.zip"
        try:
            stats += _archive_and_delete_gcode_in_dir(
                project, archive_name, dry_run=dry_run
            )
        except Exception:
            _log.exception(f"failed to compress gcode in: {project}")
            stats.failed += 1
    return stats


def _summary(label: str, stats: CompressionStats, dry_run: bool) -> str:
    if dry_run:
        return f"{label}: would archive {stats.count} ({sizeof_fmt(stats.uncompressed)})"
    return (
        f"{label}: {stats.count} archived, {stats.failed} failed, "
        f"compressed to {sizeof_fmt(stats.compressed)}, "
        f"ratio: {100 * (stats.ratio or 0.0):.1f}% ({sizeof_fmt(stats.saved)} saved)"
    )


def run_main(args: argparse.Namespace) -> int:
    basedir = pathlib.Path(args.basedir)
    if not any(_iter_month_folders(basedir)):
        _log.warning(f"no <year>/<YYYY-MM> folders found in {basedir}")

    stats_input_dirs = compress_input_folders(
        basedir, min_age_months=args.min_age, dry_run=args.dry_run
    )
    stats_gcode_files = compress_and_delete_gcode_files(
        basedir, min_age_months=args.min_age, dry_run=args.dry_run
    )

    _log.info(_summary("input folders", stats_input_dirs, args.dry_run))
    _log.info(_summary("gcode files", stats_gcode_files, args.dry_run))

    return 1 if (stats_input_dirs + stats_gcode_files).failed else 0


if __name__ == "__main__":
    logging.basicConfig(format="%(message)s")
    _log.setLevel(logging.DEBUG)
    args = get_parsed_args()
    sys.exit(run_main(args))
