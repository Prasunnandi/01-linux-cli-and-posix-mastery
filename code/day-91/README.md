# Day 91 Lab: Keepalived VRRPv3 High-Availability Cluster Engine

## 1. What Are We Building & Why Does It Matter?

To eliminate single points of failure on Linux routers and HAProxy load balancers, **Keepalived** uses **VRRPv3 (RFC 5798)** to float a shared Virtual IP (`VIP`) and Virtual MAC (`00:00:5E:00:01:VRID`) across multiple physical hosts. Under the hood, Keepalived encodes binary advertisements over IP protocol `112` with `TTL = 255` spoofing protection, uses priority-weighted **`Skew_Time`** offsets so multiple Backup hosts never race during failover, lowers priority dynamically when local `vrrp_script` health checks fail, and broadcasts Gratuitous ARP (`GARP`) updates to switch CAM tables instantly.

In this lab, we implement an RFC 5798 VRRPv3 wire encoder/validator and multi-node cluster failover engine in pure Python.

---

## 2. Python Concepts for Beginners

### A. Bitfield Packing & Pseudo-Header 1's-Complement Checksums

VRRPv3 packs `version` (4 bits) and `type` (4 bits) into one byte (`(3 << 4) | 1`), and validates integrity over an IPv4 pseudo-header (`!4s4sBBH`) prepended temporarily during checksum calculation:

```python
pseudo = struct.pack("!4s4sBBH", src_ip_bytes, dst_ip_bytes, 0, 112, len(vrrp_body))
```

### B. Deterministic Priority `Skew_Time` Arithmetic

Floating-point timing offsets ensure higher-priority backups promote noticeably earlier than lower-priority backups (`master_down_timer = 3 * adver + ((256 - prio) * adver) / 256`), guaranteeing a single clean winner without split-second GARP collisions.

### C. Stateful Event Stepping (`advance_time`)

Tracking `master_down_elapsed` per Backup node lets deterministic unit tests simulate link outages and verify exact sub-second promotion windows without slow `time.sleep()` pauses.

---

## 3. Step-by-Step Code Walkthrough

1. **`VRRPv3Packet.pack()` & `unpack()`**:
   - Serializes the 8-byte RFC 5798 VRRPv3 header + variable VIPs, computes the pseudo-header checksum, and enforces `ip_ttl == 255` on receipt (discarding off-link spoofing attempts).

2. **`KeepalivedNode.skew_time` & `master_down_timer`**:
   - Calculates exact timers so `LB-2` (priority `150` $\to 3.414\text{s}$) wakes ahead of `LB-3` (priority `100` $\to 3.609\text{s}$).

3. **`receive_advertisement()` & `script_healthy`**:
   - Demonstrates health-check weight penalties (`150 - 60 = 90 < 100`) demoting an unhealthy primary `MASTER` gracefully, plus what happens when multicast protocol `112` gets blocked by firewalls (**Dual-Master Split-Brain**).

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-91/vrrp_keepalived_ha_cluster_engine.py
```

### Expected Output

```text
=== Testing VRRPv3 Packet Checksum, VMAC & TTL=255 Security Guard ===
  [PASS] VRRPv3 packet + pseudo-header checksum verified; TTL!=255 dropped.

=== Testing Skew_Time Desynchronized Election Across 2 Backups ===
  [PASS] Priority Skew_Time elected LB-2 cleanly with zero dual-promotion conflict.

=== Testing Keepalived Health Script Weight Penalty & Split-Brain Trap ===
  [PASS] Health-check weight penalty demotion & multicast-block Split-Brain verified.

ALL DAY 91 VRRP & KEEPALIVED HA CLUSTERING TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `ValueError: RFC 5798 Security Drop: VRRP packet TTL!=255`
- **Cause**: Passing `ip_ttl` lower than `255` into `VRRPv3Packet.unpack()`.
- **Fix**: Never route VRRP multicast across L3 hops; VRRP operates strictly on-link with `TTL = 255`.

### B. `ValueError: Invalid VRRPv3 pseudo-header checksum`
- **Cause**: Changing `src_ip` or `vips` after packing without passing identical `src_ip`/`dst_ip` strings to `unpack()`.
- **Fix**: Pass exact matching source/destination IPs when validating the pseudo-header.

### C. Unintended Split-Brain in Test Loops
- **Cause**: Calling `advance_time()` past `master_down_timer` on Backup nodes without delivering the active Master's periodic `emit_advertisement()` heartbeat.
- **Fix**: Deliver Master heartbeats every `adver_sec` (1.0s) in normal operation to reset Backup timers cleanly.

---

## 6. Beginner Exercises & Challenges

1. **Add `nopreempt` vs Preemptive Flap Protection (`preempt_delay`)**:
   Extend `KeepalivedNode` with a `preempt_delay_sec` warmup timer so a recovered higher-priority router waits 30 seconds after becoming healthy before reclaiming `MASTER` from `LB-3`.

2. **Verify `Priority == 0` Zero-Downtime Shutdown Yield**:
   Test `node2.emit_advertisement(release=True)` (`priority=0`) and verify `node3` promotes after strictly `Skew_Time` ($\sim 0.6\text{s}$) instead of waiting a full $3.6\text{s}$ `Master_Down_Timer`!

3. **Implement IPv6 VRRPv3 (`ff02::12`, Virtual MAC `00:00:5E:00:02:VRID`)**:
   Support 16-byte IPv6 VIP packing and IPv6 pseudo-header checksum calculation alongside `compute_vmac_v6()`.
