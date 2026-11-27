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
import base64
import json
import os
import zipfile

import pytest

from src import tasks
from tests.conftest import make_dmg


def run(input_files, tmp_path, **config):
    out = tmp_path / "output"
    out.mkdir(exist_ok=True)
    tasks.macapt_task.send_event = lambda *a, **k: None
    result = tasks.macapt_task.run(
        input_files=input_files, output_path=str(out), workflow_id="wf", task_config=config,
    )
    return json.loads(base64.b64decode(result)), out


def one(path, name=None):
    return [{"id": 1, "path": path, "display_name": name or os.path.basename(path)}]


def test_dmg(dmg, fake_macapt, tmp_path):
    result, out = run(one(dmg), tmp_path)
    record = json.load(open(fake_macapt))
    assert record["type"] == "DMG"
    assert record["plugins"] == ["FAST"]
    assert record["input_real"] == dmg
    assert "-c" in record["argv"] and "-x" not in record["argv"] and "-pf" not in record["argv"]

    files = {f["display_name"]: f for f in result["output_files"]}
    assert set(files) == {
        "mac_macapt_timeline.jsonl", "mac_mac_apt.db", "mac_ASL.db", "Safari.csv",
        "mac_macapt_export.zip", "mac_mac_apt.log",
    }
    assert files["mac_ASL.db"]["data_type"] == "macapt:sqlite:asl"
    assert files["Safari.csv"]["data_type"] == "macapt:csv:safari"

    events = [json.loads(l) for l in open(files["mac_macapt_timeline.jsonl"]["path"])]
    assert [e["data_type"] for e in events] == ["macapt:safari", "macapt:safari", "macapt:asl"]
    assert events[0]["hostname"] == "Alices-MacBook"
    assert events[0]["source_file"] == "mac"

    names = zipfile.ZipFile(files["mac_macapt_export.zip"]["path"]).namelist()
    assert names == ["mac_export/SAFARI/History.db"]

    report = result["task_report"]
    assert report["summary"] == (
        "Apple disk image, 15.1: 3 artifacts with data, 5 rows, 3 timeline events")
    assert "|Computer name|Alices-MacBook|" in report["content"]
    assert "|ASL/ASL|1|" in report["content"]
    assert not [p for p in os.listdir(out) if p.startswith("macapt-")]


def test_switches(dmg, fake_macapt, tmp_path):
    result, _ = run(
        one(dmg), tmp_path, sqlite_db=False, csv_files=False, export_zip=False, xlsx=True,
        apfs_db=True, fs_timeline=True, timeline_format=tasks.timeline.FORMAT_ELASTICSEARCH,
        plugins=["SAFARI", "ASL"], exclude_plugins=["FSEVENTS"], timeline_exclude="Safari",
    )
    record = json.load(open(fake_macapt))
    assert record["plugins"] == ["SAFARI", "ASL", "FSEVENTS-"]
    assert "-c" not in record["argv"] and "-x" in record["argv"]
    files = {f["display_name"]: f for f in result["output_files"]}
    assert set(files) == {
        "mac_macapt_timeline_part001.ndjson", "mac_APFS_Volumes_ABC.db", "mac_mac_apt.xlsx",
        "mac_mac_apt.log",
    }
    lines = open(files["mac_macapt_timeline_part001.ndjson"]["path"]).read().splitlines()
    datasets = [json.loads(l)["event"]["dataset"] for l in lines[1::2]]
    assert datasets == ["macapt.asl", "macapt.fs.entry", "macapt.fs.entry"]


def test_password_is_passed_in_a_file_and_kept_out_of_the_log(dmg, fake_macapt, tmp_path):
    result, _ = run(one(dmg), tmp_path, password="hunter2")
    record = json.load(open(fake_macapt))
    assert record["password"] == "hunter2"
    assert "hunter2" not in record["argv"]
    log = next(f for f in result["output_files"] if f["data_type"] == "macapt:log")
    text = open(log["path"]).read()
    assert "hunter2" not in text and "********" in text


def test_split_e01(tmp_path, fake_macapt):
    from src import macapt
    parts = []
    for number, name in ((1, "disk.E01"), (2, "disk.E02")):
        path = tmp_path / f"id{number}"
        path.write_bytes(macapt.EWF_MAGIC + b"\0" * 1024)
        parts.append({"id": number, "path": str(path), "display_name": name})
    result, _ = run(list(reversed(parts)), tmp_path)
    record = json.load(open(fake_macapt))
    assert record["type"] == "E01"
    assert record["staged"] == ["disk.E01", "disk.E02"]
    assert "|Input|disk.E01 (+1 parts)|" in result["task_report"]["content"]


@pytest.mark.parametrize(
    "mode, message",
    [
        ("no_macos", "mac.dmg: mac_apt found no macOS installation"),
        ("needs_password", "the macOS volume is encrypted \\(FileVault\\): enter"),
        ("wrong_password", "mac.dmg: wrong password or recovery key"),
        ("load_failed", "mac_apt could not read mac.dmg"),
        ("fail", "mac_apt exited with 1"),
    ],
)
def test_failures(dmg, fake_macapt, tmp_path, monkeypatch, mode, message):
    monkeypatch.setenv("FAKE_MACAPT_MODE", mode)
    with pytest.raises(RuntimeError, match=message):
        run(one(dmg), tmp_path)
    assert not [p for p in os.listdir(tmp_path / "output") if p.startswith("macapt-")]


def test_plugin_exception_is_reported(dmg, fake_macapt, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MACAPT_MODE", "plugin_exception")
    result, _ = run(one(dmg), tmp_path)
    assert "## Plugins that failed" in result["task_report"]["content"]
    assert "SAFARI" in result["task_report"]["content"]


def test_two_inputs(tmp_path, fake_macapt):
    first = make_dmg(tmp_path / "a.dmg")
    second = make_dmg(tmp_path / "b.dmg")
    result, _ = run(
        [{"id": 1, "path": first, "display_name": "a.dmg"},
         {"id": 2, "path": second, "display_name": "b.dmg"}], tmp_path)
    assert result["task_report"]["title"] == "mac_apt (2 inputs)"


def test_no_input(tmp_path):
    with pytest.raises(RuntimeError, match="No macOS image"):
        run([{"id": 1, "path": str(tmp_path / "x.txt"), "display_name": "x.txt"}], tmp_path)
