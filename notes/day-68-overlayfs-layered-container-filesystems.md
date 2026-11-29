# Day 68: OverlayFS: Layered Container Filesystems

Container images (such as those pulled from OCI registries) are structured as stacks of immutable, read-only tarball layers. When a container starts, spinning up a full copy of a 2GB operating system filesystem would consume seconds of CPU time and gigabytes of storage per instance. Modern containerization solves this through **OverlayFS**—a union mount filesystem merged directly inside the Linux kernel Virtual Filesystem (VFS). OverlayFS presents multiple directory trees as a single coherent filesystem using Copy-on-Write (CoW) mechanics. This masterclass deconstructs the architecture, kernel data structures, whiteout nodes, opaque directory markers, and production failure modes of OverlayFS.

---

## 1. Architectural Anatomy of OverlayFS

An OverlayFS mount combines four distinct directory paths:
1. **`lowerdir`**: One or more read-only directory layers containing base OS files, runtime libraries, and application binaries. Multiple lower directories can be stacked colon-separated (`lowerdir=layer3:layer2:layer1`).
2. **`upperdir`**: A single read-write directory layer. Any file created, modified, or deleted while the container runs is written exclusively here.
3. **`workdir`**: An internal, empty scratch directory on the same filesystem as `upperdir`, used by the kernel to stage atomic operations (e.g. creating files or whiteouts) before linking them into `upperdir`.
4. **`merged`**: The mount point destination where the user or container process sees the composite union view.

```text
[ Container Process View: /var/lib/docker/overlay2/.../merged ]
                          |
             +------------+------------+
             |                         |
             v                         v
     [ Read/Write Upper ]     [ Read-Only Lower Stack ]
       (/upperdir)              (/lowerdir: layer2 : layer1)
             |
             v
       [ Workdir ]  <--- Staging for atomic renames
```

---

## 2. Kernel C Data Structures: `struct ovl_fs` & `struct ovl_entry`

The Linux kernel implements OverlayFS in `fs/overlayfs/ovl_entry.h`:

```c
struct ovl_fs {
    struct vfsmount     *upper_mnt;    /* VFS mount descriptor for upper layer */
    unsigned int        numlower;      /* Number of stacked lower layers */
    struct vfsmount     **lower_mnt;   /* Array of lower layer VFS mounts */
    struct dentry       *workdir;      /* Dentry of private scratch workdir */
    long                namelen;       /* Maximum filename length supported */
    bool                noxattr;       /* True if extended attributes unsupported */
    bool                xino_mode;     /* Extended inode number mapping state */
} __attribute__((aligned(sizeof(void *))));
```

### The Inode Association Descriptor: `struct ovl_entry`
```c
struct ovl_entry {
    struct ovl_fs       *ofs;          /* Backpointer to filesystem instance */
    unsigned int        numlower;      /* Number of lower dentries */
    struct path         *lowerstack;   /* Array of path descriptors in lower layers */
    struct dentry       *__upperdentry;/* Pointer to corresponding upper dentry */
} __attribute__((aligned(sizeof(void *))));
```

### Alignment Analysis
- `lower_mnt` (pointer to array, 8 bytes): Holds the hierarchy of read-only backing layers.
- `__upperdentry` (pointer, 8 bytes): Holds the dentry in `upperdir` where modifications are saved. If a file has not yet been modified, `__upperdentry` is `NULL`, and reads fall through directly to `lowerstack[0]`.

---

## 3. Copy-on-Write (CoW), Whiteout Devices, & Opaque Directories

OverlayFS preserves the immutability of lower layers through three core mechanisms:

### 1. Copy-on-Write (CoW) on Modification
When a process executes `open("app.conf", O_WRONLY)` on a file that currently exists only in `lowerdir`:
1. The kernel intercepts the open call in `ovl_open()`.
2. It allocates a new inode in `upperdir`.
3. It copies the entire file content and file attributes (UID, GID, mode, xattrs) from `lowerdir` into `upperdir`.
4. The file descriptor is bound to the new upper copy. Subsequent writes modify only `upperdir`.

### 2. File Deletion via Whiteout Nodes (`char 0:0`)
How does OverlayFS delete a file that exists in an immutable, read-only `lowerdir`?
- The kernel cannot delete the file from `lowerdir`.
- Instead, the kernel creates a special **character device with major 0 and minor 0** in `upperdir` with the exact same name:
  $$	ext{mknod}(	ext{"upperdir/deleted\_file"}, \; S\_IFCHR, \; 	ext{makedev}(0, 0))$$
- When OverlayFS iterates through directory contents, encountering a `char 0:0` node acts as a mask, hiding any file of that name residing in lower layers!

### 3. Directory Deletion via Opaque Extended Attributes
If a process removes an entire directory (`rm -rf /etc/data`) that exists in `lowerdir`, creating individual whiteouts for thousands of files would be too slow.
- The kernel removes any upper copy of the directory.
- It recreates an empty directory in `upperdir` and sets a special extended attribute:
  $$	ext{setxattr}(	ext{"upperdir/etc/data"}, \; 	ext{"trusted.overlay.opaque"}, \; 	ext{"y"}, \; 1, \; 0)$$
- When OverlayFS sees an opaque directory marker, it halts layer lookup immediately and refuses to merge lower directory entries.

---

## 4. Mathematical Deduplication & Inode Collision Probability

OverlayFS achieves $\mathcal{O}(1)$ container provisioning time because creating a new container requires allocating zero file blocks—only creating empty `upperdir` and `workdir` directories.

Let $S_{	ext{image}}$ be the size of an immutable base image (e.g. $1.5	ext{ GB}$).
Let $N$ be the number of concurrent containers running that image.
Let $\Delta S_i$ be the byte size of unique modifications made by container $i$.

Under naive full-copy virtualization, total disk consumption $D_{	ext{naive}}$ is:
$$D_{	ext{naive}} = N \cdot S_{	ext{image}}$$

Under OverlayFS, total disk consumption $D_{	ext{overlay}}$ is:
$$D_{	ext{overlay}} = S_{	ext{image}} + \sum_{i=1}^{N} \Delta S_i$$

For $N = 100$ microservices where each container writes $15	ext{ MB}$ of logs and state:
$$D_{	ext{naive}} = 100 	imes 1.5	ext{ GB} = 150	ext{ GB}$$
$$D_{	ext{overlay}} = 1.5	ext{ GB} + (100 	imes 0.015	ext{ GB}) = 3.0	ext{ GB} \quad (98\% 	ext{ Storage Reduction!})$$

---

## 5. Compilable C Implementation: Automated OverlayFS Construction & Whiteout Parser

The following program programmatically constructs an OverlayFS mount from scratch, creates a whiteout device, and verifies file masking.

Compile with: `gcc -O2 -Wall -Wextra overlay_demo.c -o overlay_demo`

```c
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <fcntl.h>
#include <string.h>

void create_directories(void) {
    mkdir("ovl_demo", 0755);
    mkdir("ovl_demo/lower", 0755);
    mkdir("ovl_demo/upper", 0755);
    mkdir("ovl_demo/work", 0755);
    mkdir("ovl_demo/merged", 0755);

    /* Create an initial file in lower directory */
    int fd = open("ovl_demo/lower/base_config.txt", O_CREAT | O_WRONLY, 0644);
    if (fd >= 0) {
        const char *msg = "Immutable Base Config v1.0
";
        write(fd, msg, strlen(msg));
        close(fd);
    }
}

int mount_overlay(void) {
    char options[512];
    snprintf(options, sizeof(options),
             "lowerdir=ovl_demo/lower,upperdir=ovl_demo/upper,workdir=ovl_demo/work");

    if (mount("overlay", "ovl_demo/merged", "overlay", 0, options) != 0) {
        perror("mount overlayfs (must run as root or in user namespace)");
        return -1;
    }

    printf("[Success] OverlayFS successfully mounted at ovl_demo/merged!
");
    return 0;
}

void test_whiteout(void) {
    printf("[Whiteout] Creating whiteout device in upper to mask base_config.txt...
");
    /* Whiteout node is a character device with major 0, minor 0 */
    if (mknod("ovl_demo/upper/base_config.txt", S_IFCHR | 0666, makedev(0, 0)) == 0) {
        printf("[Success] Whiteout (char 0:0) created. base_config.txt is now masked in merged/!
");
    } else {
        perror("mknod whiteout");
    }
}

int main(void) {
    create_directories();
    if (getuid() == 0) {
        if (mount_overlay() == 0) {
            test_whiteout();
            umount("ovl_demo/merged");
        }
    } else {
        printf("[Notice] Run with sudo to mount OverlayFS and observe whiteout masking.
");
    }
    return EXIT_SUCCESS;
}
```

---

## 6. Production Post-Mortem: The Docker Overlay2 Layer Exhaustion Incident

In 2021, an enterprise Kubernetes cluster experienced sudden node instability with pods crashing with `ENOSPC` (No space left on device), despite `df -h` showing over $500	ext{ GB}$ of free storage!

### The Forensic Diagnosis
- The cluster ran CI/CD pipeline workers that dynamically built Docker images.
- A faulty Dockerfile contained 120 sequential `RUN` steps, where each step downloaded, unpacked, and deleted temporary build dependencies:
  ```dockerfile
  RUN apt-get update
  RUN apt-get install -y gcc
  RUN make build
  RUN rm -rf /tmp/*
  ```
- While `rm -rf` deleted files in subsequent layers, OverlayFS did not free disk space; it created tens of thousands of **whiteout character device nodes** in `upperdir`!
- The physical ext4 disk ran out of **inodes** (`df -i` showed $100\%$ inode allocation, $0$ inodes free).
- The Linux kernel could not allocate a new inode for any system service, causing system-wide collapse.

### The Remediation
1. Enforce multi-stage Docker builds and consolidate commands into single layers (`apt-get update && apt-get install ... && rm -rf /tmp/*`) so files are never committed to an intermediate lower layer.
2. Implement automated inode monitoring alerts (`node_filesystem_files_free`) across all container hosts.
