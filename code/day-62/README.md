# Day 62: Virtual Ethernet & Network Namespace Router

## 1. What Are We Building & Why Does It Matter?
By default, all network sockets, routing tables, and interface cards on a Linux host are shared. If Container A listens on port 8080, Container B cannot bind to port 8080. Furthermore, any packet sent to `127.0.0.1` is accessible to every local process on the machine, creating a severe multi-tenancy vulnerability.

Network namespaces (`CLONE_NEWNET`) solve this by providing complete network stack virtualization: each namespace gets its own independent loopback interface, routing table, firewall rules (`iptables`/`nftables`), and socket descriptors.

To connect isolated containers to each other or to a host bridge, the Linux kernel uses **Virtual Ethernet (`veth`) pairs**—bidirectional software tunnels where packets injected into one end emerge immediately at the other end. In this lab, we build an RFC-compliant virtual network namespace and veth pair routing simulator from scratch in pure Python, modeling packet creation, interface transmission, and inter-namespace routing.

## 2. Python Concepts for Beginners
Here are the core Python mechanisms demonstrated in this lab:

- **Circular Object References for Bidirectional Cables**:
  A `veth` pair consists of two interface objects that reference each other:
  ```python
  if1.peer = if2
  if2.peer = if1
  ```
- **Closures as Software Callbacks**:
  To simulate packet arrival interrupts across namespace boundaries, we bind a delivery function closure to each interface:
  ```python
  def deliver_to_ns2(packet):
      if if2.is_up:
          target_namespace.received_packets.append(packet)
  if2.deliver = deliver_to_ns2
  ```
- **String Parsing for Subnet Comparisons**:
  Checking if two IPv4 addresses share a `/24` subnet:
  ```python
  is_same_subnet = ip_a.rsplit(".", 1)[0] == ip_b.rsplit(".", 1)[0]
  ```
- **Dataclasses for Protocol Packets**:
  Representing network packets cleanly with typed fields and default headers:
  ```python
  from dataclasses import dataclass
  @dataclass
  class Packet:
      src_ip: str
      dst_ip: str
      payload: str
      ttl: int = 64
  ```

## 3. Step-by-Step Code Walkthrough
1. **`Packet` Dataclass**: Models an IPv4 datagram carrying `src_ip`, `dst_ip`, `payload`, and `ttl`.
2. **`Interface` Dataclass**: Models a network interface (`lo`, `veth0`) with IP address, operational status (`is_up`), and peer link.
3. **`NetworkNamespace`**:
   - Initializes a private loopback interface in the `DOWN` state, matching Linux kernel behavior.
   - Manages an independent routing table (`routing_table`).
   - Implements `send_packet()` to resolve routes, verify link states, and dispatch packets across veth tunnels.
4. **`create_veth_pair()`**: Fabricates a pair of linked virtual interfaces, assigns peer references, and hooks up cross-namespace packet delivery callbacks.

## 4. How to Run & Expected Output
Run the unit test script directly:
```bash
python code/day-62/veth_pair_and_netns_router.py
```

Expected terminal output:
```text
=================================================================
Testing Day 62: Virtual Ethernet & Netns Router Simulator
=================================================================
[PASS] Loopback interface isolation and activation verified.
[PASS] Packet transmitted across veth pair: 10.0.0.1 -> 10.0.0.2 ('Hello Blue from Red!')
[PASS] Bidirectional reply received: 10.0.0.2 -> 10.0.0.1

ALL DAY 62 VETH & NETNS ROUTER TESTS PASSED (100% SUCCESS)!
```

## 5. Common Python Errors & Troubleshooting
- **`AttributeError: 'NoneType' object has no attribute 'deliver'`**:
  *Cause*: Attempting to transmit packets over an interface that has no peer (e.g., trying to route over an unconnected interface).
  *Fix*: Check `if out_iface.peer is not None` before attempting transmission.
- **Silent Packet Drop**:
  *Cause*: Sending packets before calling `set_interface_up()`.
  *Fix*: Both the transmitting interface and the receiving peer interface must have `is_up = True`.
- **`KeyError: 'lo'`**:
  *Cause*: Looking up the loopback interface with an incorrect casing or before `__init__` finishes.
  *Fix*: Ensure interface lookups match the standard lowercase string `'lo'`.
- **Packets Routed to Wrong Namespace**:
  *Cause*: Inverted closure binding when creating the veth pair.
  *Fix*: Ensure `if2.deliver` deposits packets into `ns2.received_packets` and `if1.deliver` deposits into `ns1`.

## 6. Beginner Exercises & Challenges
1. **Software Bridge Simulator**: Implement a `Bridge` class that connects three or more network namespaces and broadcasts/switches packets based on MAC address tables.
2. **Default Gateway Forwarding**: Add a default gateway route (`0.0.0.0/0`) that forwards unmatched packets to a simulated host router namespace.
3. **TTL Decrement & Expiration**: Implement Time-To-Live (TTL) decrements during routing and verify that packets with `ttl <= 1` are dropped with an ICMP Time Exceeded simulation.
4. **Packet Sniffer Callback**: Implement a promiscuous mode hook on an interface that copies every in-flight packet to an external logger callback function.
