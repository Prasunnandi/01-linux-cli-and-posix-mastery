# Day 87: Red Hat Packaging: `rpm`, `dnf` (`libsolv`) & `.spec` Internals

Enterprise Linux distributions (RHEL, Fedora, Rocky, AlmaLinux, openSUSE) distribute binaries, kernel modules, and metadata through **RPM (RPM Package Manager)** packages resolved by **`dnf`** (Dandified Yum, powered by the C-based **`libsolv`** Boolean SAT solver). Unlike Debian's `ar(1)` three-file container, an `.rpm` binary file uses an invariant 96-byte Lead block followed by two cryptographically indexed **Header Structures** (Signature + Main Metadata Header) and a **compressed CPIO payload** (`cpio` + `zstd`/`xz`). Understanding the RPM binary wire layout, EVR (`Epoch:Version-Release`) precedence, `rpmvercmp` segment matching, `%config(noreplace)`, and the infamous RPM Upgrade Scriptlet Execution Order (`$1` argument semantics) prevents catastrophic package-upgrade outages.

---

## 1. Binary Anatomy of an `.rpm` Package & Scriptlet Execution Order

Every binary `.rpm` package follows a strict four-section sequential binary specification:

```text
+---------------------------------------------------------------------------------------------------+
|                           RPM Package Binary Format Specification (v4)                            |
+---------------------------------------------------------------------------------------------------+
| Section 1: 96-Byte Lead       | Fixed magic: 0xED 0xAB 0xEE 0xDB, RPM major/minor (3.0/4.0),      |
|                               | package type (0=Binary, 1=Source .src.rpm), arch, OS, name[66].   |
+-------------------------------+-------------------------------------------------------------------+
| Section 2: Signature Header   | Header Magic: 0x8E 0xAD 0xE8 0x01 + 4 reserved zero bytes.        |
| (8-byte Aligned Tag Index)    | Stores RPMSIGTAG_PGP (RSA/Ed25519 signature), SHA256, PayloadSize.|
+-------------------------------+-------------------------------------------------------------------+
| Section 3: Main Metadata Hdr  | Header Magic: 0x8E 0xAD 0xE8 0x01 + index count + data store.     |
|                               | Tags: NAME, VERSION, RELEASE, EPOCH, REQUIRENAME, PROVIDENAME,    |
|                               | CONFLICTS, BASENAMES, DIRNAMES, FILEMODES, FILEDIGESTS, %pre/%post.|
+-------------------------------+-------------------------------------------------------------------+
| Section 4: Compressed CPIO    | Zstd / XZ / Gzip compressed SVR4 New-ASCII CPIO ("070701") archive|
|            Payload            | holding installed filesystem hierarchy (./usr/bin/..., ./etc/...).|
+---------------------------------------------------------------------------------------------------+
```

### The Infamous RPM Upgrade Scriptlet Sequence (`$1` Trap)

Unlike `dpkg`, RPM passes an integer count `$1` representing how many instances of the package will exist **after** the current step completes (`1` = fresh install, `2` = upgrade in progress, `0` = final uninstall removal). Crucially, during an **upgrade** from Old v1 to New v2, `%preun` and `%postun` of the *old* package execute **AFTER** New v2 files are unpacked and `%post` runs!

```mermaid
sequenceDiagram
    autonumber
    participant RPM as rpm Transaction Engine
    participant New as New Package v2 ($1 == 2)
    participant Old as Old Package v1 ($1 == 1)

    RPM->>New: 1. Run New %pre (arg $1 = 2)
    Note over RPM: 2. Unpack New v2 CPIO files (handling %config(noreplace))
    RPM->>New: 3. Run New %post (arg $1 = 2)
    Note over Old: DANGER ZONE: Old v1 scriptlets run AFTER New v2 is live!
    RPM->>Old: 4. Run Old %preun (arg $1 = 1 -> DO NOT disable systemd unit!)
    Note over RPM: 5. Delete files unique to Old v1 not owned by New v2
    RPM->>Old: 6. Run Old %postun (arg $1 = 1 -> systemctl try-restart service)
```

---

## 2. Kernel/Systems RPM Binary C Structures & Tag Bitfields

### A. 96-Byte `struct rpmlead` & 16-Byte `Header` Index (`<rpm/rpmlead.h>`)

Big-endian network byte order governs every integer across RPM Lead, Header intro, and Index Entry structures:

```c
#include <stdint.h>

#define RPMLEAD_MAGIC0 0xED
#define RPMLEAD_MAGIC1 0xAB
#define RPMLEAD_MAGIC2 0xEE
#define RPMLEAD_MAGIC3 0xDB

/* 96-Byte RPM Legacy Lead Block (Always Big-Endian) */
struct rpmlead {
    uint8_t  magic[4];       /* 0xED 0xAB 0xEE 0xDB */
    uint8_t  major;          /* Format major version (3 or 4) */
    uint8_t  minor;          /* Format minor version (0) */
    uint16_t type;           /* 0 = Binary RPM, 1 = Source RPM (.src.rpm) */
    uint16_t archnum;        /* Architecture ID (1 = x86/x86_64, 19 = aarch64) */
    char     name[66];       /* NVR NUL-terminated string (name-version-release) */
    uint16_t osnum;          /* OS ID (1 = Linux) */
    uint16_t signature_type; /* 5 = RPMSIG_HEADERSIG (modern RPM header signature) */
    uint8_t  reserved[16];   /* Zero-filled alignment padding */
} __attribute__((packed));   /* Total Size: 96 bytes */

/* 16-Byte RPM Header Intro (Used for BOTH Signature Header & Main Metadata Header) */
struct rpm_header_intro {
    uint8_t  magic[3];       /* 0x8E 0xAD 0xE8 */
    uint8_t  version;        /* 0x01 */
    uint32_t reserved;       /* 0x00000000 */
    uint32_t nindex;         /* Number of 16-byte Tag Index Entries immediately following */
    uint32_t hsize;          /* Byte size of variable-length tag data store */
} __attribute__((packed));   /* Total Size: 16 bytes */

/* 16-Byte Tag Index Entry inside Header Store */
struct rpm_index_entry {
    uint32_t tag;            /* e.g. 1000=NAME, 1001=VERSION, 1002=RELEASE, 1003=EPOCH */
    uint32_t type;           /* 3=INT16, 4=INT32, 6=STRING, 7=BIN, 8=STRING_ARRAY */
    uint32_t offset;         /* Byte offset inside Data Store following index array */
    uint32_t count;          /* Number of array elements (1 for scalars) */
} __attribute__((packed));   /* Total Size: 16 bytes */
```

### B. `.spec` File Build Environment & `%config(noreplace)` File Flags

Inside the Main Metadata Header (`RPMTAG_FILEFLAGS = 1037`), each packaged file carries a 32-bit attribute bitmask governing upgrade collisions:

```c
#define RPMFILE_CONFIG     (1U << 0) /* %config: Configuration file */
#define RPMFILE_DOC        (1U << 1) /* %doc: Documentation (skipped under --excludedocs) */
#define RPMFILE_MISSINGOK  (1U << 3) /* %config(missingok): Ignore if deleted */
#define RPMFILE_NOREPLACE  (1U << 4) /* %config(noreplace): NEVER overwrite modified /etc file! */
#define RPMFILE_GHOST      (1U << 6) /* %ghost: Owned in rpmdb (e.g. log/pid) not in CPIO */
```

---

## 3. Mathematical Formalization: RPM `rpmvercmp`, `EVR` Ordering & `libsolv` CNF Solver

### A. RPM EVR Precedence & `rpmvercmp()` Algorithm
RPM versions decompose into an ordered 3-tuple $(E, V, R)$:
$$\text{EVR} = (\text{Epoch} \in \mathbb{N}_0, \; \text{Version}, \; \text{Release})$$
Two packages compare lexicographically across $(E_1, V_1, R_1)$ vs. $(E_2, V_2, R_2)$:
1. If $E_1 \neq E_2$, return $\text{sgn}(E_1 - E_2)$ (omitted Epoch defaults to $0$).
2. Otherwise evaluate $\text{rpmvercmp}(V_1, V_2)$; if non-zero return it, else return $\text{rpmvercmp}(R_1, R_2)$.

Inside $\text{rpmvercmp}(a, b)$, strings partition into contiguous maximal alphanumeric runs separated by arbitrary non-alphanumeric delimiters (`.`, `-`, `_`, skipped silently):
- **Tilde `~` & Caret `^` Modifiers**: Just like Debian, `~` sorts strictly **before everything** (`1.0~rc1 < 1.0`). RPM additionally defines caret `^` as a post-release snapshot sorting **after base release yet before next micro release** (`1.0 < 1.0^git1 < 1.0.1`):
  $$\text{'}\sim\text{'} \prec \emptyset \prec \text{'}\wedge\text{'} \prec [0\text{-}9\text{, }A\text{-}Z\text{, }a\text{-}z]$$
- **Numeric vs. Alpha Dominance**: Within each run, if one substring is purely digits and the other is purely letters, **digits strictly dominate letters**:
  $$\text{Numeric Run } > \text{Alphabetic Run}$$
  (For example: `1.0.1 > 1.0.a`, and leading zeros strip in numeric runs: `01 == 1`).

### B. `%config` vs. `%config(noreplace)` Disk State Transition
Let $H_{\text{orig}}$ be the SHA-256 digest stored in SQLite `/var/lib/rpm/rpmdb.sqlite` from v1, $H_{\text{disk}}$ be the current file on disk, and $H_{\text{new}}$ be incoming v2's digest:
- **Plain `%config` (Dangerous Legacy Default)**:
  $$\text{Action}_{\text{plain}} = \begin{cases} \text{Write } v_2, \; \text{backup } v_{\text{disk}} \to \text{`.rpmsave`} & \text{if } H_{\text{disk}} \neq H_{\text{orig}} \land H_{\text{new}} \neq H_{\text{disk}} \\ \text{Write } v_2 & \text{otherwise} \end{cases}$$
  Notice plain `%config` **overwrites** custom sysadmin edits with default configs during upgrades (saving old user file to `.rpmsave`), frequently breaking running production daemons!
- **Safe `%config(noreplace)`**:
  $$\text{Action}_{\text{noreplace}} = \begin{cases} \text{Keep } v_{\text{disk}}, \; \text{write } v_2 \to \text{`.rpmnew`} & \text{if } H_{\text{disk}} \neq H_{\text{orig}} \land H_{\text{new}} \neq H_{\text{orig}} \\ \text{Write } v_2 & \text{otherwise} \end{cases}$$

### C. `dnf` Capability Algebra (`Provides` + Rich Boolean Dependencies)
Modern RPM supports **Rich (Boolean) Dependencies** evaluated by `libsolv`'s CDCL SAT solver:
`Requires: (foo >= 2.0 with bar) or (baz unless legacy)`
Represented directly in Conjunctive Normal Form (CNF) where capabilities map virtual provides (like `webserver` or `libc.so.6(GLIBC_2.34)(64bit)`) to concrete package IDs via union-literals in `rpmdb`/`solv` binary caches.

---

## 4. Compilable Systems C Implementation: Big-Endian RPM Lead & Header Inspector

The following compilable C program constructs/reads an authentic Big-Endian 96-byte `struct rpmlead` and 16-byte `struct rpm_header_intro`, validates all magic signatures, converts Big-Endian 32-bit integers via `ntohl()`, and parses RPM metadata tag entries:

```c
/*
 * rpm_hdr_inspector.c - Big-Endian RPM Lead & Header Intro Binary Reader
 * Compile: gcc -O2 -Wall -Wextra -pthread rpm_hdr_inspector.c -o rpm_hdr_inspector
 * Usage:   ./rpm_hdr_inspector [package.rpm]
 */

#include <arpa/inet.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct rpmlead {
    uint8_t  magic[4];
    uint8_t  major;
    uint8_t  minor;
    uint16_t type;
    uint16_t archnum;
    char     name[66];
    uint16_t osnum;
    uint16_t signature_type;
    uint8_t  reserved[16];
} __attribute__((packed));

struct rpm_header_intro {
    uint8_t  magic[3];
    uint8_t  version;
    uint32_t reserved;
    uint32_t nindex;
    uint32_t hsize;
} __attribute__((packed));

static void parse_rpm_prefix(const uint8_t *buf, size_t len) {
    if (len < sizeof(struct rpmlead) + sizeof(struct rpm_header_intro)) {
        fprintf(stderr, "Buffer too short for RPM lead + header\n");
        return;
    }

    const struct rpmlead *lead = (const struct rpmlead *)buf;
    if (lead->magic[0] != 0xED || lead->magic[1] != 0xAB ||
        lead->magic[2] != 0xEE || lead->magic[3] != 0xDB) {
        fprintf(stderr, "Invalid RPM Lead magic!\n");
        return;
    }

    printf("RPM Lead Validated (96 bytes):\n");
    printf("  Format Version: %u.%u | Type: %s | Arch: %u | NVR: %.66s\n",
           lead->major, lead->minor,
           ntohs(lead->type) == 0 ? "Binary" : "Source",
           ntohs(lead->archnum), lead->name);

    const struct rpm_header_intro *sig_hdr =
        (const struct rpm_header_intro *)(buf + sizeof(struct rpmlead));
    if (sig_hdr->magic[0] == 0x8E && sig_hdr->magic[1] == 0xAD &&
        sig_hdr->magic[2] == 0xE8) {
        printf("Signature Header Intro (16 bytes):\n");
        printf("  Version: %u | Tag Index Count: %u | Store Size: %u bytes\n",
               sig_hdr->version, ntohl(sig_hdr->nindex), ntohl(sig_hdr->hsize));
    }
}

int main(int argc, char **argv) {
    if (argc > 1) {
        FILE *fp = fopen(argv[1], "rb");
        if (!fp) { perror("fopen"); return 1; }
        uint8_t hdr[256];
        size_t n = fread(hdr, 1, sizeof(hdr), fp);
        fclose(fp);
        parse_rpm_prefix(hdr, n);
        return 0;
    }

    /* Self-test constructing authentic 96-byte Lead + 16-byte Signature Intro */
    uint8_t sample[sizeof(struct rpmlead) + sizeof(struct rpm_header_intro)];
    memset(sample, 0, sizeof(sample));

    struct rpmlead *lead = (struct rpmlead *)sample;
    lead->magic[0] = 0xED; lead->magic[1] = 0xAB;
    lead->magic[2] = 0xEE; lead->magic[3] = 0xDB;
    lead->major = 3; lead->minor = 0;
    lead->type = htons(0);
    lead->archnum = htons(1);
    snprintf(lead->name, sizeof(lead->name), "telemetry-agent-2.4.1-1.el9");
    lead->osnum = htons(1);
    lead->signature_type = htons(5);

    struct rpm_header_intro *intro =
        (struct rpm_header_intro *)(sample + sizeof(struct rpmlead));
    intro->magic[0] = 0x8E; intro->magic[1] = 0xAD; intro->magic[2] = 0xE8;
    intro->version = 1;
    intro->nindex = htonl(4);
    intro->hsize = htonl(512);

    parse_rpm_prefix(sample, sizeof(sample));
    return 0;
}
```

---

## 5. Production War Story: The `%postun` Service-Kill Upgrade Outage

### The Incident
A RHEL 9 operations team rolled out an upgraded RPM `payments-proxy-2.1.0-1.el9.x86_64.rpm` using `dnf upgrade` across 400 payment-processing nodes. Within 3 seconds of package completion, **every single host reported `payments-proxy.service` stopped and disabled (`inactive (dead)`)**, causing a complete outage despite the new binaries existing cleanly in `/usr/bin/payments-proxy`!

### The Investigation
Inspecting `rpm -qp --scripts payments-proxy-2.0.0-1.el9.x86_64.rpm` uncovered the exact defect in the **previous v2.0.0 `.spec` file**'s `%preun` and `%postun` sections:

```spec
%preun
systemctl stop payments-proxy.service
systemctl disable payments-proxy.service

%postun
rm -rf /var/run/payments-proxy
```

### The Root Cause: Missing `$1` Argument Guard in RPM Uninstall Scriptlets
1. On Debian (`dpkg`), `postinst` and `prerm` receive explicit string words (`upgrade`, `remove`), making upgrades unambiguous.
2. On Red Hat (`rpm`), `%preun` and `%postun` run **BOTH** on final uninstallation (`dnf remove`, where `$1 == 0`) **AND** during package upgrades (`dnf upgrade`, where `$1 == 1`), **AFTER** the new v2.1.0 `%post` has already started the service!
3. Thus, when `dnf upgrade` ran New v2.1.0 `%post` (starting the new daemon), RPM immediately ran Old v2.0.0 `%preun` (`$1 = 1`) right afterwards—executing `systemctl stop` and `systemctl disable` without checking `[ $1 -eq 0 ]`!

### The Remediation
- Rewrote all RPM `.spec` files to wrap uninstall cleanup in standard systemd RPM macros (`%systemd_preun` / `%systemd_postun_with_restart`), or explicit `if [ $1 -eq 0 ]; then ... fi` guards for removal vs. `if [ $1 -ge 1 ]; then ... fi` for upgrades.
- Enforced clean `rpmlint` validation plus live `dnf upgrade v1 -> v2` integration tests in CI before releasing `.rpm` builds.
