# OpenRelik worker: mac_apt

Runs [mac_apt](https://github.com/ydkhatri/mac_apt) (macOS Artifact Parsing Tool) on
macOS disk images and collections in [OpenRelik](https://openrelik.org). The image has
mac_apt 1.39.0.

## Inputs

| Input | Files | mac_apt |
| --- | --- | --- |
| Apple disk image | `.dmg`: uncompressed or zlib, bzip2, lzfse, ADC compressed | `DMG` |
| EnCase image | `.E01`, split as `.E01`, `.E02`, ... | `E01` |
| Raw image | `.dd`, `.raw`, `.img`, `.bin`, split as `.001`, `.002`, ... | `DD` |
| VMware disk | `.vmdk` | `VMDK` |
| AFF4 image | `.aff4` | `AFF4` |
| Sparse image | `.sparseimage` | `SPARSE` |
| UAC collection | `.tar.gz`, `.tar`, `.zip` | `UAC` |
| Velociraptor collection | `.zip` with `client_info.json` | `VR` |
| AXIOM targeted collection | `.zip` | `AXIOMZIP` |

The *Input type* setting is `auto` by default: the type comes from the file's content (the
DMG `koly` trailer, the EWF, VMDK and sparseimage signatures, a zip's or tar's members),
not its name. Set it when auto picks the wrong one.

A split image is uploaded as all its parts; select them all as the task's input. The
worker links the parts under their own names so mac_apt can find them, and fails if the
first part (`.E01` or `.001`) is missing.

Encrypted DMGs (`hdiutil` AES) are not supported by mac_apt: decrypt them on a Mac first
(`hdiutil convert -format UDRO`). An encrypted (FileVault) APFS volume is decrypted with a
user's password or the Personal Recovery Key in *Password or recovery key*; the worker
gives it to mac_apt in a file, not on the command line, and blanks it out of the log.

## Task: mac_apt: macOS artifacts

Settings:

- **Plugins**: mac_apt plugins to run, such as `SAFARI`, `TCC`. `FAST` (default) runs all
  but `IDEVICEBACKUPS`, `SPOTLIGHT` and `UNIFIEDLOGEXPORT`; `ALL` runs every plugin.
- **Skip plugins**: plugins to leave out of `FAST` or `ALL`.
- **Password or recovery key**: for a FileVault volume.
- **Timeline format**: Timesketch JSONL (default) or Elasticsearch bulk NDJSON.
- **Tables left out of the timeline**: mac_apt tables, comma separated (`FsEvents, Safari`).
- **File system timeline (APFS)**: off by default; adds MACB events for every file.
- **SQLite database**, **CSV per artifact**, **Exported files (zip)**: on by default.
- **APFS metadata database**, **Excel workbook**: off by default.

Outputs:

- `<input>_mac_apt.db`: mac_apt's SQLite database, one table per artifact
  (`macapt:sqlite`), and the plugins' own databases such as `<input>_ASL.db`
  (`macapt:sqlite:<name>`).
- One CSV per table (`macapt:csv:<table>`).
- `<input>_macapt_export.zip`: the source files mac_apt exported (plists, databases, ...)
  with `Exported_Files_Log.db`, which maps them to their paths in the image.
- `<input>_macapt_timeline.jsonl`: every dated row of every table as Timesketch JSONL, in
  UTC: `message`, `datetime`, `timestamp`, `timestamp_desc` (the date columns), `data_type`
  (`macapt:<table>`), `hostname` (the Mac's computer name), the table's columns, and
  `@timestamp` so the same file works in Kibana through the Elasticsearch worker. A row with
  several dates has an event per distinct time. With the file system timeline,
  `macapt:fs:entry` events have the path, `[MACB]` letters, inode, mode, uid, gid and size.
  As Elasticsearch bulk NDJSON it is split in 50 MB parts with `index` actions for
  `macapt-<input>`.
- `<input>_mac_apt.log`: mac_apt's output.
- A task report with the macOS version, computer name, serial number, run time, the
  tables with data and the plugins that failed.

mac_apt exits with 0 when it finds no macOS volume or can't decrypt one; the worker reads
its messages and fails the task with the reason.

## Deploy

Add the worker to the OpenRelik `docker-compose.yml`:

```yaml
  openrelik-worker-macapt:
    container_name: openrelik-worker-macapt
    image: ghcr.io/guzzy711/openrelik-worker-macapt:latest
    restart: always
    environment:
      - REDIS_URL=redis://openrelik-redis:6379
    volumes:
      - ./data:/usr/share/openrelik/data
    command: "celery --app=src.app worker --task-events --concurrency=1 --loglevel=INFO -Q openrelik-worker-macapt"
```

Then `docker compose up -d openrelik-worker-macapt`. To build the image yourself:
`docker build -t openrelik-worker-macapt .`

After changing `MACAPT_VERSION` in the Dockerfile, update `PLUGINS` in `src/macapt.py`
from `mac_apt.py -h` of that release.

## Test

```bash
uv sync --group test
uv run pytest -s --cov=.
```

## License

Apache 2.0, see [LICENSE](LICENSE). mac_apt is MIT licensed.
