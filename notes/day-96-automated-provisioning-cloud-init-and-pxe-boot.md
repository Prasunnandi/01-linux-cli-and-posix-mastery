# Day 96: Automated Bare-Metal & Cloud Provisioning (`PXE` / `iPXE`, `TFTP` & `cloud-init`)

Configuring thousands of bare-metal servers or immutable cloud virtual machines by hand introduces human drift, undocumented snowflake machines, and hours of operational toil. Production datacenters eliminate manual OS installations through two automated bootstrapping layers: **Bare-Metal Network Booting (`PXE` / `iPXE` over DHCP + TFTP/HTTP + Preseed/Kickstart)**—which boots an empty unformatted NIC straight into Linux kernel + `initramfs` across the network—and **Instance Initialization (`cloud-init`)**, which orchestrates early-boot partition growth, SSH key injection, network netplan generation, and immutable `user-data` convergence across `systemd` stages without ever re-running destructive provisioning steps upon reboot.

---

## 1. Bare-Metal PXE Boot Sequence & `cloud-init` 4-Stage Boot Graph

PXE stitches together DHCP Options `66`/`67`/`93`, UDP Trivial FTP (`TFTP` port `69`, or high-speed HTTP chainloading via `iPXE`), and kernel `initrd` mounting before handing off to `cloud-init`:

```mermaid
sequenceDiagram
    autonumber
    participant NIC as Bare-Metal Server NIC (PXE ROM)
    participant DHCP as DHCP / Boot Server (UDP 67/68)
    participant TFTP as TFTP / HTTP Server (UDP 69 / TCP 80)
    participant Init as cloud-init (systemd stages)

    NIC->>DHCP: DHCPDISCOVER (Opt 60="PXEClient", Opt 93=Arch 0x0007 EFI x86_64)
    DHCP-->>NIC: DHCPOFFER (IP + Opt 66 next-server + Opt 67="ipxe.efi" / "pxelinux.0")
    NIC->>TFTP: TFTP RRQ "ipxe.efi" (512B/1468B OACK blocks)
    TFTP-->>NIC: Bootloader transferred & executed in UEFI RAM
    Note over NIC: iPXE switches from slow TFTP to HTTP/TLS TCP!
    NIC->>TFTP: HTTP GET /vmlinuz + /initrd + /autoinstall.yaml (MAC-keyed!)
    Note over NIC: Kernel boots -> partitions NVMe -> injects cloud-init NoCloud/MetaData!
    Init->>Init: Generator -> Local -> Network -> Config -> Final (Once-Per-Instance Semaphores)
```

### `cloud-init` Execution Ordering Across `systemd`

| `cloud-init` Stage | `systemd` Timing | Exact Duties Executed |
| :--- | :--- | :--- |
| **1. `Generator`** | Pre-boot `systemd-generator` | Checks kernel cmdline (`ds=nocloud-net`); creates target units or disables cleanly |
| **2. `Local` (`cloud-init-local`)** | Before `network-pre.target` | Mounts local ISO/CIDATA config, applies **Netplan/ifupdown** NIC & MAC static configs! |
| **3. `Network` (`cloud-init`)** | After `network-online.target` | Fetches EC2/OpenStack IMDS (`169.254.169.254`) `meta-data` + `user-data`; grows `/` partition (`growpart`), creates users/SSH keys |
| **4. `Config` (`cloud-config`)** | Mid-boot | Runs package installs (`apt`/`dnf`), writes `/etc/` files, configures NTP/mounts |
| **5. `Final` (`cloud-final`)** | Late multi-user target | Executes custom `runcmd` scripts, webhook `phone_home`, marks `/var/lib/cloud/instances/<id>/sem/` |

---

## 2. Wire Protocol & Firmware C Structures (`PXE` DHCP Options & `TFTP` RFC 1350/2348)

### A. TFTP OpCodes & Block-Size Negotiation (`RFC 1350` + `RFC 2348`)

Standard RFC 1350 TFTP freezes block payloads at `512` bytes per ACK round-trip (`ACK` lockstep!), throttling a `60 MB` `initrd` over a `10 ms` WAN RTT to **120,000 RTTs = 20 minutes**! Modern PXE servers negotiate `blksize=1468` (or `windowsize=16` per RFC 7440) inside `OACK`, or chainload **`iPXE`** immediately over HTTP TCP:

```c
#include <stdint.h>

#define TFTP_PORT       69
#define TFTP_OP_RRQ     1   /* Read Request: filename\0mode\0[opt\0val\0...] */
#define TFTP_OP_WRQ     2   /* Write Request */
#define TFTP_OP_DATA    3   /* 2-byte Block# + 512..1468 bytes payload */
#define TFTP_OP_ACK     4   /* 2-byte Block# */
#define TFTP_OP_ERROR   5   /* 2-byte ErrorCode + errmsg\0 */
#define TFTP_OP_OACK    6   /* Option Acknowledgement (negotiates blksize / tsize / windowsize!) */

/* DHCP Option 93 Client System Architecture Types (RFC 4578) */
#define PXE_ARCH_X86_BIOS   0x0000U  /* Legacy BIOS -> serve "pxelinux.0" */
#define PXE_ARCH_X86_EFI64  0x0007U  /* x86_64 UEFI -> serve "bootx64.efi" / "snponly.efi" */
#define PXE_ARCH_ARM64_EFI  0x000BU  /* ARM64 UEFI  -> serve "bootaa64.efi" */

struct tftp_data_hdr {
    uint16_t opcode;      /* Big-Endian 3 (TFTP_OP_DATA) */
    uint16_t block_num;   /* 1-based unsigned sequence (wraps cleanly at 65535 -> 0!) */
    uint8_t  payload[];   /* Final packet has len < negotiated_blksize (terminates transfer!) */
} __attribute__((packed));

/* PXE / iPXE Lease Identity Decision Descriptor */
struct pxe_boot_decision {
    uint16_t client_arch;      /* Parsed from DHCP Option 93 */
    uint8_t  is_ipxe_userclass;/* True if DHCP Option 77 == "iPXE" -> BREAK LOOP & serve HTTP! */
    const char *boot_filename; /* Returned in DHCP Option 67 + BOOTP `file` field */
};
```

### B. Breaking the Classic `PXE -> iPXE` Infinite Chainload Loop & Securing IMDSv2
When a bare-metal NIC PXE ROM requests DHCP, DHCP hands it `ipxe.efi` (`Option 67`). Then **`ipxe.efi` initializes and issues a SECOND `DHCPDISCOVER` on the exact same MAC address!** If the DHCP server replies blindly with `Option 67 = "ipxe.efi"` again, the node enters an **infinite reboot/download loop**! Production DHCP configs inspect **DHCP Option 77 (`User-Class = "iPXE"`)** (or Option 175) and return `boot_filename = "proto-clear://boot.internal/menu.ipxe"` strictly when `Option 77 == "iPXE"`.

#### Bare-Metal DHCP Option 60/66/67/77/93 & Cloud IMDSv2 Security Layout
```c
/* Complete Bare-Metal DHCP PXE Option Block Parsing Descriptor */
struct pxe_dhcp_options {
    char     opt60_vendor_class[32]; /* "PXEClient:Arch:00007:UNDI:003016" */
    uint16_t opt93_client_arch;      /* 0=BIOS, 7=UEFI x86_64, 11=UEFI ARM64 */
    char     opt77_user_class[16];   /* "iPXE" when second-stage iPXE boots */
    uint32_t opt66_tftp_next_server; /* Boot server IPv4 address */
    char     opt67_bootfile[128];    /* Boot image path handed back to NIC ROM */
};
```
In cloud instances (`Network` stage), `cloud-init` fetches IAM role credentials and startup payloads from link-local **`169.254.169.254`**. Legacy IMDSv1 permitted unauthenticated `GET` calls—allowing any SSRF vulnerability inside a running web app to steal IAM credentials! **IMDSv2** enforces a mandatory session handshake:
1. Issue a `PUT` request to `169.254.169.254/latest/api/token` setting header `X-aws-ec2-metadata-token-ttl-seconds: 21600` (which **must arrive with IP `TTL = 1`**, blocking off-host reverse proxies!).
2. Attach `X-aws-ec2-metadata-token: <TOKEN>` to every subsequent `meta-data` and `user-data` fetch, closing SSRF leaks cleanly. For air-gapped bare-metal racks without IMDS, operators attach an ISO-9660 volume labeled **`CIDATA`** containing `meta-data`, `user-data`, and `network-config` evaluated directly during `cloud-init-local`.

---

## 3. Mathematical Formalization: TFTP Lockstep Latency vs. HTTP/Windowed PXE & Idempotency Locks

### A. Why Legacy TFTP Collapses Over Non-Zero RTT Networks
Let $S$ denote boot image size (`initramfs` + `vmlinuz` = $80\text{ MiB} = 83,886,080\text{ bytes}$), let $B$ denote negotiated TFTP block size ($512$ or $1468$ bytes), let $W$ denote TFTP `windowsize` (default $1$ block per RTT in RFC 1350, or $16$ in RFC 7440), and let $\text{RTT}$ be network latency:
$$N_{\text{blocks}} = \left\lceil \frac{S}{B} \right\rceil, \qquad T_{\text{TFTP}} \approx \left\lceil \frac{N_{\text{blocks}}}{W} \right\rceil \cdot \text{RTT} + \frac{S}{R_{\text{link}}}$$
Comparing three provisioning regimes on $S = 80\text{ MiB}$ over a cross-DC $\text{RTT} = 5\text{ ms}$ link ($1\text{ Gbps}$ wire):
1. **Default TFTP ($B=512, W=1$)**: $163,840 \times 5\text{ ms} \approx \mathbf{819.2\text{ seconds}}$ ($\sim 13.6\text{ minutes}$ per server!).
2. **Negotiated OACK TFTP ($B=1468, W=16$)**: $\lceil 57,144 / 16 \rceil \times 5\text{ ms} \approx \mathbf{17.86\text{ seconds}}$.
3. **iPXE TCP HTTP Chainload ($B_{\text{tiny}} = 900\text{ KiB}$ over TFTP $\to$ TCP BDP HTTP)**: $\text{TFTP}(\text{ipxe.efi}) + \frac{80\text{ MiB}}{125\text{ MB/s}} \approx \mathbf{3.7\text{ seconds}}$!

### B. `cloud-init` Instance-ID Semaphore Invariant
Upon first boot, `cloud-init` extracts immutable identifier $\text{IID} = \text{meta\_data}[\text{"instance-id"}]$ and inspects `/var/lib/cloud/data/previous-instance-id`:
$$\text{ModuleRun}(m) \iff \begin{cases} \text{Always} & \text{if } \text{Freq}(m) == \text{ALWAYS} \\ \neg \text{Exists}(\text{sem\_dir}/\text{IID}/m) & \text{if } \text{Freq}(m) == \text{PER\_INSTANCE} \\ \neg \text{Exists}(\text{sem\_dir}/m) & \text{if } \text{Freq}(m) == \text{ONCE} \end{cases}$$
Re-running `user-data` scripts when `instance-id` changes (e.g. cloning a golden VM image!) allows golden-image rehydration safely while preventing destructive database formatting on normal reboots.

---

## 4. Compilable Systems C Implementation: TFTP RRQ Packet Serializer & PXE Arch Router

The following compilable C program constructs an RFC 2348 TFTP Read Request (`RRQ`) negotiating `blksize = 1468` and `tsize = 0`, detects `Option 93` firmware (`BIOS` vs `UEFI x86_64` vs `ARM64`), and enforces `Option 77 == "iPXE"` loop-breaking logic cleanly:

```c
/*
 * pxe_tftp_builder.c - RFC 2348 TFTP OACK RRQ Builder & PXE Arch/Loop Router
 * Compile: gcc -O2 -Wall -Wextra -pthread pxe_tftp_builder.c -o pxe_tftp_builder
 */

#include <arpa/inet.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static const char *route_pxe_filename(uint16_t arch_opt93, int is_ipxe_opt77) {
    if (is_ipxe_opt77) {
        return "proto-clear://boot.cluster.internal/boot.ipxe"; /* Breaks PXE->iPXE infinite loop! */
    }
    switch (arch_opt93) {
        case 0x0000: return "undionly.kpxe";     /* Legacy BIOS */
        case 0x0007: return "ipxe-x86_64.efi";   /* UEFI x86_64 */
        case 0x000B: return "ipxe-arm64.efi";    /* UEFI ARM64 */
        default:     return "pxelinux.0";
    }
}

static size_t build_tftp_rrq(uint8_t *buf, size_t max_sz, const char *filename,
                             const char *mode, const char *blksize_str) {
    size_t pos = 0;
    if (max_sz < 64) return 0;

    buf[pos++] = 0x00;
    buf[pos++] = 0x01; /* TFTP Opcode 1 = RRQ */

    size_t fn_len = strlen(filename) + 1;
    memcpy(buf + pos, filename, fn_len); pos += fn_len;
    size_t md_len = strlen(mode) + 1;
    memcpy(buf + pos, mode, md_len);     pos += md_len;

    /* RFC 2348 Blocksize Option: "blksize\01468\0" */
    memcpy(buf + pos, "blksize", 8);     pos += 8;
    size_t bs_len = strlen(blksize_str) + 1;
    memcpy(buf + pos, blksize_str, bs_len); pos += bs_len;

    return pos;
}

int main(void) {
    printf("PXE Option 93 / Option 77 Routing Matrix:\n");
    printf("  BIOS  (0x0000), native NIC  -> %s\n", route_pxe_filename(0x0000, 0));
    printf("  UEFI  (0x0007), native NIC  -> %s\n", route_pxe_filename(0x0007, 0));
    printf("  ARM64 (0x000B), native NIC  -> %s\n", route_pxe_filename(0x000B, 0));
    printf("  UEFI  (0x0007), Option 77!  -> %s\n\n", route_pxe_filename(0x0007, 1));

    uint8_t rrq[128];
    size_t rlen = build_tftp_rrq(rrq, sizeof(rrq), "ipxe-x86_64.efi", "octet", "1468");
    printf("Constructed RFC 2348 TFTP RRQ Packet (%zu bytes, blksize=1468).\n", rlen);
    return 0;
}
```

---

## 5. Production War Story: The PXE `iPXE` Infinite Loop Storm & Unchanged Golden-Image `instance-id`

### The Incident
A private OpenStack/KVM bare-metal provisioning pipeline failed simultaneously across two rollout deployments:
1. Newly racked Dell bare-metal servers configured for `UEFI` network boot continuously downloaded `ipxe-x86_64.efi` over TFTP, initialized iPXE, and **immediately rebooted downloading `ipxe-x86_64.efi` endlessly**, saturating the TFTP server with 400k requests/minute!
2. Simultaneously, 50 freshly cloned KVM database replicas **ignored their new hostnames, SSH keys, and RAID mount scripts inside `user-data` completely**, retaining the frozen template's old identity!

### The Investigation & Root Causes
1. **Missing `Option 77` User-Class Conditional in `dhcpd.conf`**: The provisioning DHCP rule returned `filename "ipxe-x86_64.efi"` unconditionally to `Option 93 == 0x0007`. When `ipxe-x86_64.efi` booted and sent its own secondary DHCP request, the DHCP server handed back `ipxe-x86_64.efi` inside an infinite chainload recursion instead of breaking the loop with `proto-clear://.../autoinstall.ipxe`!
2. **Missing `cloud-init clean` Before Packing Golden VM Template**: Before snapshotting the base Ubuntu QCOW2 template, the build pipeline had allowed `cloud-init` to run once with `instance-id: iid-template-01` and left `/var/lib/cloud/instances/iid-template-01` cached on disk! When downstream clusters cloned VMs with NoCloud metadata that **forgot to increment `instance-id`**, `cloud-init` saw its semaphore file already existed (`PER_INSTANCE`) and silently skipped every `runcmd` and SSH setup step!

### The Remediation
- Added strict `if exists user-class and option user-class = "iPXE"` gating in `dhcpd.conf` / `kea-dhcp4` plus `Option 93` architecture branching (`0x0007` vs `0x000B` ARM64).
- Integrated **`cloud-init clean --logs --seed`** as the final immutable packer step on golden images and generated unique SHA-256 `instance-id` tokens per bare-metal/VM machine launch.

---

## 6. Netplan / systemd-networkd Handoff & Verification Checklist

During early-boot network provisioning, `cloud-init-local.service` inspects metadata sources (`NoCloud`, `ConfigDrive`, or `EC2`) and renders distribution-specific network configurations *before* `systemd-networkd` or `NetworkManager` acquires interfaces:

1. **Deterministic Interface Pinning**: Instead of relying on kernel enumeration names (`eth0`, `eth1`), `cloud-init` matches interfaces by permanent hardware **`macaddress`** (`match: { macaddress: "52:54:00:ab:cd:ef" }`) inside `/etc/netplan/50-cloud-init.yaml`, isolating the host against PCIe bus renumbering across firmware upgrades.
2. **Netplan Backend Generation**: At `systemd` generator execution time (`/lib/systemd/system-generators/netplan`), `netplan generate` translates YAML stanzas into `/run/systemd/network/10-netplan-*.network` unit files and `udev` `.link` rules before PID 1 enters `network-pre.target`.
3. **Immutable Verification Gates**: Before a freshly provisioned bare-metal node enters any Kubernetes or database cluster pool, automation must assert all three readiness checks:

```bash
# Block until all 4 cloud-init stages finish and exit non-zero on module error
cloud-init status --wait --long

# Inspect exact Netplan YAML -> systemd-networkd unit translation
netplan get
ls -la /run/systemd/network/

# Confirm no fallback seed identity collision across cloned hosts
cat /var/lib/cloud/data/instance-id
```

If `cloud-init status` returns `degraded done` instead of `done`, a `runcmd` or package mirror failure occurred during `modules-final`; inspecting `/var/log/cloud-init-output.log` and `/run/cloud-init/result.json` isolates the failing stage cleanly without guesswork.

