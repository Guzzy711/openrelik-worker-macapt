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
"""Turn mac_apt's SQLite output into Timesketch or Elasticsearch timeline files."""

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Iterator

FORMAT_TIMESKETCH = "Timesketch JSONL"
FORMAT_ELASTICSEARCH = "Elasticsearch bulk NDJSON"
FORMATS = [FORMAT_TIMESKETCH, FORMAT_ELASTICSEARCH]

MESSAGE_FIELDS = 4
MESSAGE_MAX = 500
# How many values of a column decide whether it holds dates.
SAMPLE = 50
# Tables with no events: disk layout, and Basic_Info's mixed name/value rows.
SKIP_TABLES = {"Disk_Info", "Basic_Info"}
# mac_apt writes dates as str(datetime), in UTC: 2024-08-01 12:30:00[.123456]
DATE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(\.\d{1,6})?(Z|[+-]\d{2}:?\d{2})?$"
)
# Epoch starts that stand for "no date" (Unix, Mac absolute time, HFS).
NO_DATE_YEARS = (1904, 1970, 2001)

FS_ARTIFACT = "File system"
FS_DATA_TYPE = "macapt:fs:entry"
MACB = (
    ("m", "Modified", "Content Modification Time"),
    ("a", "Accessed", "Last Access Time"),
    ("c", "Changed", "Metadata Modification Time"),
    ("b", "Created", "Creation Time"),
)


@dataclass
class Event:
    datetime: datetime
    artifact: str
    timestamp_desc: str
    fields: dict
    data_type: str | None = None
    message: str | None = None


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def parse_time(value) -> datetime | None:
    """A mac_apt date as UTC; None when it's empty, unreadable or an epoch start."""
    if not isinstance(value, str) or not DATE.match(value.strip()):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    parsed = parsed.astimezone(timezone.utc)
    if parsed.year in NO_DATE_YEARS and parsed.month == 1 and parsed.day == 1 and (
        parsed.hour, parsed.minute, parsed.second) == (0, 0, 0):
        return None
    return parsed


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.text_factory = lambda data: data.decode("utf-8", "replace")
    return db


def tables(db_path: str) -> dict[str, int]:
    """The tables of a mac_apt database and their row counts."""
    db = _connect(db_path)
    try:
        names = [
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            name: db.execute(f"SELECT COUNT(*) FROM {_quote(name)}").fetchone()[0]
            for name in names
        }
    finally:
        db.close()


def date_columns(db: sqlite3.Connection, table: str) -> list[str]:
    """Columns whose values all look like mac_apt dates."""
    found = []
    for _, column, column_type, *_ in db.execute(f"PRAGMA table_info({_quote(table)})"):
        if column_type.upper() not in ("TEXT", ""):
            continue
        values = [
            row[0] for row in db.execute(
                f"SELECT {_quote(column)} FROM {_quote(table)}"
                f" WHERE {_quote(column)} IS NOT NULL AND {_quote(column)} != ''"
                f" LIMIT {SAMPLE}"
            )
        ]
        if values and all(isinstance(v, str) and DATE.match(v.strip()) for v in values):
            found.append(column)
    return found


def read_events(db_path: str, exclude=()) -> Iterator[Event]:
    """Events from every table with dates: one per distinct time of a row."""
    exclude = {name.lower() for name in exclude}
    db = _connect(db_path)
    try:
        names = [
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        for table in names:
            if table in SKIP_TABLES or table.lower() in exclude:
                continue
            dates = date_columns(db, table)
            if not dates:
                continue
            cursor = db.execute(f"SELECT * FROM {_quote(table)}")
            columns = [d[0] for d in cursor.description]
            for row in cursor:
                values = dict(zip(columns, row))
                fields = {
                    slug(name): value
                    for name, value in values.items()
                    if value not in ("", None) and not isinstance(value, bytes) and slug(name)
                }
                by_time: dict[datetime, list[str]] = {}
                for column in dates:
                    moment = parse_time(values[column])
                    if moment is not None:
                        by_time.setdefault(moment, []).append(column.replace("_", " "))
                for moment, labels in by_time.items():
                    yield Event(moment, table, "; ".join(labels), fields)
    finally:
        db.close()


def _from_ns(value) -> datetime | None:
    if not isinstance(value, int) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(value / 1_000_000_000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def read_fs_events(apfs_db: str) -> Iterator[Event]:
    """File system events from mac_apt's APFS database: one per distinct time of a file."""
    db = _connect(apfs_db)
    try:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for inodes in sorted(n for n in names if n.endswith("_Inodes")):
            prefix = inodes[: -len("_Inodes")]
            paths = prefix + "_Paths"
            if paths not in names:
                continue
            volume = re.sub(r"^Vol_\d+_", "", prefix)
            cursor = db.execute(
                "SELECT p.Path, i.CNID, i.Modified, i.Accessed, i.Changed, i.Created,"
                " i.Mode, i.UID, i.GID, i.Logical_Size"
                f" FROM {_quote(inodes)} i JOIN {_quote(paths)} p ON p.CNID = i.CNID"
            )
            for path, cnid, *times, mode, uid, gid, size in cursor:
                by_time: dict[datetime, list] = {}
                for (letter, _, desc), value in zip(MACB, times):
                    moment = _from_ns(value)
                    if moment:
                        by_time.setdefault(moment, []).append((letter, desc))
                mode_text = oct(mode) if isinstance(mode, int) else str(mode)
                for moment, kinds in by_time.items():
                    letters = {letter for letter, _ in kinds}
                    macb = "".join(l if l in letters else "." for l, _, _ in MACB)
                    yield Event(
                        datetime=moment,
                        artifact=FS_ARTIFACT,
                        timestamp_desc="; ".join(desc for _, desc in kinds),
                        data_type=FS_DATA_TYPE,
                        message=f"[{macb}] {path} ({mode_text}, uid {uid}, gid {gid}, {size} bytes)",
                        fields={
                            "path": path,
                            "macb": macb,
                            "inode": cnid,
                            "mode": mode_text,
                            "uid": uid,
                            "gid": gid,
                            "size": size,
                            "volume": volume,
                        },
                    )
    finally:
        db.close()


def message(event: Event) -> str:
    if event.message:
        return event.message[:MESSAGE_MAX]
    values = [str(v) for v in list(event.fields.values())[:MESSAGE_FIELDS]]
    text = f"{event.artifact}: " + " | ".join(values) if values else event.artifact
    return text[:MESSAGE_MAX]


def data_type(event: Event) -> str:
    return event.data_type or f"macapt:{slug(event.artifact)}"


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds" if not when.microsecond else "microseconds")


def timesketch_record(event: Event, source: str, hostname: str | None = None) -> dict:
    """Timesketch JSONL, with @timestamp so Kibana can use it as well."""
    record = {
        "message": message(event),
        "datetime": _iso(event.datetime),
        "@timestamp": _iso(event.datetime),
        "timestamp": int(event.datetime.timestamp() * 1_000_000),
        "timestamp_desc": event.timestamp_desc,
        "data_type": data_type(event),
        "artifact": event.artifact,
        "source_file": source,
    }
    if hostname:
        record["hostname"] = hostname
    for key, value in event.fields.items():
        record.setdefault(key, value)
    return record


def elasticsearch_record(event: Event, source: str, hostname: str | None = None) -> dict:
    """An ECS-style document; the artifact's columns go under "macapt"."""
    record = {
        "@timestamp": _iso(event.datetime),
        "message": message(event),
        "event": {
            "action": event.timestamp_desc,
            "dataset": data_type(event).replace(":", "."),
            "module": "macapt",
        },
        "macapt": {"artifact": event.artifact, "source_file": source, **event.fields},
    }
    if hostname:
        record["host"] = {"name": hostname}
    return record


def index_name(source: str) -> str:
    """An Elasticsearch index name: lowercase, without the characters ES rejects."""
    name = re.sub(r"[^a-z0-9_.-]+", "-", source.lower()).strip("-_.")
    return f"macapt-{name or 'unknown'}"


class Writer:
    """Writes events to output files.

    new_file(part) returns the path of a new output file; it's called for the
    first event, and for Elasticsearch again whenever a file reaches max_bytes so
    each file can be sent in one _bulk request.
    """

    def __init__(
        self,
        output_format: str,
        source: str,
        new_file: Callable[[int], str],
        hostname: str | None = None,
        max_bytes: int = 50 * 1024 * 1024,
    ):
        self.output_format = output_format
        self.source = source
        self.hostname = hostname
        self.action = json.dumps({"index": {"_index": index_name(source)}}) + "\n"
        self.new_file = new_file
        self.max_bytes = max_bytes
        self.events = 0
        self.part = 0
        self._handle = None
        self._written = 0

    def write(self, event: Event) -> None:
        if self.output_format == FORMAT_ELASTICSEARCH:
            record = elasticsearch_record(event, self.source, self.hostname)
            line = self.action + json.dumps(record, default=str) + "\n"
        else:
            record = timesketch_record(event, self.source, self.hostname)
            line = json.dumps(record, default=str) + "\n"
        data = line.encode("utf-8")
        rotate = (
            self.output_format == FORMAT_ELASTICSEARCH
            and self._written
            and self._written + len(data) > self.max_bytes
        )
        if self._handle is None or rotate:
            self.close()
            self.part += 1
            self._handle = open(self.new_file(self.part), "wb")
            self._written = 0
        self._handle.write(data)
        self._written += len(data)
        self.events += 1

    def close(self) -> None:
        if self._handle:
            self._handle.close()
            self._handle = None
