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
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from collections import deque
from pathlib import Path

from openrelik_common import telemetry
from openrelik_worker_common.file_utils import create_output_file
from openrelik_worker_common.reporting import MarkdownTable, Priority, Report
from openrelik_worker_common.task_utils import create_task_result, get_input_files

from . import macapt, timeline
from .app import celery

TASK_NAME = "openrelik-worker-macapt.tasks.macapt"
COMPATIBLE_INPUTS = {
    "data_types": [],
    "mime_types": [],
    "filenames": macapt.COMPATIBLE_FILENAMES,
}
PROGRESS_SECONDS = 30
LOG_TAIL = 40
MAIN_DB = "mac_apt.db"
APFS_DB_PREFIX = "APFS_Volumes_"
# Left out of the export zip: what mac_apt unpacked from a UAC or Velociraptor zip.
ZIP_SKIP = ("Extraction",)
PLUGIN_EXCEPTION = re.compile(r"An exception occurred while running plugin - (\S+)")
# Basic_Info rows shown in the report, by mac_apt's name for them.
SYSTEM_INFO = (
    ("macOS Version", "macOS"),
    ("macOS Build Version", "Build"),
    ("ComputerName", "Computer name"),
    ("HostName", "Host name"),
    ("Model", "Model"),
    ("Mac Serial Number", "Serial number"),
    ("TimeZone Set", "Timezone"),
)

TASK_METADATA = {
    "display_name": "mac_apt: macOS artifacts",
    "description": (
        f"Run mac_apt {macapt.MACAPT_VERSION} on a macOS disk image (DMG, E01, raw/dd,"
        " VMDK, AFF4, sparseimage) or a UAC, Velociraptor or AXIOM collection zip."
        " Writes mac_apt's SQLite database, a CSV per artifact, the exported files, and"
        " a timeline for Timesketch or Elasticsearch."
    ),
    "task_config": [
        {
            "name": "input_type",
            "label": "Input type",
            "description": "auto: from the file's content. Set it when auto picks the wrong one.",
            "type": "select",
            "items": macapt.INPUT_TYPES,
            "required": False,
        },
        {
            "name": "plugins",
            "label": "Plugins",
            "description": (
                "mac_apt plugins to run. FAST (default) runs all except IDEVICEBACKUPS,"
                " SPOTLIGHT and UNIFIEDLOGEXPORT; ALL runs every plugin."
            ),
            "type": "autocomplete",
            "items": [macapt.FAST, macapt.ALL, *macapt.PLUGINS],
            "required": False,
        },
        {
            "name": "exclude_plugins",
            "label": "Skip plugins",
            "description": "Plugins to leave out of FAST or ALL, such as FSEVENTS.",
            "type": "autocomplete",
            "items": macapt.PLUGINS,
            "required": False,
        },
        {
            "name": "password",
            "label": "Password or recovery key",
            "description": (
                "For an encrypted (FileVault) APFS volume: a user's password or the"
                " Personal Recovery Key, exactly as shown."
            ),
            "type": "text",
            "required": False,
        },
        {
            "name": "timeline_format",
            "label": "Timeline format",
            "description": (
                "Timesketch JSONL (default, with @timestamp, works with the"
                " Elasticsearch worker too) or Elasticsearch bulk NDJSON."
            ),
            "type": "select",
            "items": timeline.FORMATS,
            "required": False,
        },
        {
            "name": "timeline_exclude",
            "label": "Tables left out of the timeline",
            "description": "mac_apt tables, comma separated, such as FsEvents, Safari.",
            "type": "text",
            "required": False,
        },
        {
            "name": "fs_timeline",
            "label": "File system timeline (APFS)",
            "description": (
                "Add a MACB event for each time of each file on an APFS volume. Large:"
                " millions of events for a full Mac."
            ),
            "type": "switch",
            "value": False,
            "required": False,
        },
        {
            "name": "sqlite_db",
            "label": "SQLite database",
            "description": "Add mac_apt.db (one table per artifact) and the plugins' own databases.",
            "type": "switch",
            "value": True,
            "required": False,
        },
        {
            "name": "apfs_db",
            "label": "APFS metadata database",
            "description": "Add mac_apt's APFS database: every file's inode, path and times. Large.",
            "type": "switch",
            "value": False,
            "required": False,
        },
        {
            "name": "csv_files",
            "label": "CSV per artifact",
            "description": "Add each mac_apt table as a CSV file.",
            "type": "switch",
            "value": True,
            "required": False,
        },
        {
            "name": "xlsx",
            "label": "Excel workbook",
            "description": "Add mac_apt.xlsx, a sheet per artifact.",
            "type": "switch",
            "value": False,
            "required": False,
        },
        {
            "name": "export_zip",
            "label": "Exported files (zip)",
            "description": "Add the source files mac_apt exported (plists, databases, ...) as a zip.",
            "type": "switch",
            "value": True,
            "required": False,
        },
    ],
}


def _split(value) -> list[str]:
    """A list from an autocomplete (list) or text (comma separated) field."""
    if not value:
        return []
    if isinstance(value, str):
        value = value.split(",")
    return [v.strip() for v in value if v and v.strip()]


def _switch(value, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _base_name(name: str) -> str:
    parts = macapt.segment(name)
    if parts:
        return parts[0]
    lower = name.lower()
    for ext in sorted(macapt.IMAGE_EXTENSIONS, key=len, reverse=True):
        if lower.endswith(ext):
            return name[: -len(ext)]
    return name


class Run:
    """What a mac_apt run said: its last lines and the messages that matter."""

    def __init__(self):
        self.tail = deque(maxlen=LOG_TAIL)
        self.no_macos = False
        self.needs_password = False
        self.wrong_password = False
        self.input_error = False
        self.errors = 0
        self.plugin_exceptions: list[str] = []

    def add(self, line: str) -> None:
        if not line.strip():
            return
        self.tail.append(line.rstrip())
        self.no_macos |= macapt.NO_MACOS in line
        self.needs_password |= macapt.NEEDS_PASSWORD in line
        self.wrong_password |= any(m in line for m in macapt.WRONG_PASSWORD)
        self.input_error |= any(m in line for m in macapt.INPUT_ERRORS)
        if "-ERROR-" in line or "-CRITICAL-" in line:
            self.errors += 1
        match = PLUGIN_EXCEPTION.search(line)
        if match and match[1] not in self.plugin_exceptions:
            self.plugin_exceptions.append(match[1])


def run_macapt(task, cmd: list[str], log_path: str, secrets=()) -> Run:
    """Run mac_apt, sending progress; secrets are blanked out of its output."""
    secrets = [secret for secret in secrets if secret]
    run = Run()
    last_progress = time.monotonic()
    with open(log_path, "w", encoding="utf-8") as log, subprocess.Popen(
        cmd,
        cwd=macapt.MACAPT_DIR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        for line in process.stdout:
            for secret in secrets:
                line = line.replace(secret, "********")
            log.write(line)
            run.add(line)
            if time.monotonic() - last_progress > PROGRESS_SECONDS:
                task.send_event("task-progress", data={"mac_apt": run.tail[-1] if run.tail else ""})
                last_progress = time.monotonic()
    if process.returncode:
        raise RuntimeError(
            f"mac_apt exited with {process.returncode}:\n" + "\n".join(run.tail)
        )
    return run


def check_run(run: Run, name: str, out_dir: Path) -> None:
    """Raise when mac_apt didn't get to the artifacts; it exits with 0 then."""
    tail = "\n".join(run.tail)
    if run.wrong_password:
        raise RuntimeError(f"{name}: wrong password or recovery key for the encrypted volume.")
    if run.no_macos and run.needs_password:
        raise RuntimeError(
            f"{name}: the macOS volume is encrypted (FileVault): enter a user's password"
            " or the recovery key in 'Password or recovery key'."
        )
    if run.no_macos:
        raise RuntimeError(f"{name}: mac_apt found no macOS installation.\n{tail}")
    if run.input_error or not (out_dir / MAIN_DB).is_file():
        raise RuntimeError(f"mac_apt could not read {name}:\n{tail}")


def system_info(db_path: Path) -> dict[str, str]:
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = db.execute("SELECT Name, Data FROM Basic_Info").fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return {}
    found = {}
    for key, value in rows:
        if value not in (None, "") and key not in found:
            found[key] = str(value)
    return {label: found[key] for key, label in SYSTEM_INFO if key in found}


def zip_folder(folder: Path, zip_path: str, root: str) -> int:
    files = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        for path in sorted(folder.rglob("*")):
            relative = path.relative_to(folder)
            if relative.parts[0] in ZIP_SKIP or not path.is_file():
                continue
            archive.write(path, f"{root}/{relative.as_posix()}")
            files += 1
    return files


def write_timeline(sources, output_format, source, base, hostname, new_output):
    """Timeline files from event iterators; returns the number of events."""
    suffix = ".ndjson" if output_format == timeline.FORMAT_ELASTICSEARCH else ".jsonl"

    def new_file(part: int) -> str:
        name = f"{base}_macapt_timeline"
        if output_format == timeline.FORMAT_ELASTICSEARCH:
            name += f"_part{part:03d}"
        return new_output(name + suffix, "macapt:timeline").path

    writer = timeline.Writer(output_format, source, new_file, hostname)
    try:
        for events in sources:
            for event in events:
                writer.write(event)
    finally:
        writer.close()
    return writer.events


@celery.task(bind=True, name=TASK_NAME, metadata=TASK_METADATA)
def macapt_task(
    self,
    pipe_result: str = None,
    input_files: list = None,
    output_path: str = None,
    workflow_id: str = None,
    task_config: dict = None,
) -> str:
    """Run mac_apt on each macOS image or collection."""
    task_config = task_config or {}
    input_files = get_input_files(pipe_result, input_files or [], filter=COMPATIBLE_INPUTS)
    telemetry.add_attribute_to_current_span("input_files", input_files)
    telemetry.add_attribute_to_current_span("workflow_id", workflow_id)
    if not input_files:
        raise RuntimeError(
            "No macOS image in the input files: a DMG, E01, raw/dd, VMDK, AFF4 or"
            " sparseimage, or a UAC, Velociraptor or AXIOM collection."
        )

    input_type = task_config.get("input_type") or macapt.INPUT_AUTO
    plugins = macapt.selected_plugins(
        _split(task_config.get("plugins")), _split(task_config.get("exclude_plugins"))
    )
    password = task_config.get("password") or None
    output_format = task_config.get("timeline_format") or timeline.FORMAT_TIMESKETCH
    timeline_exclude = _split(task_config.get("timeline_exclude"))
    fs_timeline = _switch(task_config.get("fs_timeline"), False)
    sqlite_db = _switch(task_config.get("sqlite_db"), True)
    apfs_db = _switch(task_config.get("apfs_db"), False)
    csv_files = _switch(task_config.get("csv_files"), True)
    xlsx = _switch(task_config.get("xlsx"), False)
    export_zip = _switch(task_config.get("export_zip"), True)

    output_files = []
    reports = []
    for input_file, parts in macapt.group_segments(input_files):
        name = macapt.display_name(input_file)
        base = _base_name(name)

        def new_output(display_name, data_type, original_path=None):
            output = create_output_file(
                output_path,
                display_name=display_name,
                data_type=data_type,
                original_path=original_path,
                source_file_id=input_file.get("id"),
            )
            output_files.append(output.to_dict())
            return output

        source = macapt.detect_input(input_file["path"], name, input_type)
        self.send_event("task-progress", data={"file": name, "input": source.kind})
        work = Path(tempfile.mkdtemp(prefix="macapt-", dir=output_path))
        started = time.monotonic()
        try:
            staged = macapt.stage(input_file, parts, source, work / "input")
            password_file = (
                macapt.write_password(password, work / "password.txt") if password else None
            )
            out_dir = work / "out"
            cmd = macapt.command(
                source.kind, staged, str(out_dir), plugins, password_file, csv_files, xlsx
            )
            log_path = work / "mac_apt.log"
            run = run_macapt(self, cmd, str(log_path), (password,))
            check_run(run, name, out_dir)
            run_time = time.monotonic() - started

            main_db = out_dir / MAIN_DB
            info = system_info(main_db)
            hostname = info.get("Computer name") or info.get("Host name")
            table_rows = timeline.tables(str(main_db))
            dbs = sorted(
                p for p in out_dir.glob("*.db")
                if p.name != MAIN_DB and p.stat().st_size
            )
            apfs_dbs = [p for p in dbs if p.name.startswith(APFS_DB_PREFIX)]
            plugin_dbs = [p for p in dbs if p not in apfs_dbs]
            for db in plugin_dbs:
                for table, rows in timeline.tables(str(db)).items():
                    table_rows[f"{db.stem}/{table}"] = rows

            sources = [timeline.read_events(str(main_db), timeline_exclude)]
            sources += [timeline.read_events(str(db), timeline_exclude) for db in plugin_dbs]
            if fs_timeline:
                sources += [timeline.read_fs_events(str(db)) for db in apfs_dbs]
            events = write_timeline(sources, output_format, base, base, hostname, new_output)

            if sqlite_db:
                shutil.move(main_db, new_output(f"{base}_mac_apt.db", "macapt:sqlite").path)
                for db in plugin_dbs:
                    output = new_output(f"{base}_{db.name}", f"macapt:sqlite:{timeline.slug(db.stem)}")
                    shutil.move(db, output.path)
            if apfs_db:
                for db in apfs_dbs:
                    shutil.move(db, new_output(f"{base}_{db.name}", "macapt:sqlite:apfs").path)
            if csv_files:
                for csv in sorted(out_dir.glob("*.csv")):
                    output = new_output(
                        csv.name, f"macapt:csv:{timeline.slug(csv.stem)}", csv.name
                    )
                    shutil.move(csv, output.path)
            workbook = out_dir / "mac_apt.xlsx"
            if xlsx and workbook.is_file():
                shutil.move(workbook, new_output(f"{base}_mac_apt.xlsx", "macapt:xlsx").path)
            exported = 0
            export_dir = out_dir / "Export"
            if export_zip and export_dir.is_dir():
                output = new_output(f"{base}_macapt_export.zip", "macapt:export")
                exported = zip_folder(export_dir, output.path, f"{base}_export")
            shutil.move(log_path, new_output(f"{base}_mac_apt.log", "macapt:log").path)
        finally:
            shutil.rmtree(work, ignore_errors=True)

        with_data = {t: r for t, r in table_rows.items() if r and t not in timeline.SKIP_TABLES}
        report = Report(f"mac_apt: {name}")
        report.summary = (
            f"{macapt.INPUT_LABELS.get(source.kind, source.kind)}"
            + (f", {info['macOS']}" if "macOS" in info else "")
            + f": {len(with_data)} artifacts with data, {sum(with_data.values())} rows,"
            f" {events} timeline events"
        )
        section = report.add_section()
        section.add_header("Run")
        table = MarkdownTable(["Field", "Value"])
        for field, value in (
            ("Input", name + (f" (+{len(parts)} parts)" if parts else "")),
            ("Input type", f"{macapt.INPUT_LABELS.get(source.kind, source.kind)} ({source.kind})"),
            ("mac_apt", macapt.MACAPT_VERSION),
            ("Plugins", " ".join(plugins)),
            *info.items(),
            ("Run time", f"{run_time:.0f} s"),
            ("Timeline", f"{events} events ({output_format})"
             + (", with file system" if fs_timeline else "")),
            ("Exported files", str(exported) if export_zip else "not added"),
            ("Errors in the mac_apt log", str(run.errors)),
        ):
            table.add_row([field, value])
        section.add_table(table)
        if run.plugin_exceptions:
            report.priority = Priority.MEDIUM
            section = report.add_section()
            section.add_header("Plugins that failed")
            section.add_paragraph(
                "These plugins raised an exception; their output may be missing or"
                " partial. See the mac_apt log: " + ", ".join(run.plugin_exceptions)
            )
        section = report.add_section()
        section.add_header(f"Artifacts with data ({len(with_data)})")
        if with_data:
            table = MarkdownTable(["Table", "Rows"])
            for name_, rows in sorted(with_data.items(), key=lambda kv: -kv[1]):
                table.add_row([name_, str(rows)])
            section.add_table(table)
        else:
            report.priority = Priority.MEDIUM
            section.add_paragraph("No artifact returned data. Last mac_apt output:")
            section.add_code_block("\n".join(run.tail))
        reports.append(report)

    task_report = reports[0]
    if len(reports) > 1:
        task_report = Report(f"mac_apt ({len(reports)} inputs)")
        task_report.summary = "; ".join(r.summary for r in reports)
        for file_report in reports:
            section = task_report.add_section()
            section.add_header(file_report.title)
            section.add_paragraph(file_report.summary)
    return create_task_result(
        output_files=output_files,
        workflow_id=workflow_id,
        task_report=task_report.to_dict(),
    )
