# Day 89: Custom Kernel Compilation: `Kconfig`, `make menuconfig` & `Kbuild`

Building a custom Linux kernel (`bzImage` on `x86_64`, `Image` on `aarch64`) unlocks specialized kernel subsystems—enabling `CONFIG_DEBUG_INFO_BTF` for CO-RE eBPF, stripping bloated hardware drivers for minimal microVMs, tuning `CONFIG_HZ_1000` tick rates, or backporting security patches before distribution maintainers ship updates. Unlike ordinary application builds, the Linux kernel runs its own custom domain-specific dependency engine: **Kconfig** (three-valued **Tristate logic** `n`/`m`/`y` backed by a Boolean SAT resolver enforcing `depends on` and `select` reverse-dependencies) integrated directly with **Kbuild** (`obj-$(CONFIG_...)`, `autoconf.h` preprocessor macros, `vmlinux` ELF linking, out-of-tree `.ko` signing, and `initramfs` rootfs bootstrapping).

---

## 1. Architectural Pipeline: From `Kconfig` Tree to `vmlinux` + `initramfs`

Configuring and building a kernel tree executes a three-stage declarative graph:

```text
+---------------------------------------------------------------------------------------------------+
|                        Linux Kernel Configuration & Kbuild Pipeline                               |
+---------------------------------------------------------------------------------------------------+
| Stage 1: Kconfig Configuration (make menuconfig / defconfig / localmodconfig / olddefconfig)      |
|  - Reads hierarchical Kconfig files across arch/, drivers/, net/, fs/.                            |
|  - Evaluates Tristate algebra {n=0, m=1, y=2} across `depends on` and `select`.                  |
|  - Outputs flat `.config` key-value file (CONFIG_BPF_SYSCALL=y, CONFIG_NF_TABLES=m).              |
+---------------------------------------------------------------------------------------------------+
| Stage 2: Syncconfig Header Generation (include/generated/autoconf.h + auto.conf)                 |
|  - `auto.conf`: Included directly into Kbuild Makefiles (drives obj-y vs obj-m vs skipped).       |
|  - `autoconf.h`: Included globally by C compiler (-include autoconf.h -> IS_ENABLED() macros).    |
+---------------------------------------------------------------------------------------------------+
| Stage 3: Kbuild Recursive Compilation, Modpost & Compressed Boot Image                            |
|  - obj-y objects merge into `built-in.a` -> `vmlinux` (raw uncompressed kernel ELF) -> bzImage.   |
|  - obj-m objects link via `scripts/mod/modpost` into loadable `.ko` modules + `modules.dep`.      |
|  - Optional `gen_init_cpio` embeds early boot drivers inside `initramfs` for `/` root mount.      |
+---------------------------------------------------------------------------------------------------+
```

```mermaid
flowchart LR
    A["Kconfig Tree + existing .config"] -->|"make olddefconfig / menuconfig"| B[".config (y / m / n values)"]
    B -->|"scripts/kconfig/conf --syncconfig"| C["auto.conf (Make vars)<br/>+ autoconf.h (C #defines)"]
    C -->|"Kbuild obj-y"| D["built-in.a -> vmlinux ELF -> bzImage"]
    C -->|"Kbuild obj-m + modpost"| E["*.ko Kernel Modules<br/>+ PKCS#7 X.509 Signature"]
```

---

## 2. Linux Kernel C Structures, Macros & Module ABI Structures

### A. Kernel Compile-Time Config Testing Macros (`<linux/kconfig.h>`)

Inside kernel `.c` files, C code cannot safely write `#ifdef CONFIG_FOO` alone—because if `CONFIG_FOO=m` (built as a loadable `.ko` module), `autoconf.h` defines `#define CONFIG_FOO_MODULE 1` instead of `#define CONFIG_FOO 1`! Kernel developers therefore rely on three-valued Kconfig C macros (`IS_ENABLED()`, `IS_BUILTIN()`, `IS_MODULE()`):

```c
/* Simplified <linux/kconfig.h> bit-trick evaluating y, m, and n safely in C */
#define __ARG_PLACEHOLDER_1 0,
#define __take_second_arg(__ignored, val, ...) val

#define __is_defined(x)         ___is_defined(x)
#define ___is_defined(val)      ____is_defined(__ARG_PLACEHOLDER_##val)
#define ____is_defined(arg1_or_junk) __take_second_arg(arg1_or_junk 1, 0)

/* True if built-in (=y) */
#define IS_BUILTIN(option) __is_defined(option)

/* True if compiled as loadable module (=m) */
#define IS_MODULE(option)  __is_defined(option##_MODULE)

/* True if EITHER built-in (=y) OR loadable module (=m) */
#define IS_ENABLED(option) (IS_BUILTIN(option) || IS_MODULE(option))
```

### B. Loadable Kernel Module Metadata & `vermagic` ABI Guard (`struct modversion_info`)

When compiling modules with `CONFIG_MODVERSIONS=y`, `modpost` embeds CRC checksums of exported kernel symbol signatures (`EXPORT_SYMBOL_GPL`) inside `.modinfo` and `__versions` sections so loading an incompatible `.ko` compiled against mismatched headers fails cleanly with `Invalid module format` instead of corrupting kernel memory:

```c
#include <stdint.h>

#define MODULE_NAME_LEN (64 - sizeof(unsigned long))

/* Embedded inside __versions ELF section of every signed .ko module */
struct modversion_info {
    uint64_t crc;                    /* 32/64-bit genksyms ABI hash of C prototype */
    char     name[MODULE_NAME_LEN];  /* Kernel symbol name (e.g. "printk", "alloc_skb") */
};

/* Kernel Module Signature PKCS#7 Footer (`scripts/sign-file.c`, struct module_signature) */
struct module_signature {
    uint8_t  algo;        /* Public-key crypto algorithm (0 = RSA) */
    uint8_t  hash;        /* Hash algorithm (4 = SHA256, 6 = SHA512) */
    uint8_t  id_type;     /* Identifier type (2 = PKEY_ID_PKCS7) */
    uint8_t  signer_len;  /* Deprecated in PKCS#7 */
    uint8_t  key_id_len;  /* Deprecated in PKCS#7 */
    uint8_t  __pad[3];
    uint32_t sig_len;     /* Big-Endian length of appended PKCS#7 signature payload */
} __attribute__((packed)); /* Followed by magic "~Module signature appended~\n" */
```

---

## 3. Mathematical Formalization: Kconfig Tristate Kleene Algebra & Dependency Safety

### A. Three-Valued Tristate Lattice ($\mathcal{T} = \{0, 1, 2\}$)
Unlike pure Boolean configuration tools, Kconfig operates over the total order:
$$n \; (0, \text{Disabled}) \prec m \; (1, \text{Loadable Module}) \prec y \; (2, \text{Built-in to vmlinux})$$
Logical operators over tristate values $a, b \in \{0, 1, 2\}$ follow **Kleene strong three-valued logic** generalized cleanly via min/max arithmetic:
$$\neg a = 2 - a \qquad \text{(Note: } \neg m = 2 - 1 = m\text{!)}$$
$$a \land b = \min(a, b) \qquad \text{and} \qquad a \lor b = \max(a, b)$$

Notice the architectural beauty of $a \land b = \min(a, b)$: if driver $X$ depends on bus subsystem $Y$ (`depends on Y`), and $Y$ is compiled as a loadable module ($Y = m = 1$), then driver $X$ **cannot** be built into core `vmlinux` ($X = y = 2$)—because `vmlinux` boots before root filesystem `.ko` modules exist! Thus, Kconfig enforces the upper-bound constraint:
$$v(X) \le v(\text{Depends}(X))$$
So when $Y = m$, Kconfig mathematically restricts $X \in \{n, m\}$!

### B. The `select` Reverse-Dependency Hazard
While `depends on D` safely lowers the maximum allowable bound of symbol $S$, **`select D`** forces a lower bound onto target $D$:
$$v(D) \ge v(S)$$
Crucially, `select` **bypasses `D`'s own `depends on` visibility checks**! If module $A$ uses `select CRYPTO_GCM` while $CRYPTO\_GCM$ has `depends on NET && CRYPTO_AEAD`, selecting $A$ forces `CRYPTO_GCM=y` even if `NET=n`, generating an **uncompilable `.config`** with undefined linker errors! Kernel policy (`Documentation/kbuild/kconfig-language.rst`) strictly forbids using `select` on user-visible symbols carrying non-trivial dependencies.

### C. `localmodconfig` Footprint Reduction Model
Default distribution `.config` files compile $\sim 5,000+$ drivers ($T_{\text{allyes}} \approx 45\text{ min}$ compile). Inspecting currently loaded kernel modules via `/proc/modules` ($M_{\text{loaded}}$) alongside hardware `MODALIAS` matches sets:
$$\text{Active} = \text{EssentialCore} \cup \Big\{m \in \text{TristateSymbols} \;\big|\; m \in M_{\text{loaded}}\Big\}$$
shrinking build work by $> 90\%$ while preserving 100% hardware compatibility on the target host.

---

## 4. Compilable Systems C Implementation: Kernel Configuration & `IS_ENABLED` Evaluator

The following C program demonstrates the exact preprocessor expansion of `autoconf.h` (`IS_ENABLED()`, `IS_BUILTIN()`, `IS_MODULE()`) across simulated kernel configuration builds (`y` vs `m` vs `n`) and parses real `.config` tristate lines safely:

```c
/*
 * kconfig_probe.c - Compilable Linux Kconfig IS_ENABLED() Macro & .config Evaluator
 * Compile: gcc -O2 -Wall -Wextra -pthread kconfig_probe.c -o kconfig_probe
 */

#include <stdio.h>
#include <string.h>

/* Simulated autoconf.h state for two kernel subsystems: */
/* Suppose CONFIG_NET_EBPF_JIT=y (built-in) and CONFIG_TEST_KMOD_MODULE=1 (=m module) */
#define CONFIG_NET_EBPF_JIT 1
#define CONFIG_TEST_KMOD_MODULE 1
/* CONFIG_LEGACY_FLOPPY is unset (=n) */

#define __ARG_PLACEHOLDER_1 0,
#define __take_second_arg(__ignored, val, ...) val
#define __is_defined(x)         ___is_defined(x)
#define ___is_defined(val)      ____is_defined(__ARG_PLACEHOLDER_##val)
#define ____is_defined(arg1_or_junk) __take_second_arg(arg1_or_junk 1, 0)

#define IS_BUILTIN(option) __is_defined(option)
#define IS_MODULE(option)  __is_defined(option##_MODULE)
#define IS_ENABLED(option) (IS_BUILTIN(option) || IS_MODULE(option))

static int parse_kconfig_tristate(const char *line, char *key_out, size_t max_k) {
    if (strncmp(line, "# CONFIG_", 9) == 0 && strstr(line, "is not set")) {
        sscanf(line + 2, "%127s", key_out);
        key_out[max_k - 1] = '\0';
        return 0; /* 'n' */
    }
    const char *eq = strchr(line, '=');
    if (!eq) return -1;
    size_t len = (size_t)(eq - line);
    if (len >= max_k) len = max_k - 1;
    memcpy(key_out, line, len);
    key_out[len] = '\0';
    if (eq[1] == 'y') return 2;
    if (eq[1] == 'm') return 1;
    return -1;
}

int main(void) {
    printf("Kconfig C Macro Resolution:\n");
    printf("  CONFIG_NET_EBPF_JIT -> builtin=%d module=%d enabled=%d\n",
           IS_BUILTIN(CONFIG_NET_EBPF_JIT),
           IS_MODULE(CONFIG_NET_EBPF_JIT),
           IS_ENABLED(CONFIG_NET_EBPF_JIT));

    printf("  CONFIG_TEST_KMOD    -> builtin=%d module=%d enabled=%d\n",
           IS_BUILTIN(CONFIG_TEST_KMOD),
           IS_MODULE(CONFIG_TEST_KMOD),
           IS_ENABLED(CONFIG_TEST_KMOD));

    printf("  CONFIG_LEGACY_FLOPPY-> builtin=%d module=%d enabled=%d\n\n",
           IS_BUILTIN(CONFIG_LEGACY_FLOPPY),
           IS_MODULE(CONFIG_LEGACY_FLOPPY),
           IS_ENABLED(CONFIG_LEGACY_FLOPPY));

    const char *sample_lines[] = {
        "CONFIG_BPF_SYSCALL=y",
        "CONFIG_OVERLAY_FS=m",
        "# CONFIG_INFINIBAND is not set"
    };
    const char *names[] = {"n (0)", "m (1)", "y (2)"};

    printf("Parsed .config Tristate Entries:\n");
    for (size_t i = 0; i < 3; ++i) {
        char sym[128];
        int val = parse_kconfig_tristate(sample_lines[i], sym, sizeof(sym));
        if (val >= 0 && val <= 2) {
            printf("  %-24s => %s\n", sym, names[val]);
        }
    }
    return 0;
}
```

---

## 5. Production War Story: The Custom Kernel Storage Blackout (`=m` Missing from `initramfs`) & Secure Boot Rejection

### The Incident
An engineering team compiled a custom low-latency Linux `6.8` kernel with `CONFIG_PREEMPT=y` and custom NVMe tuning for their high-frequency storage fleet. After deploying the newly compiled `bzImage` and running `reboot`, **100% of upgraded servers dropped into the `(initramfs)` emergency shell**, printing:
`ALERT! UUID=a481... does not exist. Dropping to a shell!`

### The Investigation & Root Causes
1. **Built-in vs. Module Mistake (`=m` vs `=y`)**: The engineer used `make localmodconfig`, which configured the cloud hypervisor's NVMe/VirtIO block driver (`CONFIG_VIRTIO_BLK=m`) and `ext4` root filesystem (`CONFIG_EXT4_FS=m`) as **modules (`m`)** rather than built-in (`y`). Worse, they installed `bzImage` manually into `/boot/` without regenerating `initramfs` (`dracut` / `update-initramfs -u -k <ver>`), so the kernel booted cleanly yet lacked any storage driver to mount `/` and load `.ko` files from `/lib/modules/`!
2. **PKCS#7 Signing Key Lockout (`CONFIG_MODULE_SIG_FORCE`)**: On hosts with UEFI Secure Boot enabled, the kernel verified `.ko` signatures using an auto-generated ephemeral private key (`certs/signing_key.pem`) destroyed when the ephemeral CI build container exited—preventing hot-patch drivers from ever loading (`Operation not permitted`)!
3. **`CONFIG_SYSTEM_TRUSTED_KEYS` Cert Missing Failure**: Using an Ubuntu distribution `.config` verbatim inside vanilla upstream `make -j$(nproc)` failed cleanly at final `vmlinux` link because `debian/canonical-certs.pem` doesn't exist in upstream Linus git trees!

### The Remediation
- Cleared distribution-specific `CONFIG_SYSTEM_TRUSTED_KEYS=""` and `CONFIG_SYSTEM_REVOCATION_KEYS=""`, compiled root-mount drivers (`VIRTIO_BLK`, `NVME`, `EXT4_FS`) strictly built-in (`=y`), automated `make modules_install && make install` (triggering `initramfs` hooks), and managed persistent out-of-tree X.509 MOK signing keys safely.
