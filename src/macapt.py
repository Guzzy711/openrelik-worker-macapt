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
"""mac_apt inputs, plugins and command line."""

import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

MACAPT_DIR = os.environ.get("MACAPT_DIR", "/mac_apt")
MACAPT_PYTHON = os.environ.get("MACAPT_PYTHON", "/mac_apt/.venv/bin/python")
MACAPT_VERSION = os.environ.get("MACAPT_VERSION", "v.1.39.0").lstrip("v.")

# The plugins of mac_apt 1.39.0 (mac_apt.py -h).
PLUGINS = [
    "AKD", "APPLIST", "ARD", "ASL", "AUTOSTART", "BASICINFO", "BIOME", "BLUETOOTH",
    "CALCULATOR", "CALLHISTORY", "CFURLCACHE", "CHROMIUM", "CRASHREPORTER",
    "DOCKITEMS", "DOCUMENTREVISIONS", "DOMAINS", "FACETIME", "FILESHARING",
    "FIREFOX", "FSEVENTS", "ICLOUD", "IDEVICEBACKUPS", "IDEVICEINFO", "IMESSAGE",
    "INETACCOUNTS", "INSTALLHISTORY", "KEYCHAINS", "LAUNCHPAD", "LESSHST",
    "MSOFFICE", "MSRDC", "NETUSAGE", "NETWORKING", "NOTES", "NOTIFICATIONS",
    "PRINTJOBS", "QUARANTINE", "QUICKLOOK", "RECENTITEMS", "SAFARI",
    "SAFARICOOKIES", "SAVEDSTATE", "SCREENSHARING", "SCREENTIME", "SIRI",
    "SPOTLIGHT", "SPOTLIGHTSHORTCUTS", "SUDOLASTRUN", "TCC", "TERMINALSTATE",
    "TERMSESSIONS", "TRASH", "UNIFIEDLOGEXPORT", "USERS", "UTMPX", "WIFI",
    "WIFI_INTELLIGENCE", "XPROTECT",
]
FAST = "FAST"
ALL = "ALL"
# What FAST leaves out: slow, or large exports.
FAST_EXCLUDED = ["IDEVICEBACKUPS", "SPOTLIGHT", "UNIFIEDLOGEXPORT"]

INPUT_AUTO = "auto"
INPUT_DMG = "DMG"
INPUT_E01 = "E01"
INPUT_DD = "DD"
INPUT_VMDK = "VMDK"
INPUT_AFF4 = "AFF4"
INPUT_SPARSE = "SPARSE"
INPUT_UAC = "UAC"
INPUT_VR = "VR"
INPUT_AXIOMZIP = "AXIOMZIP"
INPUT_TYPES = [
    INPUT_AUTO, INPUT_DMG, INPUT_E01, INPUT_DD, INPUT_VMDK, INPUT_AFF4,
    INPUT_SPARSE, INPUT_UAC, INPUT_VR, INPUT_AXIOMZIP,
]
INPUT_LABELS = {
    INPUT_DMG: "Apple disk image",
    INPUT_E01: "EnCase image",
    INPUT_DD: "raw image",
    INPUT_VMDK: "VMware disk",
    INPUT_AFF4: "AFF4 image",
    INPUT_SPARSE: "sparse image",
    INPUT_UAC: "UAC collection",
    INPUT_VR: "Velociraptor collection",
    INPUT_AXIOMZIP: "AXIOM targeted collection",
}

IMAGE_EXTENSIONS = (
    ".dmg", ".e01", ".dd", ".raw", ".img", ".bin", ".001", ".vmdk", ".aff4",
    ".sparseimage", ".zip", ".tar", ".tar.gz", ".tgz",
)
# OpenRelik matches these with fnmatch, case-sensitive: both cases are listed.
COMPATIBLE_FILENAMES = sorted({
    f"*{case(ext)}"
    for ext in [*IMAGE_EXTENSIONS, ".e[0-9][0-9]", ".[0-9][0-9][0-9]"]
    for case in (str.lower, str.upper)
})

# Split images: name.E01, name.E02, ... and name.001, name.002, ...
SEGMENT = re.compile(r"^(?P<base>.+)\.(?P<number>[Ee]\d{2}|\d{3})$")
FIRST_SEGMENTS = ("e01", "001")

EWF_MAGIC = b"EVF\x09\x0d\x0a\xff\x00"
# mac_apt's messages. It exits with 0 after most of them, so they are how a failed run shows.
NO_MACOS = "Could not find a partition having a macOS installation"
NEEDS_PASSWORD = "user did not specify a password to decrypt it"
WRONG_PASSWORD = (
    "Did you enter the right password?",
    "Could not decrypt with credentials provided",
)
INPUT_ERRORS = ("Failed to load image", "Exiting ->")


@dataclass
class Input:
    kind: str  # an INPUT_* type, as mac_apt's input_type
    suffix: str  # the extension mac_apt needs on the file name
    notes: list = field(default_factory=list)


def _read(path: str, size: int, from_end: bool = False) -> bytes:
    with open(path, "rb") as handle:
        if from_end:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(handle.tell() - size, 0))
        return handle.read(size)


def _zip_kind(path: str, name: str) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (OSError, zipfile.BadZipFile) as error:
        raise RuntimeError(f"{name}: the zip is truncated or damaged ({error}).") from error
    root = {n.split("/")[0] for n in names}
    if "information.turtle" in root:
        return INPUT_AFF4
    if "client_info.json" in root:
        return INPUT_VR
    if "uac.log" in root or "[root]" in root:
        return INPUT_UAC
    clean = {n.lstrip("/") for n in names}
    if any(n.startswith(("System/Library/", "private/var/", "Users/")) for n in clean):
        return INPUT_AXIOMZIP
    raise RuntimeError(
        f"{name}: a zip that is not an AFF4 image, a UAC or Velociraptor collection or"
        " an AXIOM targeted collection. Set 'Input type' if it is one of them."
    )


def detect_input(path: str, name: str, input_type: str = INPUT_AUTO) -> Input:
    """mac_apt's input type for a file, from its content; input_type overrides it."""
    head = _read(path, 512)
    tail = _read(path, 512, from_end=True)
    if head[:8] == b"encrcdsa" or tail[-8:] == b"cdsaencr":
        raise RuntimeError(
            f"{name} is an encrypted DMG, which mac_apt can't read. Decrypt it on a Mac"
            " (hdiutil convert -format UDRO) and upload that."
        )
    if input_type and input_type != INPUT_AUTO:
        if input_type not in INPUT_TYPES:
            raise RuntimeError(f"Unknown input type: {input_type}")
        kind = input_type
    elif tail[:4] == b"koly":
        kind = INPUT_DMG
    elif head[:8] == EWF_MAGIC:
        kind = INPUT_E01
    elif head[:4] == b"KDMV" or head.startswith(b"# Disk DescriptorFile"):
        kind = INPUT_VMDK
    elif head[:4] == b"sprs":
        kind = INPUT_SPARSE
    elif head[:4] == b"PK\x03\x04":
        kind = _zip_kind(path, name)
    elif head[:2] == b"\x1f\x8b" or head[257:262] == b"ustar":
        kind = INPUT_UAC
    else:
        kind = INPUT_DD
    return Input(kind, _suffix(kind, head))


def _suffix(kind: str, head: bytes) -> str:
    if kind == INPUT_UAC:
        # mac_apt picks the UAC reader by the extension.
        if head[:4] == b"PK\x03\x04":
            return ".zip"
        return ".tar.gz" if head[:2] == b"\x1f\x8b" else ".tar"
    return {
        INPUT_DMG: ".dmg", INPUT_E01: ".E01", INPUT_VMDK: ".vmdk", INPUT_AFF4: ".aff4",
        INPUT_SPARSE: ".sparseimage", INPUT_VR: ".zip", INPUT_AXIOMZIP: ".zip",
    }.get(kind, "")


def segment(name: str) -> tuple[str, str] | None:
    """(base name, segment number) of a split image part, such as disk.E02."""
    match = SEGMENT.match(name)
    return (match["base"], match["number"].lower()) if match else None


def group_segments(input_files: list[dict]) -> list[tuple[dict, list[dict]]]:
    """Each input with the other parts of its split image (E02.., 002..).

    Parts without their first segment are an error: mac_apt opens a split image by
    its first part.
    """
    groups: dict[str, dict] = {}
    single = []
    for input_file in input_files:
        name = display_name(input_file)
        parts = segment(name)
        if not parts:
            single.append((input_file, []))
            continue
        base, number = parts
        key = f"{base.lower()}.{'e' if number[0] == 'e' else 'n'}"
        group = groups.setdefault(key, {"first": None, "rest": [], "base": base})
        if number in FIRST_SEGMENTS:
            group["first"] = input_file
        else:
            group["rest"].append(input_file)
    result = list(single)
    for group in groups.values():
        if group["first"] is None:
            names = ", ".join(display_name(f) for f in group["rest"])
            raise RuntimeError(
                f"Split image parts without the first part ({group['base']}.E01 or"
                f" .001): {names}"
            )
        rest = sorted(group["rest"], key=display_name)
        result.append((group["first"], rest))
    return result


def display_name(input_file: dict) -> str:
    return input_file.get("display_name") or os.path.basename(input_file["path"])


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._") or "image"


def stage(input_file: dict, parts: list[dict], source: Input, folder: Path) -> str:
    """Links the input (and its split parts) under names mac_apt can open; returns the path.

    OpenRelik keeps files under ids. mac_apt finds the parts of a split image by name,
    and the UAC reader by extension, so they get their display names back here.
    """
    folder.mkdir(parents=True, exist_ok=True)
    name = _safe(display_name(input_file))
    if source.suffix and not name.lower().endswith(source.suffix.lower()):
        if segment(name) is None:
            name += source.suffix
    first = folder / name
    os.symlink(os.path.abspath(input_file["path"]), first)
    for part in parts:
        os.symlink(os.path.abspath(part["path"]), folder / _safe(display_name(part)))
    return str(first)


def selected_plugins(plugins: list[str], excluded: list[str]) -> list[str]:
    """mac_apt's plugin arguments: the plugins (FAST when none), then NAME- to skip."""
    plugins = [p.upper() for p in plugins] or [FAST]
    excluded = [p.upper().rstrip("-") for p in excluded]
    unknown = sorted(set(plugins + excluded) - set(PLUGINS) - {FAST, ALL})
    if unknown:
        raise RuntimeError(f"Unknown mac_apt plugins: {', '.join(unknown)}")
    return list(dict.fromkeys(plugins)) + [f"{p}-" for p in dict.fromkeys(excluded)]


def command(
    input_type: str,
    input_path: str,
    output_dir: str,
    plugins: list[str],
    password_file: str | None = None,
    csv: bool = False,
    xlsx: bool = False,
) -> list[str]:
    cmd = [MACAPT_PYTHON, os.path.join(MACAPT_DIR, "mac_apt.py"), "-o", output_dir]
    if csv:
        cmd.append("-c")
    if xlsx:
        cmd.append("-x")
    if password_file:
        cmd += ["-pf", password_file]
    return cmd + [input_type, input_path, *plugins]


def write_password(password: str, path: Path) -> str:
    """The password in a file only this user can read, so it isn't on the command line."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(password)
    return str(path)

