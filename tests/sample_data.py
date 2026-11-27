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
"""Sample mac_apt output, shared by the tests and the fake mac_apt.py."""

import sqlite3


def make_db(path, tables):
    """A SQLite file: {table: (columns, rows)}, every column TEXT unless given as (name, type)."""
    db = sqlite3.connect(path)
    for table, (columns, rows) in tables.items():
        spec = ", ".join(
            f'"{c[0]}" {c[1]}' if isinstance(c, tuple) else f'"{c}" TEXT' for c in columns
        )
        db.execute(f'CREATE TABLE "{table}" ({spec})')
        db.executemany(
            f'INSERT INTO "{table}" VALUES ({", ".join("?" * len(columns))})', rows
        )
    db.commit()
    db.close()
    return str(path)


MAIN_TABLES = {
    "Disk_Info": (["Type", "Name"], [("Disk", "")]),
    "Basic_Info": (
        ["INFO_TYPE", "Name", "Data", "Description", "Source"],
        [
            ("SYSTEM", "macOS Version", "15.1", "Sequoia", "/System/.../SystemVersion.plist"),
            ("SYSTEM", "ComputerName", "Alices-MacBook", "", "preferences.plist"),
            ("APFS", "Created Time", "2024-01-01 10:00:00", "", ""),
        ],
    ),
    "Safari": (
        ["Type", "Name_or_Title", "URL", "Date", "Other_Date", "User", "Source"],
        [
            ("HISTORY", "Example", "https://example.com", "2024-08-01 12:30:00.123456",
             "2024-08-01 12:30:00.123456", "alice", "/Users/alice/Library/Safari/History.db"),
            ("HISTORY", "Other", "https://other.example", "2024-08-02 08:00:00", "", "alice", "x"),
            ("TOPSITE", "No date", "https://nodate.example", "", "", "alice", "x"),
        ],
    ),
    "Users": (["Username", "UID"], [("alice", "501")]),
}
