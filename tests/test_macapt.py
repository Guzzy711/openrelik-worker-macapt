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
import io
import os
import tarfile
import zipfile

import pytest

from src import macapt
from tests.conftest import make_dmg


def _zip(path, names):
    with zipfile.ZipFile(path, "w") as archive:
        for name in names:
            archive.writestr(name, b"x")
    return str(path)


def kind(path, name=None, input_type=macapt.INPUT_AUTO):
    return macapt.detect_input(str(path), name or os.path.basename(str(path)), input_type).kind


def test_dmg_by_trailer(tmp_path):
    source = macapt.detect_input(make_dmg(tmp_path / "upload.bin"), "upload.bin")
    assert (source.kind, source.suffix) == ("DMG", ".dmg")
    assert kind(make_dmg(tmp_path / "plain.dmg", compressed=False)) == "DMG"


def test_encrypted_dmg_is_refused(tmp_path):
    path = tmp_path / "enc.dmg"
    path.write_bytes(b"encrcdsa" + b"\0" * 2000)
    with pytest.raises(RuntimeError, match="enc.dmg is an encrypted DMG"):
        kind(path)
    # Even when the input type is set.
    with pytest.raises(RuntimeError, match="encrypted DMG"):
        kind(path, input_type="DD")


@pytest.mark.parametrize(
    "head, expected",
    [
        (macapt.EWF_MAGIC, "E01"),
        (b"KDMV", "VMDK"),
        (b"# Disk DescriptorFile\n", "VMDK"),
        (b"sprs", "SPARSE"),
        (b"\0" * 8, "DD"),
    ],
)
def test_image_magic(tmp_path, head, expected):
    path = tmp_path / "image"
    path.write_bytes(head + b"\0" * 4096)
    assert kind(path) == expected


@pytest.mark.parametrize(
    "names, expected",
    [
        (["information.turtle", "aff4/data"], "AFF4"),
        (["client_info.json", "uploads/auto/etc/hosts"], "VR"),
        (["uac.log", "[root]/etc/hosts"], "UAC"),
        (["System/Library/CoreServices/SystemVersion.plist", "Users/alice/x"], "AXIOMZIP"),
    ],
)
def test_zip_kinds(tmp_path, names, expected):
    assert kind(_zip(tmp_path / "c.zip", names)) == expected


def test_unknown_zip(tmp_path):
    with pytest.raises(RuntimeError, match="a zip that is not"):
        kind(_zip(tmp_path / "c.zip", ["random.txt"]))


def test_uac_tar_suffixes(tmp_path):
    for name, mode, suffix in (("u.tar.gz", "w:gz", ".tar.gz"), ("u.tar", "w", ".tar")):
        path = tmp_path / name
        with tarfile.open(path, mode) as archive:
            info = tarfile.TarInfo("uac.log")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        source = macapt.detect_input(str(path), name)
        assert (source.kind, source.suffix) == ("UAC", suffix)


def test_input_type_overrides(tmp_path):
    path = tmp_path / "image.bin"
    path.write_bytes(b"\0" * 4096)
    assert kind(path, input_type="E01") == "E01"
    with pytest.raises(RuntimeError, match="Unknown input type"):
        kind(path, input_type="NOPE")


def test_group_segments():
    files = [
        {"path": "/d/3", "display_name": "disk.E02"},
        {"path": "/d/1", "display_name": "mac.dmg"},
        {"path": "/d/2", "display_name": "disk.E01"},
        {"path": "/d/5", "display_name": "raw.002"},
        {"path": "/d/4", "display_name": "raw.001"},
    ]
    groups = {macapt.display_name(f): [macapt.display_name(p) for p in parts]
              for f, parts in macapt.group_segments(files)}
    assert groups == {"mac.dmg": [], "disk.E01": ["disk.E02"], "raw.001": ["raw.002"]}


def test_group_segments_without_first():
    with pytest.raises(RuntimeError, match="without the first part.*disk.E02"):
        macapt.group_segments([{"path": "/d/3", "display_name": "disk.E02"}])


def test_stage_links_parts_by_name(tmp_path):
    first, second = tmp_path / "id1", tmp_path / "id2"
    first.write_bytes(b"1")
    second.write_bytes(b"2")
    staged = macapt.stage(
        {"path": str(first), "display_name": "My Disk.E01"},
        [{"path": str(second), "display_name": "My Disk.E02"}],
        macapt.Input("E01", ".E01"),
        tmp_path / "input",
    )
    assert os.path.basename(staged) == "My_Disk.E01"
    assert sorted(os.listdir(tmp_path / "input")) == ["My_Disk.E01", "My_Disk.E02"]
    assert os.path.realpath(staged) == str(first)


def test_stage_adds_the_extension_mac_apt_needs(tmp_path):
    (tmp_path / "id").write_bytes(b"x")
    staged = macapt.stage(
        {"path": str(tmp_path / "id"), "display_name": "collection"}, [],
        macapt.Input("UAC", ".tar.gz"), tmp_path / "input",
    )
    assert staged.endswith("collection.tar.gz")


def test_selected_plugins():
    assert macapt.selected_plugins([], []) == ["FAST"]
    assert macapt.selected_plugins(["safari", "TCC", "SAFARI"], ["fsevents-"]) == [
        "SAFARI", "TCC", "FSEVENTS-"]
    with pytest.raises(RuntimeError, match="Unknown mac_apt plugins: NOPE"):
        macapt.selected_plugins(["NOPE"], [])


def test_command():
    cmd = macapt.command("DMG", "/w/mac.dmg", "/w/out", ["FAST"], "/w/pw", csv=True, xlsx=True)
    assert cmd[1].endswith("mac_apt.py")
    assert cmd[2:] == ["-o", "/w/out", "-c", "-x", "-pf", "/w/pw", "DMG", "/w/mac.dmg", "FAST"]


def test_write_password(tmp_path):
    path = macapt.write_password("s3cret", tmp_path / "pw")
    assert open(path).read() == "s3cret"
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
