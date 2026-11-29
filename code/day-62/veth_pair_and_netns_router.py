"""
Day 62: Virtual Ethernet (veth) Pair and Network Namespace Router Simulator
Pure Python standard library implementation of network isolation and routing.
Simulates isolated IP interfaces, veth pair cross-namespace tunnels,
and inter-namespace packet forwarding via a software bridge / router.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class Packet:
    """Represents an IP packet transmitted across virtual network interfaces."""
    src_ip: str
    dst_ip: str
    payload: str
    ttl: int = 64


@dataclass
class Interface:
    """Represents a virtual network interface (e.g. lo, veth0)."""
    name: str
    ip_address: Optional[str] = None
    is_up: bool = False
    peer: Optional["Interface"] = None  # Connected peer for veth pairs


class NetworkNamespace:
    """Represents an isolated network namespace with private interfaces and routes."""

    def __init__(self, name: str):
        self.name = name
        self.interfaces: Dict[str, Interface] = {}
        self.routing_table: List[Tuple[str, str, str]] = []  # (dest_subnet, mask, iface_name)
        self.received_packets: List[Packet] = []

        # Standard Linux behavior: loopback interface created in DOWN state
        self.interfaces["lo"] = Interface(name="lo", ip_address="127.0.0.1", is_up=False)

    def set_interface_up(self, iface_name: str) -> None:
        if iface_name in self.interfaces:
            self.interfaces[iface_name].is_up = True

    def assign_ip(self, iface_name: str, ip: str) -> None:
        if iface_name in self.interfaces:
            self.interfaces[iface_name].ip_address = ip

    def add_route(self, dest_subnet: str, mask: str, iface_name: str) -> None:
        self.routing_table.append((dest_subnet, mask, iface_name))

    def send_packet(self, dst_ip: str, payload: str) -> bool:
        """Routes and transmits a packet through the appropriate interface."""
        # Check loopback
        if dst_ip == "127.0.0.1":
            if not self.interfaces["lo"].is_up:
                return False  # Loopback is down
            pkt = Packet(src_ip="127.0.0.1", dst_ip=dst_ip, payload=payload)
            self.received_packets.append(pkt)
            return True

        # Lookup route
        out_iface = None
        for subnet, mask, iface_name in self.routing_table:
            # Simple /24 prefix match check
            if mask == "255.255.255.0" and dst_ip.rsplit(".", 1)[0] == subnet.rsplit(".", 1)[0]:
                out_iface = self.interfaces.get(iface_name)
                break

        if not out_iface or not out_iface.is_up or not out_iface.peer:
            return False

        # Transmit across veth pair into peer interface
        src_ip = out_iface.ip_address or "0.0.0.0"
        pkt = Packet(src_ip=src_ip, dst_ip=dst_ip, payload=payload)
        out_iface.peer.deliver(pkt)
        return True


def create_veth_pair(
    ns1: NetworkNamespace, if1_name: str,
    ns2: NetworkNamespace, if2_name: str
) -> Tuple[Interface, Interface]:
    """Creates a bidirectional Virtual Ethernet pair spanning two namespaces."""
    if1 = Interface(name=if1_name)
    if2 = Interface(name=if2_name)

    if1.peer = if2
    if2.peer = if1

    # Attach receiver closure
    def deliver_to_ns2(pkt: Packet):
        if if2.is_up:
            ns2.received_packets.append(pkt)
    if2.deliver = deliver_to_ns2

    def deliver_to_ns1(pkt: Packet):
        if if1.is_up:
            ns1.received_packets.append(pkt)
    if1.deliver = deliver_to_ns1

    ns1.interfaces[if1_name] = if1
    ns2.interfaces[if2_name] = if2

    return if1, if2


def main():
    print("=================================================================")
    print("Testing Day 62: Virtual Ethernet & Netns Router Simulator")
    print("=================================================================")

    # 1. Create two isolated network namespaces (Red and Blue)
    net_red = NetworkNamespace("net-red")
    net_blue = NetworkNamespace("net-blue")

    # Verify loopback starts DOWN
    assert not net_red.interfaces["lo"].is_up
    assert not net_red.send_packet("127.0.0.1", "ping")
    net_red.set_interface_up("lo")
    assert net_red.send_packet("127.0.0.1", "ping_lo")
    assert len(net_red.received_packets) == 1
    print("[PASS] Loopback interface isolation and activation verified.")

    # 2. Connect namespaces via a Virtual Ethernet (veth) cable
    veth_red, veth_blue = create_veth_pair(net_red, "veth0", net_blue, "veth0")
    net_red.assign_ip("veth0", "10.0.0.1")
    net_blue.assign_ip("veth0", "10.0.0.2")

    # Add routing entries for subnet 10.0.0.0/24
    net_red.add_route("10.0.0.0", "255.255.255.0", "veth0")
    net_blue.add_route("10.0.0.0", "255.255.255.0", "veth0")

    # Fail before interfaces are UP
    assert not net_red.send_packet("10.0.0.2", "Hello Blue!"), "Must fail while interface is down"

    # Bring up interfaces
    net_red.set_interface_up("veth0")
    net_blue.set_interface_up("veth0")

    # 3. Transmit packet across veth boundary
    success = net_red.send_packet("10.0.0.2", "Hello Blue from Red!")
    assert success is True
    assert len(net_blue.received_packets) == 1
    rcv = net_blue.received_packets[0]
    assert rcv.src_ip == "10.0.0.1"
    assert rcv.dst_ip == "10.0.0.2"
    assert rcv.payload == "Hello Blue from Red!"
    print(f"[PASS] Packet transmitted across veth pair: {rcv.src_ip} -> {rcv.dst_ip} ('{rcv.payload}')")

    # 4. Transmit return packet from Blue to Red
    success_reply = net_blue.send_packet("10.0.0.1", "ACK from Blue!")
    assert success_reply is True
    assert len(net_red.received_packets) == 2  # 1 loopback + 1 from Blue
    reply_pkt = net_red.received_packets[1]
    assert reply_pkt.src_ip == "10.0.0.2"
    assert reply_pkt.payload == "ACK from Blue!"
    print(f"[PASS] Bidirectional reply received: {reply_pkt.src_ip} -> {reply_pkt.dst_ip}")

    print("\nALL DAY 62 VETH & NETNS ROUTER TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
