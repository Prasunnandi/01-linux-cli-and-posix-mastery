"""
Day 93: Linux Kernel /proc/sys Hardening Auditor & Precedence Resolver
======================================================================
Pure Python standard-library security auditor for /etc/sysctl.d/ hardening:
1. Parses multi-file /etc/sysctl.d/*.conf directories in strict alphabetical load order.
2. Enforces kernel `max(conf.all.rp_filter, conf.<iface>.rp_filter)` semantics cleanly.
3. Evaluates CIS/Production hardening baselines (kptr_restrict, dmesg_restrict, mmap_min_addr, ASLR, etc.).
4. Models sticky-directory (/tmp) cross-UID symlink attack guard (`fs.protected_symlinks`).
5. Verifies asymmetric BGP multi-homed routing vs rp_filter=1/2 packet drop behavior.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple


class ComplianceStatus(Enum):
    HARDENED = "HARDENED"
    WARNING = "WARNING"
    VULNERABLE = "VULNERABLE"


@dataclass
class HardeningRule:
    key: str
    min_safe: Optional[int] = None
    exact_safe: Optional[int] = None
    max_safe: Optional[int] = None
    threat_mitigated: str = ""

    def evaluate(self, actual: Optional[int]) -> ComplianceStatus:
        if actual is None:
            return ComplianceStatus.VULNERABLE
        if self.exact_safe is not None and actual != self.exact_safe:
            return ComplianceStatus.VULNERABLE
        if self.min_safe is not None and actual < self.min_safe:
            return ComplianceStatus.VULNERABLE
        if self.max_safe is not None and actual > self.max_safe:
            return ComplianceStatus.VULNERABLE
        return ComplianceStatus.HARDENED


class SysctlConfigMerger:
    """Simulates systemd-sysctl lexicographic merge across /etc/sysctl.d/*.conf."""

    @staticmethod
    def merge_configs(files: Dict[str, str]) -> Dict[str, int]:
        """Merges filenames sorted strictly ASCII lexicographically (10-* before 99-*)."""
        effective: Dict[str, int] = {}
        for fname in sorted(files.keys()):
            for raw_line in files[fname].splitlines():
                line = raw_line.split("#", 1)[0].strip()
                if not line or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                effective[k.strip()] = int(v.strip())
        return effective

    @staticmethod
    def effective_rp_filter(sysctl_map: Dict[str, int], iface: str) -> int:
        """Linux kernel enforces max(conf.all.rp_filter, conf.<iface>.rp_filter) for IPv4!"""
        val_all = sysctl_map.get("net.ipv4.conf.all.rp_filter", 0)
        val_if = sysctl_map.get(f"net.ipv4.conf.{iface}.rp_filter", 0)
        return max(val_all, val_if)


def check_sticky_tmp_symlink(
    fs_protected_symlinks: int,
    parent_sticky_bit: bool,
    parent_uid: int,
    symlink_owner_uid: int,
    caller_fsuid: int,
) -> bool:
    """Models Linux fs/namei.c may_follow_link() check preventing /tmp TOCTOU root escalations."""
    if fs_protected_symlinks == 0:
        return True
    if parent_sticky_bit and caller_fsuid != symlink_owner_uid and parent_uid != symlink_owner_uid:
        return False  # -EACCES blocked!
    return True


def check_rp_filter_ingress(
    effective_rp_mode: int,
    ingress_iface: str,
    best_fib_reverse_iface: Optional[str],
) -> bool:
    """Evaluates Strict (1) vs Loose (2) Reverse Path Filtering on multi-homed nodes."""
    if effective_rp_mode == 0:
        return True
    if best_fib_reverse_iface is None:
        return False  # Unreachable source -> Martian drop!
    if effective_rp_mode == 1:
        # Strict mode requires best reverse path to egress EXACT same interface!
        return ingress_iface == best_fib_reverse_iface
    if effective_rp_mode == 2:
        # Loose mode permits asymmetric paths as long as ANY non-lo route exists!
        return best_fib_reverse_iface != "lo"
    return False


def audit_kernel_baseline(sysctl_map: Dict[str, int]) -> Dict[str, ComplianceStatus]:
    rules = [
        HardeningRule("kernel.kptr_restrict", min_safe=1, threat_mitigated="KASLR Pointer Leak"),
        HardeningRule("kernel.dmesg_restrict", exact_safe=1, threat_mitigated="Kernel Ring Buffer Leak"),
        HardeningRule("kernel.randomize_va_space", exact_safe=2, threat_mitigated="Full User ASLR"),
        HardeningRule("kernel.unprivileged_bpf_disabled", min_safe=1, threat_mitigated="Unprivileged eBPF JIT Bugs"),
        HardeningRule("vm.mmap_min_addr", min_safe=65536, threat_mitigated="NULL-Page Dereference Exploit"),
        HardeningRule("fs.protected_symlinks", exact_safe=1, threat_mitigated="/tmp Sticky Symlink Race"),
        HardeningRule("fs.suid_dumpable", exact_safe=0, threat_mitigated="Setuid Secret Core Dump"),
        HardeningRule("net.ipv4.tcp_rfc1337", exact_safe=1, threat_mitigated="TIME-WAIT Assassination"),
        HardeningRule("net.ipv4.conf.all.accept_redirects", exact_safe=0, threat_mitigated="MITM ICMP Redirect"),
    ]
    return {r.key: r.evaluate(sysctl_map.get(r.key)) for r in rules}


def main() -> None:
    """Automated test suite covering sysctl precedence, ASLR/NULL guards, /tmp race & rp_filter."""
    print("=== Testing systemd-sysctl Alphabetical Merge & Override Precedence ===")
    files = {
        "99-prod.conf": "net.ipv4.ip_forward = 1\nkernel.kptr_restrict = 2\n",
        "10-base.conf": "net.ipv4.ip_forward = 0\nkernel.kptr_restrict = 0\n",
        "50-net.conf":  "net.ipv4.conf.all.rp_filter = 1\nnet.ipv4.conf.eth0.rp_filter = 2\n",
    }
    merged = SysctlConfigMerger.merge_configs(files)
    # 99-prod.conf MUST override 10-base.conf!
    assert merged["net.ipv4.ip_forward"] == 1
    assert merged["kernel.kptr_restrict"] == 2
    # Kernel max(all=1, eth0=2) = 2 (Loose) vs if all=2 and eth0=1 -> max=2!
    # Wait: if all=1 and eth0=0 -> max(1, 0) = 1 (Strict forces eth0 back to 1!)
    assert SysctlConfigMerger.effective_rp_filter({"net.ipv4.conf.all.rp_filter": 1, "net.ipv4.conf.eth0.rp_filter": 0}, "eth0") == 1
    print("  [PASS] Alphabetical sysctl load precedence & kernel max(all, iface) verified.")

    print("\n=== Testing Asymmetric BGP Traffic Drop Under Strict vs Loose rp_filter ===")
    # Packet arrives on eth0 from client whose best BGP exit points out eth1!
    assert check_rp_filter_ingress(1, "eth0", "eth1") is False, "Strict rp_filter=1 drops valid asymmetric BGP traffic!"
    assert check_rp_filter_ingress(2, "eth0", "eth1") is True,  "Loose rp_filter=2 allows asymmetric BGP traffic cleanly!"
    assert check_rp_filter_ingress(2, "eth0", None) is False,    "Loose rp_filter=2 still blocks true martian unroutable spoofs!"
    print("  [PASS] Asymmetric BGP rp_filter=1 blackout vs rp_filter=2 loose rescue verified.")

    print("\n=== Testing Sticky /tmp Symlink Escalation Defense ===")
    # Root (uid=0) runs cleanup over /tmp (sticky=True, owner=0) hitting attacker (uid=1000) symlink!
    assert check_sticky_tmp_symlink(0, True, 0, 1000, 0) is True   # Legacy vulnerable kernel allows!
    assert check_sticky_tmp_symlink(1, True, 0, 1000, 0) is False  # Hardened blocks -EACCES!
    assert check_sticky_tmp_symlink(1, True, 0, 0, 0) is True      # Same owner allowed cleanly
    print("  [PASS] fs.protected_symlinks=1 blocked cross-UID sticky /tmp race.")

    print("\n=== Testing Full Kernel Security Baseline Auditor ===")
    hardened_conf = {
        "kernel.kptr_restrict": 2,
        "kernel.dmesg_restrict": 1,
        "kernel.randomize_va_space": 2,
        "kernel.unprivileged_bpf_disabled": 1,
        "vm.mmap_min_addr": 65536,
        "fs.protected_symlinks": 1,
        "fs.suid_dumpable": 0,
        "net.ipv4.tcp_rfc1337": 1,
        "net.ipv4.conf.all.accept_redirects": 0,
    }
    report = audit_kernel_baseline(hardened_conf)
    assert all(st == ComplianceStatus.HARDENED for st in report.values())

    # Break two parameters -> auditor flags exact failures
    hardened_conf["vm.mmap_min_addr"] = 0
    hardened_conf["net.ipv4.tcp_rfc1337"] = 0
    report_bad = audit_kernel_baseline(hardened_conf)
    assert report_bad["vm.mmap_min_addr"] == ComplianceStatus.VULNERABLE
    assert report_bad["net.ipv4.tcp_rfc1337"] == ComplianceStatus.VULNERABLE
    print("  [PASS] Full 9-rule CIS kernel hardening audit verified cleanly.")

    print("\nALL DAY 93 KERNEL HARDENING & SYSCTL TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
