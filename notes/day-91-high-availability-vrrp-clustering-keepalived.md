# Day 91: High-Availability VRRP Clustering (`Keepalived` & Virtual MAC Failover)

Single-point-of-failure gateways and load balancers silently drop entire production clusters whenever a kernel panics, PSU fails, or NIC link drops. **Virtual Router Redundancy Protocol (VRRPv2/v3, RFC 5798)**—implemented natively on Linux by **`Keepalived`** via raw IP Protocol `112` multicast/unicast heartbeats—groups two or more physical Linux servers into a single highly available virtual IP (`VIP`) cluster. By coupling priority elections (`0..255`), non-local virtual IP binding (`net.ipv4.ip_nonlocal_bind`), Linux **Netlink** address injection, standardized virtual MAC spoofing (`00:00:5E:00:01:VRID`), and gratuitous ARP (`GARP`) / Unsolicited NA cache poisoning, Keepalived achieves sub-second failover while defending against **Split-Brain dual-master corruption**.

---

## 1. Architectural Anatomy of VRRPv2/v3 & Keepalived Failover Mechanics

Unlike DNS round-robin (which suffers stale client TTL caches for minutes), VRRP keeps client IP configurations unchanged while instantaneously migrating the gateway/VIP ownership across hosts over Layer-2 switching fabrics:

```text
+---------------------------------------------------------------------------------------------------+
|                           VRRP High-Availability Failover Architecture                            |
+---------------------------------------------------------------------------------------------------+
| Active MASTER (Node-1: 10.0.0.11, Pri=150)     | Standby BACKUP (Node-2: 10.0.0.12, Pri=100)      |
|  - Holds VIP: 10.0.0.100/24 (via Netlink)      |  - VIP ABSENT from kernel interface!             |
|  - Sends VRRP Advert (IP Proto 112 ->          |  - Runs Master_Down_Timer = 3*Adver + Skew_Time  |
|    224.0.0.18, IP TTL = 255!) every Adver_Int  |  - Monitors local vrrp_script (nginx/haproxy)!   |
|---------------------------------------------------------------------------------------------------|
| FAILOVER EVENT (Node-1 drops OR health check fails -> Priority drops by 60 -> 90 < 100!):          |
|  1. Node-1 yields VIP (or dies -> Master_Down_Timer expires on Node-2).                           |
|  2. Node-2 transitions BACKUP -> MASTER, injects VIP via RTM_NEWADDR Netlink syscall.             |
|  3. Node-2 broadcasts 5x Gratuitous ARP (GARP) frames updating ToR switch MAC CAM + peer ARPs!   |
|  4. Virtual MAC 00:00:5E:00:01:{VRID} preserves identical L2 destination MAC across switch ports! |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
stateDiagram-v2
    [*] --> Initialize : Startup (Load keepalived.conf)
    Initialize --> Master : Priority == 255 (IP Owner) -> Add VIP + Send GARP
    Initialize --> Backup : Priority < 255 -> Start Master_Down_Timer
    Backup --> Master : Master_Down_Timer expires OR receive Pri == 0 -> Take VIP + GARP!
    Backup --> Backup : Receive Advert Pri >= LocalPri (Reset Master_Down_Timer)
    Master --> Backup : Receive Advert Pri > LocalPri (or Equal Pri + Higher Src IP) -> Drop VIP!
    Master --> Initialize : Shutdown / Interface Down -> Send Pri=0 Advert (Instant Failover!)
```

### Why `IP TTL = 255` Is Mandatory in VRRP Packets
Just like ICMPv6 Neighbor Discovery (Day 73), RFC 5798 mandates every transmitting VRRP speaker set the IPv4/IPv6 **Time-to-Live / Hop Limit strictly to `255`**, and receivers **MUST silently discard any VRRP advertisement arriving with `TTL != 255`**. Because any router decrementing TTL across a Layer-3 hop reduces it to $\le 254$, checking `TTL == 255` mathematically guarantees an off-subnet attacker across the internet cannot spoof VRRP elections!

---

## 2. Binary Wire Layout & Linux Kernel C Structures (RFC 5798 + `MACVLAN`)

### A. VRRPv3 Binary Header & Pseudo-Header Checksum Layout

Unlike VRRPv2 (IPv4-only, 1-second integer intervals), **VRRPv3 (RFC 5798)** unifies IPv4 and IPv6, packs centisecond (`10 ms`) advertisement intervals into 12 bits for sub-second failover (`100 ms`), and computes checksums over the IP pseudo-header (`IPPROTO_VRRP = 112`):

```c
#include <stdint.h>

#define IPPROTO_VRRP      112
#define VRRP_MCAST_V4     0xE0000012U /* 224.0.0.18 */
#define VRRP_PRIO_OWNER   255
#define VRRP_PRIO_RELEASE 0           /* Fast shutdown yield signal */

/* RFC 5798 8-Byte Fixed VRRPv3 Header (Big-Endian) */
struct vrrpv3_hdr {
#if defined(__LITTLE_ENDIAN_BITFIELD)
    uint8_t  type:4,                  /* 1 = Advertisement */
             version:4;               /* 3 = VRRPv3 (2 = VRRPv2) */
#else
    uint8_t  version:4,
             type:4;
#endif
    uint8_t  vrid;                    /* Virtual Router ID (1..255 -> VMAC last octet!) */
    uint8_t  priority;                /* 0 = Master releasing, 1..254 = Backup, 255 = Owner */
    uint8_t  count_ip_addrs;          /* Number of VIPs protected by this VRRP instance */
    uint16_t max_adver_int_and_rsvd;  /* Bits 15..12: Reserved (0) | Bits 11..0: Centiseconds! */
    uint16_t checksum;                /* 16-bit 1's-complement checksum w/ IP pseudo-header */
    /* Followed immediately by count_ip_addrs x 4-byte (IPv4) or 16-byte (IPv6) VIPs */
} __attribute__((packed));

/* Standardized VRRP Virtual MAC Template (00:00:5E:00:01:VRID) */
static inline void vrrp_vmac_addr(uint8_t vrid, uint8_t out_mac[6]) {
    out_mac[0] = 0x00; out_mac[1] = 0x00; out_mac[2] = 0x5E;
    out_mac[3] = 0x00; out_mac[4] = 0x01; out_mac[5] = vrid;
}
```

### B. Linux Kernel `macvlan` (`use_vmac`) & `net.ipv4.ip_nonlocal_bind`

When `Keepalived` binds a `VIP` directly onto `eth0` without `use_vmac`, failover sends **Gratuitous ARP (GARP)** frames updating neighbor ARP caches from `Node1_MAC` to `Node2_MAC`. Unfortunately, legacy firewalls and switches sometimes rate-limit or drop GARPs for 60 seconds! Enabling `use_vmac vrrp.51` creates a virtual Linux kernel `macvlan` NIC bearing IEEE `00:00:5E:00:01:33`: clients keep the **identical destination MAC** indefinitely while the Top-of-Rack switch updates its L2 CAM port forwarding instantly when `Node2` transmits any frame sourced from the Virtual MAC!

Simultaneously, HAProxy/Nginx daemons starting on the `BACKUP` node fail with `EADDRNOTAVAIL: Cannot assign requested address` when calling `bind(VIP)` because the `VIP` isn't assigned locally yet—requiring:
```bash
sysctl -w net.ipv4.ip_nonlocal_bind=1
```

---

## 3. Mathematical Formalization: Skew Time Desynchronization, Master Down & Split-Brain Probability

### A. RFC 5798 Deterministic Election Timers (`Skew_Time` Anti-Thundering-Herd Proof)
Suppose one `MASTER` fails and two `BACKUP` nodes (`Pri = 150` and `Pri = 100`) run identical heartbeat timeouts. If both nodes promoted simultaneously after `3 * Adver_Int`, both would transmit GARPs at the same microsecond, thrashing switch CAM tables! VRRPv3 breaks timer ties mathematically via **Priority-Proportional Skew Time**:

Let $I_{\text{adver}}$ be the Master's `Max_Adver_Int` (in seconds, e.g., $1.0\text{s}$), and let $P_i \in [1, 254]$ be local priority on Backup node $i$. Then:
$$T_{\text{skew}}(P_i) = \frac{(256 - P_i) \cdot I_{\text{adver}}}{256}$$
$$T_{\text{Master\_Down}}(P_i) = 3 \cdot I_{\text{adver}} + T_{\text{skew}}(P_i)$$

Notice strictly monotonicity:
$$P_1 > P_2 \implies T_{\text{Master\_Down}}(P_1) < T_{\text{Master\_Down}}(P_2)$$
**Concrete Calculation** ($I_{\text{adver}} = 1.0\text{s}$):
- Node $B$ ($P_B = 200$): $T_{\text{skew}} = \frac{56}{256} = 0.21875\text{s} \implies T_{\text{Master\_Down}} = 3.21875\text{s}$.
- Node $C$ ($P_C = 100$): $T_{\text{skew}} = \frac{156}{256} = 0.60938\text{s} \implies T_{\text{Master\_Down}} = 3.60938\text{s}$.

Node $B$ wakes **390.6 milliseconds earlier**, promotes cleanly to `MASTER`, emits a Priority-200 Advertisement resetting Node $C$'s timer cleanly before Node $C$ ever fires!

### B. Multi-Layer Split-Brain Dual-Master Fault Analysis
When multicast `224.0.0.18` drops silently between two healthy nodes (`iptables` firewall drop, isolated VLAN partition, or asymmetric storm control), **BOTH** Node 1 and Node 2 simultaneously believe `Master_Down_Timer` expired and hold `VIP` in `MASTER` state:
- Both transmit conflicting GARP replies (`VIP -> MAC_1` vs `VIP -> MAC_2`).
- Existing stateful TCP flows break every alternate packet (`RST` storms).
To guarantee zero silent Split-Brain in cloud/multicast-blocked VPCs, switch from multicast `224.0.0.18` to **Unicast VRRP (`unicast_peer`)** plus secondary out-of-band fencing (e.g., `vrrp_script` checking gateway reachability + quorum witness).

---

## 4. Compilable Systems C Implementation: VRRPv3 Packet Builder, Checksum & Timer Engine

The following compilable C program constructs an authentic VRRPv3 packet (`struct vrrpv3_hdr` + VIP payload), computes the RFC 5798 IPv4 pseudo-header 1's-complement checksum, derives standardized Virtual MAC `00:00:5E:00:01:VRID`, and evaluates exact Skew Time failover ordering across Backup priorities:

```c
/*
 * vrrp_engine.c - RFC 5798 VRRPv3 Packet Builder, Checksum & Timer Calculator
 * Compile: gcc -O2 -Wall -Wextra -pthread vrrp_engine.c -o vrrp_engine
 */

#include <arpa/inet.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

struct vrrpv3_hdr {
    uint8_t  ver_type;    /* (version << 4) | (type & 0x0F) */
    uint8_t  vrid;
    uint8_t  priority;
    uint8_t  count_ip;
    uint16_t max_adver_cs;/* Big-Endian centiseconds (low 12 bits) */
    uint16_t checksum;
} __attribute__((packed));

struct ipv4_pseudo {
    uint32_t src_ip;
    uint32_t dst_ip;
    uint8_t  zero;
    uint8_t  proto;
    uint16_t vrrp_len;
} __attribute__((packed));

static uint16_t inet_cksum(const uint8_t *buf, size_t len) {
    uint32_t sum = 0;
    for (size_t i = 0; i + 1 < len; i += 2) {
        sum += ((uint32_t)buf[i] << 8) | buf[i + 1];
    }
    if (len & 1) sum += ((uint32_t)buf[len - 1] << 8);
    while (sum >> 16) sum = (sum & 0xFFFFU) + (sum >> 16);
    return (uint16_t)(~sum);
}

int main(void) {
    uint8_t frame[sizeof(struct ipv4_pseudo) + sizeof(struct vrrpv3_hdr) + 4];
    memset(frame, 0, sizeof(frame));

    struct in_addr src, dst, vip;
    inet_pton(AF_INET, "10.0.0.11", &src);
    inet_pton(AF_INET, "224.0.0.18", &dst);
    inet_pton(AF_INET, "10.0.0.100", &vip);

    size_t vrrp_sz = sizeof(struct vrrpv3_hdr) + 4;
    struct ipv4_pseudo *ps = (struct ipv4_pseudo *)frame;
    ps->src_ip = src.s_addr;
    ps->dst_ip = dst.s_addr;
    ps->proto = 112; /* IPPROTO_VRRP */
    ps->vrrp_len = htons((uint16_t)vrrp_sz);

    struct vrrpv3_hdr *vh = (struct vrrpv3_hdr *)(frame + sizeof(struct ipv4_pseudo));
    vh->ver_type = (3 << 4) | 1; /* Version 3, Type 1 (Advertisement) */
    vh->vrid = 51;
    vh->priority = 150;
    vh->count_ip = 1;
    vh->max_adver_cs = htons(100); /* 100 centiseconds = 1.00 second */
    memcpy((uint8_t *)vh + sizeof(struct vrrpv3_hdr), &vip.s_addr, 4);

    uint16_t csum = inet_cksum(frame, sizeof(frame));
    vh->checksum = htons(csum);

    printf("VRRPv3 Packet Built: VRID=%u | Pri=%u | Adver=1.00s | Checksum=0x%04X\n",
           vh->vrid, vh->priority, csum);
    printf("Virtual MAC (VMAC):  00:00:5E:00:01:%02X\n\n", vh->vrid);

    uint8_t test_prios[] = {200, 150, 100};
    double adver_sec = 1.0;
    for (int i = 0; i < 3; ++i) {
        double skew = ((256.0 - test_prios[i]) * adver_sec) / 256.0;
        double mdown = 3.0 * adver_sec + skew;
        printf("  Backup Priority %-3u -> Skew=%.5fs | Master_Down_Timer=%.5fs\n",
               test_prios[i], skew, mdown);
    }
    return 0;
}
```

---

## 5. Production War Story: The Cloud Multicast Block Dual-Master Split-Brain Outage

### The Incident
A fintech API team deployed two Linux HAProxy load balancers running `Keepalived` inside an enterprise VMware/cloud subnet sharing VIP `10.50.10.10`. Everything tested clean during initial failover checks (`systemctl stop keepalived` migrated the VIP cleanly). However, immediately after a routine security hardening playbook tightened `nftables`/`iptables` and migrated nodes across hypervisor switches, **production API requests began failing intermittently with TCP `Connection reset by peer` every few seconds—while BOTH Load Balancers simultaneously claimed `STATE MASTER` inside `/var/log/syslog`!**

### The Investigation & Root Causes
1. **Default Multicast `224.0.0.18` Blocked by Firewall / Cloud Switch**: `Keepalived` defaulted to IP Protocol `112` multicast `224.0.0.18`. A new firewall baseline permitted TCP/UDP/ICMP yet silently dropped unknown IP protocol `112` (`! tcp && ! udp`)—while cloud hypervisor security groups similarly blocked Layer-2 multicast frames!
2. **Simultaneous Split-Brain Election**: Unable to hear Node-1's advertisements, Node-2's `Master_Down_Timer` expired and Node-2 promoted to `MASTER`—emitting Gratuitous ARPs claiming `10.50.10.10 -> MAC_2`. Meanwhile Node-1 remained `MASTER`, periodically refreshing `10.50.10.10 -> MAC_1`, bouncing client connections every few seconds!
3. **Missing `preempt_delay` Causing Double-Failover**: Earlier, when a flapping primary router (`Priority 150`) rebooted, it immediately preempted the healthy `Priority 100` Backup *2 seconds before `haproxy.service` finished booting*, blackholing traffic for 8 seconds until `preempt_delay 30` and `track_script` health checks were coupled properly!

### The Remediation
- Permitted `proto vrrp (112)` explicitly in host firewall policy AND configured `unicast_src_ip` / `unicast_peer` between HA cluster peers inside cloud VPCs.
- Added `vrrp_script chk_haproxy` (`weight -60`) plus `nopreempt` (or `preempt_delay 30`) so a crashed node stabilizes completely before reclaiming `MASTER`.
