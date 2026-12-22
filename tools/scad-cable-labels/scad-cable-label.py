import argparse
import concurrent.futures
import csv
import datetime as dt
import json
import logging
import math
import os
import subprocess
import sys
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
    enable_textmetrics = True  # needs to be True for the label generator

    def __post_init__(self):
        if not self.text.strip():
            raise ValueError("label text is empty")
        diameter = float(self.diameter_mm)
        if not (math.isfinite(diameter) and diameter > 0):
            raise ValueError(f"diameter must be greater than 0: {self.diameter_mm}")

    def _get_output_path(self, out_dir):
        """Generate output path based on text and diameter value."""
        filename = f"{self.text.strip().replace(' ', '_')}-{self.diameter_mm}.stl"
        return Path(out_dir) / filename

    @staticmethod
    def _get_flattened_cmd(cmd_raw):
        """Transform nested list of parameters into a flat list for subprocess.run."""
        cmd_flattened = []
        for item in cmd_raw:
            if not item:  # drop None elements from input
                continue
            if isinstance(item, (list, tuple)):
                cmd_flattened.extend(item)
            else:
                cmd_flattened.append(item)
        return cmd_flattened

    @staticmethod
    def _scad_param(key: str, value: str | float | int) -> tuple[str, str]:
        """Get properly formatted -D value to set variables in script"""
        if isinstance(value, str):
            param = f'{key}="{value}"'
        else:
            param = f"{key}={value}"
        return "-D", param

    def generate_stl(self, output_dir):
        """Generate the STL file, raise RuntimeError if OpenSCAD fails."""
        output_path = self._get_output_path(output_dir)
        # fmt: off
        cmd_raw = [
            "openscad",
            self._scad_param("text", self.text),
            self._scad_param("cable_dia", float(self.diameter_mm)),
            self._scad_param("font", self.font_name),
            "--enable=textmetrics" if self.enable_textmetrics else None,
            "-o", output_path,
            self.scad_file,
        ]
        # fmt: on
        logger.info(f"generating {output_path}")
        ret = subprocess.run(self._get_flattened_cmd(cmd_raw), capture_output=True)
        if ret.returncode != 0:
            error = ret.stderr.decode(errors="replace").strip()
            raise RuntimeError(f"openscad failed ({ret.returncode}): {error}")


def handle_csv_input(
    csv_path: str | Path,
    font: str,
    output_dir: str,
    threads: int = min(os.cpu_count() or 1, 32),
) -> int:
    with open(csv_path) as fp:
        logger.info(f"processing file {csv_path}")
        sniffed_dialect = csv.Sniffer().sniff(fp.read(1024))
        fp.seek(0)
        reader = csv.DictReader(
            fp, fieldnames=("text", "diameter"), dialect=sniffed_dialect
        )
        label_instances, failed = [], []
        for c_line in reader:
            try:
                label_instances.append(
                    ScadLabel(
                        text=c_line["text"] or "",
                        diameter_mm=c_line["diameter"],
                        font_name=font,
                    )
                )
            except (TypeError, ValueError) as error:
                logger.error(f"line {reader.line_num}: {error}")
                failed.append(f"line {reader.line_num}")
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
        except RuntimeError as error:
            logger.error(f"label {text!r} failed: {error}")
            return _report(1, [text])
        return _report(1, [])


if __name__ == "__main__":
    logger.setLevel(logging.DEBUG)
    sys.exit(run_main())
