"""
Day 91: Keepalived VRRPv3 High-Availability Cluster & Election Simulator
========================================================================
Pure Python standard-library implementation of RFC 5798 VRRPv3 clustering:
1. Binary VRRPv3 Header wire serializer + IPv4 Pseudo-Header 1's-complement checksum + TTL=255 guard.
2. Standardized Virtual MAC (00:00:5E:00:01:VRID) derivation and GARP cache table updater.
3. Priority-proportional Skew_Time and Master_Down_Timer failover race engine.
4. Keepalived vrrp_script weight deduction + nopreempt & priority=0 immediate shutdown yield.
5. Automated verification test suite covering split-brain multicast blockage & clean preemption.
"""

from dataclasses import dataclass, field
from enum import Enum
import ipaddress
import struct
from typing import Dict, List, Optional, Tuple


IPPROTO_VRRP = 112
VRRP_MULTICAST_V4 = "224.0.0.18"


class VRRPState(Enum):
    INIT = "INIT"
    BACKUP = "BACKUP"
    MASTER = "MASTER"


def compute_vmac(vrid: int) -> str:
    if not (1 <= vrid <= 255):
        raise ValueError(f"VRID must be 1..255, got {vrid}")
    return f"00:00:5e:00:01:{vrid:02x}"


def inet_checksum(data: bytes) -> int:
    if len(data) % 2 == 1:
        data += b"\x00"
    s = 0
    for i in range(0, len(data), 2):
        s += (data[i] << 8) + data[i + 1]
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


@dataclass
class VRRPv3Packet:
    """RFC 5798 VRRPv3 Advertisement Header + VIP payload."""
    vrid: int
    priority: int
    src_ip: str
    dst_ip: str
    vips: List[str]
    max_adver_cs: int = 100  # Centiseconds (100 cs = 1.0s)
    ip_ttl: int = 255

    def pack(self) -> bytes:
        ver_type = (3 << 4) | 1
        body_ips = b"".join(ipaddress.IPv4Address(ip).packed for ip in self.vips)
        pre = struct.pack("!BBBBHH", ver_type, self.vrid, self.priority, len(self.vips), self.max_adver_cs & 0x0FFF, 0) + body_ips
        pseudo = struct.pack(
            "!4s4sBBH",
            ipaddress.IPv4Address(self.src_ip).packed,
            ipaddress.IPv4Address(self.dst_ip).packed,
            0,
            IPPROTO_VRRP,
            len(pre),
        )
        csum = inet_checksum(pseudo + pre)
        return struct.pack("!BBBBHH", ver_type, self.vrid, self.priority, len(self.vips), self.max_adver_cs & 0x0FFF, csum) + body_ips

    @classmethod
    def unpack(cls, raw: bytes, src_ip: str, dst_ip: str, ip_ttl: int = 255) -> "VRRPv3Packet":
        if ip_ttl != 255:
            raise ValueError(f"RFC 5798 Security Drop: VRRP packet TTL={ip_ttl} != 255!")
        if len(raw) < 12:
            raise ValueError("Truncated VRRPv3 packet")
        ver_type, vrid, prio, cnt, adver_cs, csum = struct.unpack("!BBBBHH", raw[:8])
        if (ver_type >> 4) != 3:
            raise ValueError(f"Unsupported VRRP version {ver_type >> 4}")
        pseudo = struct.pack(
            "!4s4sBBH",
            ipaddress.IPv4Address(src_ip).packed,
            ipaddress.IPv4Address(dst_ip).packed,
            0,
            IPPROTO_VRRP,
            len(raw),
        )
        if inet_checksum(pseudo + raw) != 0:
            raise ValueError("Invalid VRRPv3 pseudo-header checksum")
        vips = [str(ipaddress.IPv4Address(raw[8 + i * 4:12 + i * 4])) for i in range(cnt)]
        return cls(vrid=vrid, priority=prio, src_ip=src_ip, dst_ip=dst_ip, vips=vips, max_adver_cs=adver_cs & 0x0FFF, ip_ttl=ip_ttl)


@dataclass
class KeepalivedNode:
    """Simulates a Keepalived VRRP speaker with health script weights and nopreempt."""
    node_id: str
    local_ip: str
    vrid: int
    base_priority: int
    vips: List[str]
    adver_sec: float = 1.0
    nopreempt: bool = False
    state: VRRPState = VRRPState.INIT
    script_healthy: bool = True
    script_penalty: int = 60
    master_down_elapsed: float = 0.0
    garp_frames_sent: int = 0
    owned_vips: List[str] = field(default_factory=list)

    @property
    def effective_priority(self) -> int:
        if not self.script_healthy:
            return max(1, self.base_priority - self.script_penalty)
        return self.base_priority

    @property
    def skew_time(self) -> float:
        return ((256 - self.effective_priority) * self.adver_sec) / 256.0

    @property
    def master_down_timer(self) -> float:
        return 3.0 * self.adver_sec + self.skew_time

    def start(self) -> None:
        if self.effective_priority == 255:
            self._become_master()
        else:
            self.state = VRRPState.BACKUP
            self.master_down_elapsed = 0.0

    def _become_master(self) -> None:
        self.state = VRRPState.MASTER
        self.owned_vips = list(self.vips)
        self.garp_frames_sent += 5  # Broadcast 5x GARP frames to flush ToR CAM + ARP

    def _yield_to_backup(self) -> None:
        self.state = VRRPState.BACKUP
        self.owned_vips = []
        self.master_down_elapsed = 0.0

    def emit_advertisement(self, release: bool = False) -> VRRPv3Packet:
        prio = 0 if release else self.effective_priority
        return VRRPv3Packet(
            vrid=self.vrid,
            priority=prio,
            src_ip=self.local_ip,
            dst_ip=VRRP_MULTICAST_V4,
            vips=list(self.vips),
            max_adver_cs=int(self.adver_sec * 100),
        )

    def receive_advertisement(self, pkt: VRRPv3Packet, arp_table: Dict[str, str]) -> None:
        if pkt.ip_ttl != 255:
            return  # Drop off-link spoofing strictly!
        my_prio = self.effective_priority

        if self.state == VRRPState.BACKUP:
            if pkt.priority == 0:
                # Master is gracefully stepping down -> fast promotion wait = Skew_Time!
                self.master_down_elapsed = max(self.master_down_elapsed, 3.0 * self.adver_sec)
            elif pkt.priority >= my_prio or (self.nopreempt and pkt.priority > 0):
                self.master_down_elapsed = 0.0  # Valid active Master resets timer
            # Otherwise if pkt.priority < my_prio and not nopreempt -> ignore inferior advert and let timer fire or preempt
        elif self.state == VRRPState.MASTER:
            peer_ip_int = int(ipaddress.IPv4Address(pkt.src_ip))
            my_ip_int = int(ipaddress.IPv4Address(self.local_ip))
            if pkt.priority > my_prio or (pkt.priority == my_prio and peer_ip_int > my_ip_int):
                self._yield_to_backup()
                for vip in pkt.vips:
                    arp_table[vip] = compute_vmac(pkt.vrid)

    def advance_time(self, dt: float, arp_table: Dict[str, str]) -> None:
        if self.state == VRRPState.BACKUP:
            self.master_down_elapsed += dt
            if self.master_down_elapsed >= self.master_down_timer:
                self._become_master()
                for vip in self.vips:
                    arp_table[vip] = compute_vmac(self.vrid)


def main() -> None:
    """Automated test suite covering VRRPv3 packet/TTL, Skew timers, script weight, & Split-Brain."""
    print("=== Testing VRRPv3 Packet Checksum, VMAC & TTL=255 Security Guard ===")
    pkt = VRRPv3Packet(vrid=51, priority=150, src_ip="10.0.0.11", dst_ip=VRRP_MULTICAST_V4, vips=["10.0.0.100"])
    wire = pkt.pack()
    assert len(wire) == 12
    assert compute_vmac(51) == "00:00:5e:00:01:33"

    decoded = VRRPv3Packet.unpack(wire, "10.0.0.11", VRRP_MULTICAST_V4, ip_ttl=255)
    assert decoded.vrid == 51 and decoded.priority == 150 and decoded.vips == ["10.0.0.100"]

    try:
        VRRPv3Packet.unpack(wire, "10.0.0.11", VRRP_MULTICAST_V4, ip_ttl=254)
        assert False, "TTL=254 off-link packet MUST be dropped!"
    except ValueError as e:
        assert "TTL=254 != 255" in str(e)
    print("  [PASS] VRRPv3 packet + pseudo-header checksum verified; TTL!=255 dropped.")

    print("\n=== Testing Skew_Time Desynchronized Election Across 2 Backups ===")
    arp_cache: Dict[str, str] = {}
    node1 = KeepalivedNode("LB-1", "10.0.0.11", vrid=51, base_priority=200, vips=["10.0.0.100"])
    node2 = KeepalivedNode("LB-2", "10.0.0.12", vrid=51, base_priority=150, vips=["10.0.0.100"])
    node3 = KeepalivedNode("LB-3", "10.0.0.13", vrid=51, base_priority=100, vips=["10.0.0.100"])

    # Backup timings: LB-2 (3.414s) < LB-3 (3.609s) -> LB-2 wakes FIRST cleanly!
    assert node2.master_down_timer < node3.master_down_timer
    node1._become_master()
    node2.start()
    node3.start()

    # Simulate LB-1 power loss! Advance 3.45s -> LB-2 promotes while LB-3 remains BACKUP!
    node2.advance_time(3.45, arp_cache)
    node3.advance_time(3.45, arp_cache)
    assert node2.state == VRRPState.MASTER and node3.state == VRRPState.BACKUP
    # LB-2 broadcasts heartbeat resetting LB-3 before LB-3 reaches 3.609s!
    node3.receive_advertisement(node2.emit_advertisement(), arp_cache)
    assert node3.master_down_elapsed == 0.0 and node3.state == VRRPState.BACKUP
    assert arp_cache["10.0.0.100"] == "00:00:5e:00:01:33"
    print("  [PASS] Priority Skew_Time elected LB-2 cleanly with zero dual-promotion conflict.")

    print("\n=== Testing Keepalived Health Script Weight Penalty & Split-Brain Trap ===")
    # LB-2's local haproxy crashes -> priority drops 150 - 60 = 90 < LB-3(100)!
    node2.script_healthy = False
    assert node2.effective_priority == 90
    node3.receive_advertisement(node2.emit_advertisement(), arp_cache)
    node3.advance_time(3.7, arp_cache)
    assert node3.state == VRRPState.MASTER
    # LB-3 sends Pri=100 advert -> LB-2 immediately drops VIP cleanly!
    node2.receive_advertisement(node3.emit_advertisement(), arp_cache)
    assert node2.state == VRRPState.BACKUP and node2.owned_vips == []

    # Reproduce Multicast Blocked Split-Brain: if LB-2 never receives LB-3 heartbeats, BOTH claim MASTER!
    node2.script_healthy = True
    node2.advance_time(4.0, arp_cache)  # Timeout due to blocked multicast
    assert node2.state == VRRPState.MASTER and node3.state == VRRPState.MASTER
    print("  [PASS] Health-check weight penalty demotion & multicast-block Split-Brain verified.")

    print("\nALL DAY 91 VRRP & KEEPALIVED HA CLUSTERING TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
