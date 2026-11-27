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
import json
from datetime import datetime, timezone

from src import timeline
from tests.sample_data import MAIN_TABLES, make_db


def test_parse_time():
    assert timeline.parse_time("2024-08-01 12:30:00.123456") == datetime(
        2024, 8, 1, 12, 30, 0, 123456, tzinfo=timezone.utc)
    assert timeline.parse_time("2024-08-01 14:30:00+02:00") == datetime(
        2024, 8, 1, 12, 30, tzinfo=timezone.utc)
    for value in ("", None, "yesterday", 5, "2001-01-01 00:00:00", "1970-01-01 00:00:00"):
        assert timeline.parse_time(value) is None


def test_read_events(tmp_path):
    db = make_db(tmp_path / "mac_apt.db", MAIN_TABLES)
    events = list(timeline.read_events(db))
    # Safari only: Basic_Info is skipped, Users has no dates, a row without a date has no event.
    assert [e.artifact for e in events] == ["Safari", "Safari"]
    first = events[0]
    # Two columns with the same time make one event.
    assert first.timestamp_desc == "Date; Other Date"
    assert first.fields["url"] == "https://example.com"
    assert first.datetime == datetime(2024, 8, 1, 12, 30, 0, 123456, tzinfo=timezone.utc)
    assert events[1].timestamp_desc == "Date"
    assert list(timeline.read_events(db, exclude=["safari"])) == []


def test_mixed_column_is_not_a_date(tmp_path):
    db = make_db(tmp_path / "t.db", {"T": (["When", "What"], [("2024-08-01 12:30:00", "a"), ("soon", "b")])})
    assert list(timeline.read_events(db)) == []


def test_tables(tmp_path):
    db = make_db(tmp_path / "mac_apt.db", MAIN_TABLES)
    assert timeline.tables(db) == {"Basic_Info": 3, "Disk_Info": 1, "Safari": 3, "Users": 1}


def test_fs_events(tmp_path):
    db = make_db(tmp_path / "apfs.db", {
        "Vol_1_Data_Inodes": (
            [("CNID", "INTEGER"), ("Created", "INTEGER"), ("Modified", "INTEGER"),
             ("Changed", "INTEGER"), ("Accessed", "INTEGER"), ("Mode", "INTEGER"),
             ("UID", "INTEGER"), ("GID", "INTEGER"), ("Logical_Size", "INTEGER")],
            [(16, 1722515400000000000, 1722515400000000000, 1722515400000000000,
              1722601800000000000, 33188, 501, 20, 12),
             (17, 0, 0, 0, 0, 33188, 0, 0, 0)],
        ),
        "Vol_1_Data_Paths": ([("CNID", "INTEGER"), "Path"], [(16, "/a.txt"), (17, "/b")]),
    })
    events = list(timeline.read_fs_events(db))
    assert [e.fields["macb"] for e in events] == ["m.cb", ".a.."]
    assert events[0].message == "[m.cb] /a.txt (0o100644, uid 501, gid 20, 12 bytes)"
    assert events[0].fields["volume"] == "Data"
    assert timeline.data_type(events[0]) == "macapt:fs:entry"


def test_records():
    event = timeline.Event(
        datetime(2024, 8, 1, 12, 30, tzinfo=timezone.utc), "Safari", "Date",
        {"url": "https://example.com", "user": "alice"},
    )
    ts = timeline.timesketch_record(event, "mac", "Alices-MacBook")
    assert ts["data_type"] == "macapt:safari"
    assert ts["hostname"] == "Alices-MacBook"
    assert ts["message"] == "Safari: https://example.com | alice"
    assert ts["timestamp"] == 1722515400000000
    es = timeline.elasticsearch_record(event, "mac", "Alices-MacBook")
    assert es["event"] == {"action": "Date", "dataset": "macapt.safari", "module": "macapt"}
    assert es["host"] == {"name": "Alices-MacBook"}
    assert es["macapt"]["url"] == "https://example.com"
    assert timeline.index_name("Alice's Mac") == "macapt-alice-s-mac"


def test_writer_rotates_elasticsearch_files(tmp_path):
    paths = []

    def new_file(part):
        paths.append(tmp_path / f"part{part}")
        return paths[-1]

    writer = timeline.Writer(timeline.FORMAT_ELASTICSEARCH, "mac", new_file, max_bytes=400)
    event = timeline.Event(datetime(2024, 8, 1, tzinfo=timezone.utc), "Safari", "Date", {"x": "y" * 100})
    for _ in range(4):
        writer.write(event)
    writer.close()
    assert writer.events == 4 and len(paths) > 1
    action = json.loads(paths[0].read_text().splitlines()[0])
    assert action == {"index": {"_index": "macapt-mac"}}
