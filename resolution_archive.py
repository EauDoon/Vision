"""Offline, deterministic ZIP32 transport for the six files behind a verified sender resolution."""
import hashlib
from io import BytesIO
import re
from struct import Struct
from zipfile import ZIP_STORED, ZipFile, ZipInfo
from zlib import crc32

from decision_record import MAX_DECISION_BYTES
from followup_reconciliation import reconcile
from followup_resolution import MAX_RESOLUTION_BYTES, verify_resolution
from handoff_packet import MAX_HANDOFF_BYTES, _bounded_read, _checksum, _parse, inspect_packet
from reviewer_response import MAX_RESPONSE_BYTES
from store import encode

SCHEMA = "vision/resolution-archive@1"
ROLE_NAMES = ("handoff.json", "left.json", "right.json", "decision.json", "reply.json", "final.json")
MANIFEST = "manifest.json"
NAMES = (*ROLE_NAMES, MANIFEST)
LIMITS = {
    "handoff.json": MAX_HANDOFF_BYTES,
    "left.json": MAX_RESPONSE_BYTES,
    "right.json": MAX_RESPONSE_BYTES,
    "decision.json": MAX_DECISION_BYTES,
    "reply.json": MAX_RESPONSE_BYTES,
    "final.json": MAX_RESOLUTION_BYTES,
    MANIFEST: 4096,
}
# ZIP32 APPNOTE fixed fields. Only STORED records with known sizes and names are permitted.
_LOCAL = Struct("<4s5H3I2H")
_CENTRAL = Struct("<4s6H3I5H2I")
_END = Struct("<4s4H2IH")
_DIRECTORY_SIZE = sum(_CENTRAL.size + len(name) for name in NAMES)
_ZIP_OVERHEAD = sum(_LOCAL.size + len(name) for name in NAMES) + _DIRECTORY_SIZE + _END.size
MAX_ARCHIVE_BYTES = sum(LIMITS.values()) + _ZIP_OVERHEAD
_DOS_DATE = 33  # 1980-01-01
_ATTRIBUTE = 0x20  # DOS archive flag; no filesystem ownership, permissions, or timestamps.


def read_archive(path):
    return _bounded_read(path, MAX_ARCHIVE_BYTES, "Resolution archive")


def _check_pin(pin):
    if pin is None:
        return None
    if type(pin) is not str or not re.fullmatch(r"[0-9A-Fa-f]{64}", pin):
        raise ValueError("Expected resolution digest must be a 64-digit hexadecimal SHA-256.")
    return pin.lower()


def _json(raw, name, limit):
    try:
        return _parse(raw, max_items=limit)
    except ValueError as exc:
        raise ValueError(f"Invalid {name}: {exc}") from exc


def _verify_chain(members, expected):
    # These in-memory snapshots are exactly the byte strings hashed in the manifest and restored to disk.
    # Parsing budgets match read_checked, read_response, read_decision, and read_resolution respectively.
    envelope = _json(members["handoff.json"], "handoff.json", 320)
    checked = (envelope, *inspect_packet(envelope))
    left = _json(members["left.json"], "left.json", 256)
    right = _json(members["right.json"], "right.json", 256)
    decision = _json(members["decision.json"], "decision.json", 512)
    reply = _json(members["reply.json"], "reply.json", 256)
    rebuilt = reconcile(checked, left, right, decision, reply)
    final = _json(members["final.json"], "final.json", 320)
    report = verify_resolution(rebuilt, final)
    checksum = report["source"]["resolution_sha256"]
    if expected is not None and checksum != expected:
        raise ValueError("Verified resolution differs from the expected resolution SHA-256.")
    return checksum, rebuilt, final


def _manifest(members, checksum):
    return dict(schema=SCHEMA, resolution_sha256=checksum, files=[
        dict(name=name, size=len(members[name]), sha256=hashlib.sha256(members[name]).hexdigest())
        for name in ROLE_NAMES
    ])


def pack(paths, expected_resolution=None):
    """Read each fixed role once, verify the complete chain and bundle those unchanged bytes."""
    pin = _check_pin(expected_resolution)
    if not hasattr(paths, "keys") or set(paths.keys()) != set(ROLE_NAMES):
        raise ValueError("Supply exactly the six named resolution archive roles.")
    members = {name: _bounded_read(paths[name], LIMITS[name], name) for name in ROLE_NAMES}
    return _pack_verified(members, pin)


def repack_final(archive_bytes, final_bytes, expected_resolution):
    """Keep five inputs byte-exact and bind a replacement snapshot to those inputs."""
    members, _ = unpack(archive_bytes)
    if not 1 <= len(final_bytes) <= LIMITS["final.json"]:
        raise ValueError("Corrected resolution exceeds the supported file size.")
    members["final.json"] = final_bytes
    return _pack_verified(members, _check_pin(expected_resolution))


def _pack_verified(members, pin):
    checksum, _, _ = _verify_chain(members, pin)
    manifest = _manifest(members, checksum)
    members[MANIFEST] = (encode(manifest) + "\n").encode("utf-8")
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_STORED, allowZip64=False) as archive:
        for name in NAMES:
            info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 0
            info.create_version = info.extract_version = 20
            info.external_attr = _ATTRIBUTE
            archive.writestr(info, members[name])
    return output.getvalue(), manifest


def _members(raw):
    """Read seven bounded stored records; never load an archive-supplied central directory into a ZIP parser."""
    if type(raw) is not bytes or not _ZIP_OVERHEAD <= len(raw) <= MAX_ARCHIVE_BYTES:
        raise ValueError("Resolution archive length is outside the supported bounds.")
    view = memoryview(raw)
    data_end = len(raw) - _DIRECTORY_SIZE - _END.size
    cursor = 0
    directory = bytearray()
    members = {}
    for name in NAMES:
        filename = name.encode("ascii")
        start = cursor
        if cursor + _LOCAL.size + len(filename) > data_end:
            raise ValueError("Missing or truncated archive member.")
        header = _LOCAL.unpack_from(raw, cursor)
        checksum, stored, size, name_size, extra_size = header[6:]
        if (header[:6] != (b"PK\x03\x04", 20, 0, ZIP_STORED, 0, _DOS_DATE)
                or name_size != len(filename) or extra_size != 0 or stored != size or not 1 <= size <= LIMITS[name]):
            raise ValueError(f"Unsupported header or size for {name}.")
        cursor += _LOCAL.size
        if view[cursor:cursor+name_size] != filename:
            raise ValueError(f"Expected archive member {name} in its fixed position.")
        cursor += name_size
        if cursor + size > data_end:
            raise ValueError(f"Truncated archive data for {name}.")
        member = view[cursor:cursor+size]
        if crc32(member) != checksum:
            raise ValueError(f"ZIP CRC mismatch for {name}.")
        members[name] = member
        cursor += size
        directory.extend(_CENTRAL.pack(b"PK\x01\x02", 20, 20, 0, ZIP_STORED, 0, _DOS_DATE,
                                       checksum, size, size, name_size, 0, 0, 0, 0, _ATTRIBUTE, start))
        directory.extend(filename)
    if cursor != data_end:
        raise ValueError("Unexpected bytes or additional members before the ZIP directory.")
    end = _END.pack(b"PK\x05\x06", 0, 0, len(NAMES), len(NAMES), len(directory), cursor, 0)
    if view[cursor:] != directory + end:
        raise ValueError("Archive directory or end record disagrees with its fixed member layout.")
    return {name: bytes(member) for name, member in members.items()}


def unpack_verified(archive_bytes, expected_resolution=None):
    """Recover exact members, manifest, and the independently verified reconciliation and final resolution."""
    pin = _check_pin(expected_resolution)
    members = _members(archive_bytes)
    manifest = _json(members.pop(MANIFEST), MANIFEST, 64)
    if type(manifest) is not dict:
        raise ValueError("Expected an archive manifest object.")
    claimed = _checksum(manifest.get("resolution_sha256"))
    expected_manifest = _manifest(members, claimed)
    # Compare JSON serializations to distinguish integer sizes from JSON booleans or floats.
    if encode(manifest) != encode(expected_manifest):
        raise ValueError("Manifest does not match the six named files and their exact raw bytes.")
    checksum, rebuilt, final = _verify_chain(members, pin)
    if checksum != claimed:
        raise ValueError("Manifest resolution SHA-256 disagrees with the verified final record.")
    return members, manifest, rebuilt, final


def unpack(archive_bytes, expected_resolution=None):
    """Verify ZIP structure, raw lengths and SHA-256s, then replay the original offline resolution checks."""
    members, manifest, _, _ = unpack_verified(archive_bytes, expected_resolution)
    return members, manifest
