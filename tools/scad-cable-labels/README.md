# SCAD cable labels

Idea: call a command line tool with a few parameters, get STL files that are
ready to slice. If more than 1 label is needed, read a simple list and generate
all labels on that list.

## Requirements

OpenSCAD must be on the `PATH` and support `textmetrics`, which currently means
a development snapshot.

## Usage

Run the script with the parameter `--help` to get usage information:

```bash
python scad-cable-label.py --help
```

This will get you this info:

```text
usage: scad-cable-label.py [-h] [--diameter DIAMETER] [--font FONT] [--csv CSV]
                           [--output-dir OUTPUT_DIR]
                           [text ...]

positional arguments:
  text                  Text of the label

options:
  -h, --help            show this help message and exit
  --diameter DIAMETER, -d DIAMETER
                        cable diameter in mm
  --font FONT, -f FONT  Name of font to be used
  --csv CSV             Path to a CSV file containing several labels at once.
                        Format: label text, diameter
  --output-dir OUTPUT_DIR, -o OUTPUT_DIR
                        path to the output directory
```

### CSV mode

In order to create a lot of labels at once, create a CSV file that looks like this:

```csv
SCREEN,6.5
DOCK,6.5
LAPTOP,6.4
DESKTOP,6.5
27W PD,4.0
UPS 1,7.0
```

Note that the file does not contain a header. Fields are separated by commas,
tabs, or semicolons as written by a German MS Excel (`SCREEN;6,5`). The first
valid line decides which one is used. The file should be UTF-8 (or UTF-16 with a
byte order mark), otherwise it is read as cp1252. In CSV mode, the script will use the same font for all labels
produced. See [`labels-to-generate.csv`](labels-to-generate.csv) for an example.

The script exits with code 1 if any label could not be generated.

Note that OpenSCAD silently replaces a font it does not know. Characters missing
in the font, like emojis, are not reported either.

## References / License

SCAD script is based on (CC-BY-SA): 
https://www.printables.com/model/606809-configurable-cable-label
