# Day 86: Debian Packaging: `dpkg`, `apt` & `.deb` Archive Internals

Shipping compiled binaries across thousands of Debian and Ubuntu servers requires far more than extracting `.tar.gz` archives into `/usr/local/bin`. Software packages must declare versioned dependency constraints, detect file ownership collisions atomically, safely preserve administrator-edited configuration files across upgrades (`/etc/`), run atomic `preinst`/`postinst`/`prerm`/`postrm` maintainer hook state machines, and verify cryptographic `SHA256` + GPG repository signatures end-to-end. At the foundation sits `dpkg` (the low-level local `.deb` state engine tracking `/var/lib/dpkg/status`) orchestrated by `apt` (Advanced Package Tool, featuring Boolean SAT dependency solving via `libsolv`/EDSP).

---

## 1. Binary Anatomy of a `.deb` Package & Maintainer State Machine

Under the hood, a `.deb` binary archive is not a proprietary container—it is a standard POSIX **`ar(1)` archive** (`!<arch>\n`) containing **exactly three ordered members**:

```text
+---------------------------------------------------------------------------------------------------+
|                           Binary Layout of a Modern .deb File (ar Archive)                        |
+---------------------------------------------------------------------------------------------------+
| Global Magic:  "!<arch>\n"  (8 ASCII bytes)                                                       |
+---------------------------------------------------------------------------------------------------+
| Member 1: debian-binary       | Plain ASCII text: "2.0\n" (Format specification version)          |
+-------------------------------+-------------------------------------------------------------------+
| Member 2: control.tar.zst     | Compressed POSIX tar storing package metadata & hook scripts:    |
|           (or .xz / .gz)      |  - control   (Package, Version, Architecture, Depends, Conflicts) |
|                               |  - md5sums   (Per-file integrity checksums for dpkg --verify)     |
|                               |  - conffiles (Paths under /etc/ preserved across upgrades)        |
|                               |  - preinst / postinst / prerm / postrm (POSIX lifecycle hooks)    |
+-------------------------------+-------------------------------------------------------------------+
| Member 3: data.tar.zst        | Compressed POSIX tar mapped directly to target filesystem root /: |
|           (or .xz / .gz)      |  - ./usr/bin/myservice                                            |
|                               |  - ./etc/myservice/config.conf                                    |
|                               |  - ./lib/systemd/system/myservice.service                         |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
stateDiagram-v2
    [*] --> NotInstalled
    NotInstalled --> Unpacked : dpkg --unpack (preinst install -> extract data.tar)
    Unpacked --> HalfConfigured : postinst configure initiated
    HalfConfigured --> Installed : postinst exits 0 (Package Active)
    HalfConfigured --> HalfConfigured : postinst fails (Fixable via dpkg --configure -a)
    Installed --> HalfInstalled : prerm remove + unlink files (conffiles kept!)
    HalfInstalled --> ConfigFiles : postrm remove exits 0 (Removed, /etc/ retained)
    ConfigFiles --> NotInstalled : dpkg --purge (delete conffiles + postrm purge)
```

---

## 2. Binary Archive Structures & Maintainer File Formats

### A. POSIX `ar(1)` 60-Byte ASCII Member Header (`<ar.h>`)

Every entry inside a `.deb` package begins on an even byte offset (padded with `\n` if previous payload size was odd) with a fixed 60-byte ASCII header parsed directly by `dpkg-deb`:

```c
#include <stdint.h>

#define ARMAG  "!<arch>\n"
#define SARMAG 8
#define ARFMAG "`\n"

/* Standard POSIX System V / BSD 60-byte ar Archive Member Header (<ar.h>) */
struct ar_hdr {
    char ar_name[16]; /* ASCII filename padded right with spaces (e.g. "debian-binary   ") */
    char ar_date[12]; /* Decimal modification timestamp (seconds since Epoch) */
    char ar_uid[6];   /* Decimal owner user ID ("0     ") */
    char ar_gid[6];   /* Decimal owner group ID ("0     ") */
    char ar_mode[8];  /* Octal file mode ("100644  ") */
    char ar_size[10]; /* Decimal payload byte count (up to ~10 GB) */
    char ar_fmag[2];  /* Fixed 2-byte end-of-header magic: "`\n" (0x60, 0x0A) */
}; /* Total Size: exactly 60 bytes */
```

### B. `dpkg` Three-Way Conffile Prompt Matrix & `dpkg` File Database Layout

Unlike ordinary files unpacked directly via `rename(2)`, paths listed in `DEBIAN/conffiles` undergo **3-way hash comparison** stored inside `/var/lib/dpkg/status` (`Conffiles:` field) so upgrades never silently clobber local sysadmin edits:

```c
enum conffile_action {
    CONFFILE_KEEP_LOCAL = 0,   /* User edited /etc/foo.conf AND upstream didn't change -> Keep User */
    CONFFILE_INSTALL_NEW,      /* User NEVER touched /etc/foo.conf AND upstream changed -> Auto-Update */
    CONFFILE_BOTH_UNMODIFIED,  /* Neither changed -> No-op */
    CONFFILE_THREEWAY_CONFLICT /* BOTH user AND maintainer modified -> Prompt (N/Y/D/Z) or .dpkg-dist */
};

struct dpkg_conffile_state {
    const char *path;           /* e.g. "/etc/nginx/nginx.conf" */
    char        base_md5[33];   /* Old packaged version hash saved in /var/lib/dpkg/status */
    char        disk_md5[33];   /* Current hash currently on disk in /etc/ */
    char        new_md5[33];    /* Incoming version hash inside new .deb data.tar */
};
```

---

## 3. Mathematical Formalization: Debian Version Total Ordering, SAT Dependency Resolution & 3-Way Conffiles

### A. Debian Epoch-Upstream-Revision Version Comparison (`dpkg --compare-versions`)
A Debian version string takes the grammar:
$$V = [\text{epoch}:]\,\text{upstream\_version}\,[-\text{debian\_revision}]$$
Comparison parses strings left-to-right alternating between **non-digit runs** and **decimal digit runs**, using two non-standard ASCII ordering axioms essential for pre-releases (`1.0~rc1` < `1.0`):
1. **Tilde `~` Precedence Axiom**: The character `'~'` sorts **strictly before everything—even before the end of a string (empty character)**!
   $$\text{'}\sim\text{'} \prec \emptyset \prec \text{Letters } ([A\text{-}Za\text{-}z]) \prec \text{Punctuation } (\text{e.g. }\text{'+'}, \text{'.'}, \text{'-'} )$$
   Consequently:
   $$\text{2.0}\sim\text{alpha1} \prec \text{2.0}\sim\text{rc1} \prec \text{2.0} \prec \text{2.0+deb12u1}$$
2. **Numeric Substring Evaluation**: Digit segments evaluate numerically (`1.2` < `1.10`) with leading zeros ignored. Epoch defaults to `0` if omitted (`1:1.0` > `99.0`).

### B. 3-Way Conffile Decision Logic ($\mathcal{F}(H_{\text{base}}, H_{\text{disk}}, H_{\text{new}})$)
Let $H_{\text{base}}$ be the MD5/SHA hash originally installed from the prior `.deb`, $H_{\text{disk}}$ be the current hash of `/etc/app.conf` on disk, and $H_{\text{new}}$ be the incoming package's hash:
$$\mathcal{F}(H_{\text{base}}, H_{\text{disk}}, H_{\text{new}}) = \begin{cases} \text{KEEP\_LOCAL (auto)} & \text{if } H_{\text{new}} == H_{\text{base}} \\ \text{INSTALL\_NEW (auto)} & \text{if } H_{\text{disk}} == H_{\text{base}} \land H_{\text{new}} \neq H_{\text{base}} \\ \text{CONFLICT\_PROMPT} & \text{if } H_{\text{disk}} \neq H_{\text{base}} \land H_{\text{new}} \neq H_{\text{base}} \land H_{\text{disk}} \neq H_{\text{new}} \\ \text{CLEAN\_MATCH} & \text{if } H_{\text{disk}} == H_{\text{new}} \end{cases}$$

### C. `apt` Dependency Resolution as Weighted Partial Max-SAT
Let every `(package, version)` candidate be a Boolean variable $x_{p,v} \in \{0, 1\}$. Valid installation state $\mathbf{x}$ must satisfy:
1. **Version Mutual Exclusion (At-Most-One)**: For every package $p$:
   $$\sum_{v \in \text{Versions}(p)} x_{p,v} \le 1$$
2. **Disjunctive Dependency Clauses (`Depends: liba (>= 2.0) | libb`)**: If $x_{p,v} = 1$ requires alternative set $D$:
   $$\neg x_{p,v} \lor \bigvee_{(q,w) \in D} x_{q,w}$$
3. **Conflicts / Breaks Clauses (`Conflicts: oldpkg`)**:
   $$\neg x_{p,v} \lor \neg x_{\text{oldpkg}, w}$$
4. **APT Pin-Priority Optimization**: Subject to all hard CNF clauses above, `apt` maximizes total pin utility minus unwanted removals and installs.

---

## 4. Compilable Systems C Implementation: Direct `.deb` `ar(1)` Header Parser & Verifier

The following self-contained C program parses a real `.deb` file (or generates and reads an in-memory POSIX `ar` archive header), validating the `!<arch>\n` global magic, checking 60-byte `struct ar_hdr` alignment and `ar_fmag`, and printing every member payload offset and size:

```c
/*
 * deb_ar_inspector.c - Direct POSIX ar(1) Header Parser for .deb Archives
 * Compile: gcc -O2 -Wall -Wextra -pthread deb_ar_inspector.c -o deb_ar_inspector
 * Usage:   ./deb_ar_inspector [path/to/package.deb]
 */

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define ARMAG  "!<arch>\n"
#define SARMAG 8
#define ARFMAG "`\n"

struct ar_hdr {
    char ar_name[16];
    char ar_date[12];
    char ar_uid[6];
    char ar_gid[6];
    char ar_mode[8];
    char ar_size[10];
    char ar_fmag[2];
};

static long parse_ar_decimal(const char *field, size_t len) {
    char tmp[32];
    if (len >= sizeof(tmp)) return -1;
    memcpy(tmp, field, len);
    tmp[len] = '\0';
    return strtol(tmp, NULL, 10);
}

static void inspect_memory_deb(const uint8_t *buf, size_t total_len) {
    if (total_len < SARMAG || memcmp(buf, ARMAG, SARMAG) != 0) {
        fprintf(stderr, "Error: Invalid ar archive magic (not a valid .deb)\n");
        return;
    }
    printf("Valid .deb Global Archive Magic detected (8 bytes).\n");

    size_t offset = SARMAG;
    int member_idx = 0;
    while (offset + sizeof(struct ar_hdr) <= total_len) {
        const struct ar_hdr *hdr = (const struct ar_hdr *)(buf + offset);
        if (memcmp(hdr->ar_fmag, ARFMAG, 2) != 0) {
            fprintf(stderr, "Corrupt member header at offset %zu!\n", offset);
            return;
        }
        char name[17];
        memcpy(name, hdr->ar_name, 16);
        name[16] = '\0';
        for (int i = 15; i >= 0 && name[i] == ' '; --i) name[i] = '\0';

        long payload_sz = parse_ar_decimal(hdr->ar_size, 10);
        offset += sizeof(struct ar_hdr);
        printf("  Member #%d: %-20s | Size: %ld bytes | Offset: %zu\n",
               member_idx++, name, payload_sz, offset);

        /* Advance payload + mandatory even-byte alignment padding */
        offset += (size_t)payload_sz;
        if (payload_sz % 2 != 0) offset += 1;
    }
}

int main(int argc, char **argv) {
    if (argc > 1) {
        FILE *fp = fopen(argv[1], "rb");
        if (!fp) { perror("fopen"); return 1; }
        fseek(fp, 0, SEEK_END);
        long fsize = ftell(fp);
        rewind(fp);
        uint8_t *data = malloc((size_t)fsize);
        if (!data || fread(data, 1, (size_t)fsize, fp) != (size_t)fsize) {
            fclose(fp); free(data); return 1;
        }
        fclose(fp);
        inspect_memory_deb(data, (size_t)fsize);
        free(data);
        return 0;
    }

    /* Self-test mode constructing authentic ar(1) .deb prefix with debian-binary member */
    uint8_t sample[8 + 60 + 4];
    memcpy(sample, ARMAG, 8);
    struct ar_hdr hdr;
    memset(&hdr, ' ', sizeof(hdr));
    memcpy(hdr.ar_name, "debian-binary   ", 16);
    memcpy(hdr.ar_date, "1700000000  ", 12);
    memcpy(hdr.ar_uid,  "0     ", 6);
    memcpy(hdr.ar_gid,  "0     ", 6);
    memcpy(hdr.ar_mode, "100644  ", 8);
    memcpy(hdr.ar_size, "4         ", 10);
    memcpy(hdr.ar_fmag, ARFMAG, 2);
    memcpy(sample + 8, &hdr, 60);
    memcpy(sample + 68, "2.0\n", 4);

    inspect_memory_deb(sample, sizeof(sample));
    return 0;
}
```

---

## 5. Production War Story: The Silent Package-Upgrade Outage via `DEBIAN/control` Ownership Overlap & `~` Version Trap

### The Incident
A cloud infrastructure team deployed an internal security agent package `corp-agent_2.1.0-1_amd64.deb` across 3,000 Ubuntu production hosts. Immediately, automated `apt upgrade` jobs failed across 100% of the fleet with `dpkg: error processing archive ... trying to overwrite '/etc/corp/rules.yaml', which is also in package corp-base 1.4.0`. Even worse, emergency rollback scripts attempting `apt install corp-agent=2.0.0~hotfix1` inadvertently downgraded to older builds rather than recognizing hotfix ordering!

### The Investigation & Root Causes
1. **Unowned File Collision**: `corp-agent` relocated `/etc/corp/rules.yaml` from `corp-base` without declaring `Replaces: corp-base (<< 1.5.0)` and `Breaks: corp-base (<< 1.5.0)` in `DEBIAN/control`. `dpkg` enforces strict single-package ownership of every non-directory file path in `/var/lib/dpkg/info/*.list` and aborts unpacking immediately upon path collisions unless explicit `Replaces:` + `Breaks:` handoff is specified.
2. **Tilde Version Comparison Inversion**: The team tagged an urgent emergency release `2.1.0~hotfix1` thinking `~hotfix1` sorted *above* `2.1.0`. Because Debian defines `~` as sorting strictly *before* empty string (`2.1.0~hotfix1 < 2.1.0`), `apt` treated the hotfix as an older pre-release beta and refused to install it without `--allow-downgrades`!
3. **Hostile `chmod 777` `DEBIAN/` Trap**: A build job built `.deb` on a Windows/WSL mount leaving `DEBIAN/postinst` with mode `0777`—causing `dpkg-deb --build` to abort (`control directory has bad permissions 777 (must be >=0755 and <=0775)`).

### The Remediation
- Adopted semantic `+` suffixing (`2.1.0+hotfix1 > 2.1.0`) for urgent backports while reserving `~` exclusively for release candidates (`2.2.0~rc1`).
- Enforced explicit `Replaces:` + `Breaks:` pairs whenever migrating owned file paths across `.deb` packages and verified clean permissions (`0755` for `DEBIAN/`) via `lintian` in CI.
