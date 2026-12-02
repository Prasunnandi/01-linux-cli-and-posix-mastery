"""
Day 87: Red Hat RPM Binary Header Packager, EVR Comparator & Scriptlet Simulator
=================================================================================
Pure Python standard-library implementation of Red Hat RPM package internals:
1. Authentic Big-Endian RPM v4 binary serializer (96-byte Lead + 16-byte Intro + Tag Index).
2. Exact rpmvercmp & EVR (Epoch:Version-Release) ordering (~, ^, numeric > alpha).
3. RPM Upgrade Scriptlet Execution Order simulator modeling New v2 vs Old v1 $1 trap.
4. %config vs %config(noreplace) (.rpmsave vs .rpmnew) conflict resolver.
5. Automated verification test suite with strict assertions.
"""

from dataclasses import dataclass
from enum import Enum
import hashlib
import struct
from typing import Dict, List, Optional, Tuple


RPMLEAD_MAGIC = b"\xED\xAB\xEE\xDB"
RPMHDR_MAGIC = b"\x8E\xAD\xE8"

RPMTAG_NAME = 1000
RPMTAG_VERSION = 1001
RPMTAG_RELEASE = 1002
RPMTAG_EPOCH = 1003

RPMTYPE_INT32 = 4
RPMTYPE_STRING = 6


@dataclass
class RPMHeaderTag:
    tag: int
    dtype: int
    value: object


class RPMBinaryBuilder:
    """Serializes and unpacks Big-Endian RPM Lead + Header Intro + Metadata Tags."""

    @staticmethod
    def build_rpm_prefix(name: str, version: str, release: str, epoch: int = 0) -> bytes:
        nvr = f"{name}-{version}-{release}".encode("ascii")[:65]
        nvr_padded = nvr + b"\x00" * (66 - len(nvr))
        # 96-byte Lead (Big-Endian: '!')
        lead = struct.pack(
            "!4sBBHH66sHH16s",
            RPMLEAD_MAGIC, 3, 0,
            0,      # Binary RPM
            1,      # x86_64
            nvr_padded,
            1,      # Linux
            5,      # RPMSIG_HEADERSIG
            b"\x00" * 16,
        )
        assert len(lead) == 96

        tags = [
            RPMHeaderTag(RPMTAG_NAME, RPMTYPE_STRING, name),
            RPMHeaderTag(RPMTAG_VERSION, RPMTYPE_STRING, version),
            RPMHeaderTag(RPMTAG_RELEASE, RPMTYPE_STRING, release),
            RPMHeaderTag(RPMTAG_EPOCH, RPMTYPE_INT32, epoch),
        ]

        data_store = bytearray()
        index_bytes = bytearray()

        for t in tags:
            if t.dtype == RPMTYPE_INT32 and (len(data_store) % 4) != 0:
                data_store.extend(b"\x00" * (4 - (len(data_store) % 4)))

            offset = len(data_store)
            if t.dtype == RPMTYPE_STRING:
                encoded = str(t.value).encode("utf-8") + b"\x00"
                data_store.extend(encoded)
                count = 1
            elif t.dtype == RPMTYPE_INT32:
                data_store.extend(struct.pack("!I", int(t.value)))
                count = 1
            else:
                raise ValueError(f"Unsupported type {t.dtype}")

            index_bytes.extend(struct.pack("!IIII", t.tag, t.dtype, offset, count))

        intro = struct.pack("!3sBIII", RPMHDR_MAGIC, 1, 0, len(tags), len(data_store))
        return lead + intro + bytes(index_bytes) + bytes(data_store)

    @staticmethod
    def parse_rpm_prefix(raw: bytes) -> Dict[str, object]:
        if len(raw) < 112:
            raise ValueError("Truncated RPM binary")
        magic, maj, minv, rtype, arch, nvr_raw, osnum, sigtype, _ = struct.unpack("!4sBBHH66sHH16s", raw[:96])
        if magic != RPMLEAD_MAGIC:
            raise ValueError("Invalid RPM Lead magic")

        hmagic, hver, _, nindex, hsize = struct.unpack("!3sBIII", raw[96:112])
        if hmagic != RPMHDR_MAGIC:
            raise ValueError("Invalid RPM Header magic")

        idx_start = 112
        store_start = idx_start + nindex * 16
        data_store = raw[store_start:store_start + hsize]

        parsed_tags: Dict[int, object] = {}
        for i in range(nindex):
            pos = idx_start + i * 16
            tag, dtype, offset, count = struct.unpack("!IIII", raw[pos:pos + 16])
            if dtype == RPMTYPE_STRING:
                end = data_store.index(b"\x00", offset)
                parsed_tags[tag] = data_store[offset:end].decode("utf-8")
            elif dtype == RPMTYPE_INT32:
                parsed_tags[tag] = struct.unpack("!I", data_store[offset:offset + 4])[0]

        return {
            "lead_nvr": nvr_raw.split(b"\x00", 1)[0].decode("ascii"),
            "name": parsed_tags.get(RPMTAG_NAME),
            "version": parsed_tags.get(RPMTAG_VERSION),
            "release": parsed_tags.get(RPMTAG_RELEASE),
            "epoch": parsed_tags.get(RPMTAG_EPOCH),
        }


def rpmvercmp(a: str, b: str) -> int:
    """
    Exact Python implementation of librpm's rpmvercmp():
    - '~' sorts before everything (< empty)
    - '^' sorts after base release yet before next alphanumeric
    - Numeric runs strictly beat alphabetic runs ('1' > 'a')
    """
    if a == b:
        return 0

    def split_tokens(s: str) -> List[str]:
        tokens: List[str] = []
        i = 0
        while i < len(s):
            if s[i] in ("~", "^"):
                tokens.append(s[i])
                i += 1
            elif not s[i].isalnum():
                i += 1
            elif s[i].isdigit():
                j = i
                while j < len(s) and s[j].isdigit():
                    j += 1
                tokens.append(s[i:j])
                i = j
            else:
                j = i
                while j < len(s) and s[j].isalpha():
                    j += 1
                tokens.append(s[i:j])
                i = j
        return tokens

    ta = split_tokens(a)
    tb = split_tokens(b)

    for idx in range(max(len(ta), len(tb))):
        xa = ta[idx] if idx < len(ta) else ""
        xb = tb[idx] if idx < len(tb) else ""

        if xa == xb:
            continue
        if xa == "~":
            return -1
        if xb == "~":
            return 1
        if xa == "^":
            return 1 if xb == "" else -1
        if xb == "^":
            return -1 if xa == "" else 1
        if xa == "":
            return -1
        if xb == "":
            return 1

        if xa.isdigit() and xb.isdigit():
            ia, ib = int(xa), int(xb)
            if ia != ib:
                return -1 if ia < ib else 1
        elif xa.isdigit() and not xb.isdigit():
            return 1
        elif not xa.isdigit() and xb.isdigit():
            return -1
        else:
            return -1 if xa < xb else 1

    return 0


def compare_evr(evr1: Tuple[int, str, str], evr2: Tuple[int, str, str]) -> int:
    e1, v1, r1 = evr1
    e2, v2, r2 = evr2
    if e1 != e2:
        return -1 if e1 < e2 else 1
    cv = rpmvercmp(v1, v2)
    if cv != 0:
        return cv
    return rpmvercmp(r1, r2)


class ConfigPolicyResult(Enum):
    OVERWRITE_CLEAN = "OVERWRITE_CLEAN"
    KEEP_DISK_WRITE_RPMNEW = "KEEP_DISK_WRITE_RPMNEW"
    OVERWRITE_BACKUP_RPMSAVE = "OVERWRITE_BACKUP_RPMSAVE"


def resolve_rpm_config(
    orig_bytes: bytes, disk_bytes: bytes, new_bytes: bytes, noreplace: bool
) -> ConfigPolicyResult:
    """Models %config vs %config(noreplace) behavior on upgraded configuration files."""
    h_orig = hashlib.sha256(orig_bytes).hexdigest()
    h_disk = hashlib.sha256(disk_bytes).hexdigest()
    h_new = hashlib.sha256(new_bytes).hexdigest()

    if h_disk == h_orig or h_disk == h_new:
        return ConfigPolicyResult.OVERWRITE_CLEAN
    if noreplace:
        return ConfigPolicyResult.KEEP_DISK_WRITE_RPMNEW
    return ConfigPolicyResult.OVERWRITE_BACKUP_RPMSAVE


@dataclass
class RPMScriptHooks:
    """Records exact RPM scriptlet execution order + $1 argument values."""
    name: str
    version: str
    is_buggy_unconditional_preun: bool = False


class RPMTransactionSimulator:
    """Demonstrates New v2 install + Old v1 post-upgrade cleanup ordering and $1 trap."""

    def upgrade(self, old_pkg: Optional[RPMScriptHooks], new_pkg: RPMScriptHooks) -> Tuple[List[str], bool]:
        trace: List[str] = []
        service_active = True

        new_arg = 2 if old_pkg else 1

        trace.append(f"New({new_pkg.version}) %pre $1={new_arg}")
        trace.append(f"Unpack New({new_pkg.version}) CPIO payload")
        trace.append(f"New({new_pkg.version}) %post $1={new_arg} -> service started")
        service_active = True

        if old_pkg:
            old_arg = 1
            trace.append(f"Old({old_pkg.version}) %preun $1={old_arg}")
            if old_pkg.is_buggy_unconditional_preun:
                service_active = False
                trace.append("  [BUG] Unconditional %preun ran 'systemctl stop' -> Service DEAD!")
            trace.append(f"Delete obsolete files from Old({old_pkg.version})")
            trace.append(f"Old({old_pkg.version}) %postun $1={old_arg}")

        return trace, service_active


def main() -> None:
    """Automated test suite covering RPM binary header, EVR/rpmvercmp, config, and $1 upgrade trap."""
    print("=== Testing Big-Endian RPM Binary Lead + Header Tag Builder ===")
    raw_rpm = RPMBinaryBuilder.build_rpm_prefix("payments-proxy", "2.1.0", "1.el9", epoch=2)
    meta = RPMBinaryBuilder.parse_rpm_prefix(raw_rpm)
    assert meta["lead_nvr"] == "payments-proxy-2.1.0-1.el9"
    assert meta["name"] == "payments-proxy"
    assert meta["version"] == "2.1.0"
    assert meta["release"] == "1.el9"
    assert meta["epoch"] == 2
    print("  [PASS] 96-byte Lead + Big-Endian Tag Index serialized and parsed cleanly.")

    print("\n=== Testing rpmvercmp & EVR Precedence (~, ^, Numeric > Alpha) ===")
    assert compare_evr((0, "2.1.0~rc1", "1"), (0, "2.1.0", "1")) < 0
    assert compare_evr((0, "2.1.0", "1"), (0, "2.1.0^git1", "1")) < 0
    assert compare_evr((0, "2.1.0^git1", "1"), (0, "2.1.0.1", "1")) < 0
    assert rpmvercmp("1.0.1", "1.0.a") > 0, "Digits strictly beat alpha in rpmvercmp"
    assert compare_evr((1, "1.0", "1"), (0, "99.0", "5")) > 0, "Epoch 1 beats Epoch 0"
    print("  [PASS] ~, ^, numeric-over-alpha, and Epoch comparisons verified.")

    print("\n=== Testing %config vs %config(noreplace) Behavior ===")
    orig = b"port=8080\n"
    edited = b"port=9443\n"
    upstream_v2 = b"port=8080\ntls=true\n"
    assert resolve_rpm_config(orig, edited, upstream_v2, noreplace=True) == ConfigPolicyResult.KEEP_DISK_WRITE_RPMNEW
    assert resolve_rpm_config(orig, edited, upstream_v2, noreplace=False) == ConfigPolicyResult.OVERWRITE_BACKUP_RPMSAVE
    assert resolve_rpm_config(orig, orig, upstream_v2, noreplace=True) == ConfigPolicyResult.OVERWRITE_CLEAN
    print("  [PASS] .rpmnew vs .rpmsave protection verified.")

    print("\n=== Testing RPM Upgrade Scriptlet Execution Order ($1 == 2 vs $1 == 1) ===")
    sim = RPMTransactionSimulator()
    buggy_v1 = RPMScriptHooks("payments-proxy", "2.0.0", is_buggy_unconditional_preun=True)
    safe_v1 = RPMScriptHooks("payments-proxy", "2.0.0", is_buggy_unconditional_preun=False)
    v2 = RPMScriptHooks("payments-proxy", "2.1.0")

    trace_bug, active_bug = sim.upgrade(buggy_v1, v2)
    assert active_bug is False, "Unconditional v1 %preun kills newly started v2 service!"

    trace_safe, active_safe = sim.upgrade(safe_v1, v2)
    assert active_safe is True
    assert "New(2.1.0) %post $1=2" in trace_safe[2]
    assert "Old(2.0.0) %preun $1=1" in trace_safe[3]
    print("  [PASS] Simulated New %post ($1=2) followed by Old %preun ($1=1) verified.")

    print("\nALL DAY 87 REDHAT RPM PACKAGING TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
