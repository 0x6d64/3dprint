import argparse
import codecs
import concurrent.futures
import csv
import datetime as dt
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@dataclass
class ScadLabel:
    """Class to generate a single cable label."""

    text: str
    diameter_mm: float
    font_name: str
    scad_file = Path(__file__).resolve().parent / "cable-label.scad"

    def __post_init__(self):
        if not self.text.strip():
            raise ValueError("label text is empty")
        diameter = float(self.diameter_mm)
        if not (math.isfinite(diameter) and diameter > 0):
            raise ValueError(f"diameter must be greater than 0: {self.diameter_mm}")

    def _get_output_path(self, out_dir):
        """Generate output path based on text and diameter value."""
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f\s]+', "_", self.text.strip())
        return Path(out_dir) / f"{name}-{float(self.diameter_mm)}.stl"

    def _write_parameter_file(self, path: Path):
        """
        Write the values as OpenSCAD parameter set. Unlike "-D" this needs no
        escaping and keeps non-ASCII characters intact.
        """
        parameters = {
            "text": self.text.strip(),
            "cable_dia": str(float(self.diameter_mm)),
            "font": self.font_name,
        }
        content = {"fileFormatVersion": "1", "parameterSets": {"label": parameters}}
        path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")

    def generate_stl(self, output_dir):
        """Generate the STL file, raise RuntimeError if OpenSCAD fails."""
        output_path = self._get_output_path(output_dir)
        logger.info(f"generating {output_path}")
        # OpenSCAD cannot write to non-ASCII paths, so render to a temporary file
        with tempfile.TemporaryDirectory() as temp_dir:
            parameter_file = Path(temp_dir) / "label.json"
            temp_stl = Path(temp_dir) / "label.stl"
            self._write_parameter_file(parameter_file)
            # fmt: off
            cmd = [
                "openscad",
                "-p", parameter_file,
                "-P", "label",
                "--enable=textmetrics",  # needed by the label generator
                "-o", temp_stl,
                self.scad_file,
            ]
            # fmt: on
            ret = subprocess.run(cmd, capture_output=True)
            if ret.returncode != 0:
                error = ret.stderr.decode(errors="replace").strip()
                raise RuntimeError(f"openscad failed ({ret.returncode}): {error}")
            if b"font size too big" in ret.stderr:
                logger.warning(
                    f"label {self.text!r}: font size too big for the cable, "
                    "the label was widened"
                )
            shutil.move(temp_stl, output_path)


def parse_diameter(value: str) -> float:
    """
    Accept a decimal point or a decimal comma.

    >>> parse_diameter(" 6,5 ")
    6.5
    """
    return float(value.strip().replace(",", "."))


def _read_text(csv_path: str | Path) -> str:
    data = Path(csv_path).read_bytes()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")  # Excel "Unicode text"
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        logger.warning(f"{csv_path} is not UTF-8, reading it as cp1252")
        return data.decode("cp1252")


def _detect_delimiter(content: str) -> str:
    """
    Use the delimiter that splits a line into a text and a valid diameter.

    >>> _detect_delimiter("SCREEN;6,5")
    ';'
    >>> _detect_delimiter('"A;B",6.5')
    ','
    """
    for line in content.splitlines():
        for delimiter in (";", ",", "\t"):
            fields = next(csv.reader([line], delimiter=delimiter), [])
            while fields and not fields[-1].strip():
                fields.pop()
            if len(fields) == 2:
                try:
                    parse_diameter(fields[1])
                except ValueError:
                    continue
                return delimiter
    return ","


def read_csv_rows(csv_path: str | Path) -> list[tuple[int, list[str]]]:
    """
    Return (line number, fields) of all rows that are not blank.

    Fields may be separated by comma, semicolon (German Excel) or tab.
    """
    content = _read_text(csv_path)
    reader = csv.reader(
        io.StringIO(content, newline=""), delimiter=_detect_delimiter(content)
    )
    rows = []
    for fields in reader:
        while fields and not fields[-1].strip():  # trailing empty cells
            fields.pop()
        if fields:
            rows.append((reader.line_num, fields))
    return rows


def handle_csv_input(
    csv_path: str | Path,
    font: str,
    output_dir: str,
    threads: int = min(os.cpu_count() or 1, 32),
) -> int:
    logger.info(f"processing file {csv_path}")
    label_instances, failed = [], []
    outputs = {}  # file name -> label, Windows file names ignore the case
    for line_number, fields in read_csv_rows(csv_path):
        try:
            if len(fields) != 2:
                raise ValueError(f"expected text and diameter, got {fields}")
            text, diameter = fields
            label = ScadLabel(
                text=text.strip(),
                diameter_mm=parse_diameter(diameter),
                font_name=font,
            )
            file_name = label._get_output_path(output_dir).name
            other = outputs.setdefault(file_name.casefold(), label)
            if other is label:
                label_instances.append(label)
            elif other == label:
                logger.warning(f"line {line_number}: duplicate entry skipped")
            else:
                raise ValueError(f"{file_name} is already used by {other.text!r}")
        except ValueError as error:
            logger.error(f"line {line_number}: {error}")
            failed.append(f"line {line_number}")
    total = len(label_instances) + len(failed)
    logger.info(f"found {total} entries")

    time_start = dt.datetime.now()
    logger.info(f"generating using (up to) {threads} threads...")
    with concurrent.futures.ThreadPoolExecutor(
        thread_name_prefix="LabelCreateExecutor", max_workers=threads
    ) as executor:
        futures = {
            executor.submit(label.generate_stl, output_dir): label
            for label in label_instances
        }
        for future in concurrent.futures.as_completed(futures):
            label = futures[future]
            try:
                future.result()
            except Exception as error:
                logger.error(f"label {label.text!r} failed: {error}")
                failed.append(label.text)
    duration = dt.datetime.now() - time_start
    logger.info(f"generation took {duration.total_seconds():.1f}s")
    return _report(total, failed)


def _report(total: int, failed: list[str]) -> int:
    """Log the result and return the exit code."""
    if not total:
        logger.error("no labels to generate")
        return 1
    if failed:
        logger.error(
            f"{total - len(failed)} of {total} generated, failed: {', '.join(failed)}"
        )
        return 1
    logger.info(f"done! {total} of {total} generated")
    return 0


def openscad_binary_found() -> bool:
    """Return True if the binary was found."""
    try:
        ret = subprocess.run(["openscad", "--version"], capture_output=True)
    except FileNotFoundError:
        return False
    binary_found = "OpenSCAD" in str(ret.stderr) and ret.returncode == 0
    if binary_found:
        logger.info(f"found this SCAD: {ret.stderr.decode().strip()}")
    return binary_found


def get_parsed_args():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--diameter", "-d", type=float, default=6.0, help="cable diameter in mm"
    )
    parser.add_argument(
        "--font", "-f", default="Bahnschrift", help="Name of font to be used"
    )
    parser.add_argument(
        "--csv",
        required=False,
        help="Path to a CSV file containing several labels at once. Format: label text, diameter",
    )
    parser.add_argument(
        "--output-dir",
        "-o",
        required=False,
        default=".",
        help="path to the output directory",
    )
    parser.add_argument("text", nargs="*", help="Text of the label")
    args = parser.parse_args()
    if args.csv and args.text:
        parser.error("give either a label text or --csv, not both")
    if not args.csv:
        if not " ".join(args.text).strip():
            parser.error("give a label text or --csv")
        if not (math.isfinite(args.diameter) and args.diameter > 0):
            parser.error("diameter must be greater than 0")
    return args


def run_main() -> int:
    parsed_args = get_parsed_args()

    if not openscad_binary_found():
        raise EnvironmentError("unable to find openscad binary, please add to PATH")
    output_dir = parsed_args.output_dir
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    if parsed_args.csv:
        return handle_csv_input(parsed_args.csv, parsed_args.font, output_dir)
    else:  # single label mode
        # text from arguments may be a list if separated by spaces
        text = " ".join(parsed_args.text)
        label = ScadLabel(
            text=text, font_name=parsed_args.font, diameter_mm=parsed_args.diameter
        )
        try:
            label.generate_stl(output_dir)
        except (OSError, RuntimeError) as error:
            logger.error(f"label {text!r} failed: {error}")
            return _report(1, [text])
        return _report(1, [])


if __name__ == "__main__":
    logger.setLevel(logging.DEBUG)
    try:
        sys.exit(run_main())
    except (OSError, UnicodeDecodeError) as error:  # e.g. missing CSV file
        logger.error(error)
        sys.exit(1)
