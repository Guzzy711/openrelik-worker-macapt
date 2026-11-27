# Copyright 2026 Guzzy
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
import plistlib
import struct
import sys
import textwrap

import pytest

from src import macapt
from tests.sample_data import MAIN_TABLES, make_db  # noqa: F401


def make_dmg(path, compressed=True):
    """A UDIF image: data, an XML plist, and the 512-byte koly trailer."""
    data = b"\x78\x01" + b"\0" * 100 if compressed else b"\0" * 1024
    plist = plistlib.dumps({"resource-fork": {"blkx": []}})
    trailer = bytearray(512)
    trailer[:4] = b"koly"
    trailer[0xD8:0xE8] = struct.pack(">QQ", len(data), len(plist))
    path.write_bytes(data + plist + bytes(trailer))
    return str(path)


FAKE_MACAPT = textwrap.dedent(
    """
    import json, os, sqlite3, sys
    sys.path.insert(0, os.environ["FAKE_TESTS_DIR"])
    from sample_data import make_db, MAIN_TABLES
    args = sys.argv[1:]
    record = {"argv": args}
    if "-pf" in args:
        record["password"] = open(args[args.index("-pf") + 1]).read()
    i = 0
    while args[i] in ("-o", "-pf", "-c", "-x"):
        i += 2 if args[i] in ("-o", "-pf") else 1
    record["type"], record["input"], record["plugins"] = args[i], args[i + 1], args[i + 2:]
    record["input_real"] = os.path.realpath(args[i + 1])
    record["staged"] = sorted(os.listdir(os.path.dirname(args[i + 1])))
    out = args[args.index("-o") + 1]
    os.makedirs(os.path.join(out, "Export", "SAFARI"))
    os.makedirs(os.path.join(out, "Export", "Extraction"))
    with open(os.environ["FAKE_MACAPT_ARGS"], "w") as fh:
        json.dump(record, fh)
    if "-pf" in args:
        print("MAIN-INFO-Trying with password " + record["password"])
    mode = os.environ.get("FAKE_MACAPT_MODE", "")
    if mode == "fail":
        print("Traceback: boom")
        sys.exit(1)
    if mode == "no_macos":
        print("MAIN-WARNING-:( Could not find a partition having a macOS installation on it")
        sys.exit(0)
    if mode == "needs_password":
        print("MAIN.HELPERS.MACINFO-ERROR-Skipping vol Data. The vol is ENCRYPTED and user did not specify a password to decrypt it!")
        print("MAIN-WARNING-:( Could not find a partition having a macOS installation on it")
        sys.exit(0)
    if mode == "wrong_password":
        print("MAIN.HELPERS.MACINFO-ERROR-No decryption key found. Did you enter the right password? Volume 'Data' cannot be decrypted!")
        print("MAIN-WARNING-:( Could not find a partition having a macOS installation on it")
        sys.exit(0)
    if mode == "load_failed":
        print("MAIN-ERROR-Failed to load image.")
        sys.exit(0)
    make_db(os.path.join(out, "mac_apt.db"), MAIN_TABLES)
    make_db(os.path.join(out, "ASL.db"), {"ASL": (["Time", "Message"], [("2024-08-03 09:00:00", "login")])})
    open(os.path.join(out, "Empty.db"), "w").close()
    make_db(os.path.join(out, "APFS_Volumes_ABC.db"), {
        "Vol_1_Data_Inodes": ([("CNID", "INTEGER"), ("Created", "INTEGER"), ("Modified", "INTEGER"),
                               ("Changed", "INTEGER"), ("Accessed", "INTEGER"), ("Mode", "INTEGER"),
                               ("UID", "INTEGER"), ("GID", "INTEGER"), ("Logical_Size", "INTEGER")],
                              [(16, 1722515400000000000, 1722515400000000000, 1722515400000000000,
                                1722601800000000000, 33188, 501, 20, 12)]),
        "Vol_1_Data_Paths": ([("CNID", "INTEGER"), "Path"], [(16, "/Users/alice/notes.txt")]),
    })
    if "-c" in args:
        open(os.path.join(out, "Safari.csv"), "w").write("Type,URL\\nHISTORY,https://example.com\\n")
    if "-x" in args:
        open(os.path.join(out, "mac_apt.xlsx"), "w").write("xlsx")
    open(os.path.join(out, "Export", "SAFARI", "History.db"), "w").write("db")
    open(os.path.join(out, "Export", "Extraction", "big.bin"), "w").write("unpacked")
    open(os.path.join(out, "Log.20240801.txt"), "w").write("log")
    if mode == "plugin_exception":
        print("MAIN-ERROR-An exception occurred while running plugin - SAFARI")
    print("MAIN-INFO-Finished in time = 00:00:01")
    """
)


@pytest.fixture
def fake_macapt(tmp_path, monkeypatch):
    """A stand-in mac_apt.py that writes a small output folder; returns its record file."""
    folder = tmp_path / "mac_apt"
    folder.mkdir()
    (folder / "mac_apt.py").write_text(FAKE_MACAPT)
    record = tmp_path / "record.json"
    monkeypatch.setattr(macapt, "MACAPT_DIR", str(folder))
    monkeypatch.setattr(macapt, "MACAPT_PYTHON", sys.executable)
    monkeypatch.setenv("FAKE_MACAPT_ARGS", str(record))
    monkeypatch.setenv("FAKE_TESTS_DIR", str(__import__("pathlib").Path(__file__).parent))
    return record


@pytest.fixture
def dmg(tmp_path):
    return make_dmg(tmp_path / "mac.dmg")
