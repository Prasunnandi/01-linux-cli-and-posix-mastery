# Day 63: User Namespaces & Rootless Containers

User namespaces (`CLONE_NEWUSER`) represent the pinnacle of Linux security isolation. They allow a process to hold root privileges (UID 0, GID 0) and full Linux capabilities within a localized namespace, while simultaneously mapping to an unprivileged, non-root user (e.g., UID 1000) on the host system. This mechanism enables "rootless containers"—eliminating the devastating threat of container breakout attacks leading to host root compromise. This masterclass examines user namespace internals, subuid/subgid mapping, kernel capability scoping, and security boundaries.

---

## 1. Architectural Principles of User Namespaces

Historically, root privilege in Linux was absolute. If an attacker exploited a vulnerability in a daemon running as UID 0 inside a container, they escaped with UID 0 privileges on the host kernel, enabling immediate modification of disk partitions, kernel memory, and network hardware.

User namespaces invert this relationship through bidirectional identifier translation:
1. **Inside the Container**: The process runs as UID 0 (`root`), can chown files, set up network bridges, install packages, and call system calls requiring capabilities.
2. **Outside on the Host**: The kernel translates all operations to an unprivileged UID (e.g., UID 100000). If the process breaks out of the container filesystem, it cannot write to host `/etc/passwd`, access other users' files, or modify raw devices.

Unlike all other namespaces, **`CLONE_NEWUSER` requires zero root privileges to create**. Any unprivileged user can execute `unshare(CLONE_NEWUSER)` to gain root within their private domain.

---

## 2. Kernel C Data Structures: `struct user_namespace`

The user namespace descriptor (`include/linux/user_namespace.h`) maintains the hierarchy and translation tables:

```c
struct user_namespace {
    struct uid_gid_map  uid_map;          /* Local UID -> Host UID translation */
    struct uid_gid_map  gid_map;          /* Local GID -> Host GID translation */
    struct user_namespace *parent;        /* Parent user namespace */
    int                 level;            /* Nesting depth */
    kuid_t              owner;            /* Host UID of the namespace creator */
    kgid_t              group;            /* Host GID of the namespace creator */
    struct ns_common    ns;               /* Common namespace metadata */
    unsigned long       flags;            /* State and security flags */
    atomic_t            count;            /* Active reference counter */
} __attribute__((aligned(sizeof(void *))));
```

### The UID/GID Map Table: `struct uid_gid_map`
```c
#define UID_GID_MAP_MAX_BASE_EXTENTS 5

struct uid_gid_extent {
    u32 first;                            /* First ID in inner namespace */
    u32 lower_first;                      /* First ID in parent/outer namespace */
    u32 count;                            /* Range length */
};

struct uid_gid_map {
    u32 nr_extents;                       /* Number of mapping ranges */
    struct uid_gid_extent extent[UID_GID_MAP_MAX_BASE_EXTENTS];
};
```

### Structural Alignment & Translation Mechanics
When a process inside a user namespace performs a filesystem check (e.g., `stat()` or `open()`), the kernel invokes `make_kuid()`:
- It iterates through `extent[0..nr_extents-1]`.
- If `inner_uid >= extent[i].first` and `inner_uid < extent[i].first + extent[i].count`, it computes:
  $$	ext{host\_uid} = 	ext{extent}[i].	ext{lower\_first} + (	ext{inner\_uid} - 	ext{extent}[i].	ext{first})$$
- If no mapping matches, the kernel maps the access to the overflow UID (`/proc/sys/kernel/overflowuid`, typically `65534` / `nobody`).

---

## 3. Mathematical UID/GID Linear Mapping Equations

Consider an enterprise container host configuring subuids from `/etc/subuid`:
```text
developer:100000:65536
```
This grants user `developer` (Host UID 1000) an allocation of 65,536 subordinate IDs starting at 100,000.

### The Linear Mapping Transformation
Let $x \in [0, 65535]$ be the UID inside the container. The mapping function $f: U_{	ext{container}} 	o U_{	ext{host}}$ is defined piecewise:

$$f(x) = egin{cases}
1000 & 	ext{if } x = 0 \quad (	ext{Container root maps to developer}) \
100000 + (x - 1) & 	ext{if } 1 \le x < 65536 \quad (	ext{Container users map to subuids}) \
65534 & 	ext{otherwise} \quad (	ext{Unmapped fallback to nobody})
\end{cases}$$

### Inverse Security Bound
Let $A$ be the set of critical host system UIDs:
$$A = \{0, 1, \dots, 999\} \quad (	ext{root, bin, daemon, sys, etc.})$$

The user namespace mapping satisfies the **Strong Isolation Guarantee** if and only if:
$$	ext{Range}(f) \cap A = \emptyset$$

Because $1000 
otin A$ and $orall x \ge 1, f(x) \ge 100000 \implies f(x) 
otin A$, an attacker inside the container holding full internal capabilities cannot execute privileged actions against host system resources.

---

## 4. Writing `/proc/[pid]/uid_map` & `gid_map`

Setting up mappings follows strict security constraints enforced by the kernel:
1. `uid_map` and `gid_map` can be written **exactly once**. Subsequent writes fail with `EPERM`.
2. To write `gid_map` without root privileges, the process must first disable setgroups by writing `"deny"` to `/proc/[pid]/setgroups`.
3. The helper utilities `newuidmap` and `newgidmap` are setuid-root binaries that inspect `/etc/subuid` and `/etc/subgid` to safely configure multiple ID extents for unprivileged users.

```bash
# Standard 1-to-1 mapping via raw shell:
echo "0 1000 1" > /proc/$$/uid_map
echo "deny" > /proc/$$/setgroups
echo "0 1000 1" > /proc/$$/gid_map
```

---

## 5. Compilable C Implementation: Unprivileged User Namespace Creator

The following program creates a user namespace, sets up UID mapping, and demonstrates becoming root (UID 0) inside without requiring any host privileges.

Compile with: `gcc -O2 -Wall -Wextra rootless_userns.c -o rootless_userns`

```c
#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <fcntl.h>
#include <string.h>
#include <sys/wait.h>

static void update_map(const char *mapping, const char *map_file) {
    int fd = open(map_file, O_WRONLY);
    if (fd < 0) {
        perror("open map file");
        exit(EXIT_FAILURE);
    }
    if (write(fd, mapping, strlen(mapping)) != (ssize_t)strlen(mapping)) {
        perror("write map file");
        close(fd);
        exit(EXIT_FAILURE);
    }
    close(fd);
}

static void deny_setgroups(void) {
    int fd = open("/proc/self/setgroups", O_WRONLY);
    if (fd >= 0) {
        const char *deny = "deny";
        write(fd, deny, strlen(deny));
        close(fd);
    }
}

int main(void) {
    uid_t real_uid = getuid();
    gid_t real_gid = getgid();

    printf("[Host] Starting as real UID = %d, GID = %d
", real_uid, real_gid);

    /* Unshare User and Mount namespaces without root! */
    if (unshare(CLONE_NEWUSER | CLONE_NEWNS) != 0) {
        perror("unshare(CLONE_NEWUSER)");
        return EXIT_FAILURE;
    }

    /* Map container UID 0 to host real_uid */
    char map_buf[64];
    snprintf(map_buf, sizeof(map_buf), "0 %d 1
", real_uid);
    update_map(map_buf, "/proc/self/uid_map");

    deny_setgroups();
    snprintf(map_buf, sizeof(map_buf), "0 %d 1
", real_gid);
    update_map(map_buf, "/proc/self/gid_map");

    printf("[Inside Namespace] Effective UID = %d, GID = %d
", geteuid(), getegid());
    if (geteuid() == 0) {
        printf("[Success] We are now UID 0 (root) inside the user namespace!
");
        printf("[Security] However, the host kernel restricts our access to real UID %d.
", real_uid);
    }

    return EXIT_SUCCESS;
}
```

---

## 6. Production Post-Mortem: The runC Container Escape (CVE-2019-5736)

In February 2019, security researchers discovered **CVE-2019-5736**, a critical vulnerability in `runc` affecting Docker, Kubernetes, and containerd.

### The Attack Mechanism
When an administrator attached to a running container (`docker exec`), runc spawned a process inside the container. A malicious container could:
1. Overwrite the host `runc` binary itself by accessing `/proc/self/exe`.
2. Once the host `runc` binary was overwritten with an attacker payload, the next container invocation executed arbitrary code as host root!

### Why Rootless Containers Neutralized CVE-2019-5736
Systems utilizing user namespaces (Rootless Docker, Podman) were **completely immune** to this vulnerability:
- Although the attacker had UID 0 inside the container, their process was mapped to Host UID 100000.
- When `/proc/self/exe` attempted to open `/usr/bin/runc` for writing on the host, the kernel performed a standard VFS DAC check:
  `host_uid (100000) != owner (0)`
- The write failed immediately with `EACCES` (Permission Denied). Rootless containers successfully defended the host infrastructure without requiring emergency patching.
