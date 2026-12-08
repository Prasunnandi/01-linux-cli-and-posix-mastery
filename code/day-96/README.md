# Day 96 Lab: Bare-Metal PXE/TFTP Router & `cloud-init` Boot Engine

## 1. What Are We Building & Why Does It Matter?

Automated provisioning eliminates hand-built servers by booting blank bare-metal NICs over the network (`PXE` + `TFTP` + `iPXE`) and configuring freshly provisioned OS instances on first boot via `cloud-init`. Production provisioning breaks in three classic ways: forgetting `Option 77 == "iPXE"` (causing infinite PXE chainload loops), transferring giant `initramfs` images over tiny `512`-byte lockstep TFTP packets instead of `blksize=1468` / HTTP, and failing to run `cloud-init clean` or rotate `instance-id` before cloning golden VM images.

In this lab, we implement an automated provisioning simulator in pure Python validating PXE architecture routing, RFC 2348 TFTP binary `RRQ` framing and latency calculations, and `cloud-init` stage/semaphore ordering.

---

## 2. Python Concepts for Beginners

### A. NUL-Terminated Variable String Packing in TFTP (`b"\x00"`)

Unlike fixed-width headers, TFTP requests concatenate variable ASCII strings separated by zero bytes (`0x00`). Building packets cleanly with a `bytearray` and unpacking via `.split(b"\x00")` makes multi-option negotiation (`blksize`, `windowsize`) simple and readable.

### B. Multi-Key Per-Instance Semaphore Dictionaries

`cloud-init` prevents destructive scripts from re-running on every reboot by tracking completed modules per `instance_id` inside `/var/lib/cloud/instances/<id>/sem/`. In Python, `Dict[str, Set[str]]` models per-instance semaphores cleanly using `setdefault(instance_id, set())`.

### C. Ordered Stage Execution Loops

Even if modules register in arbitrary order, looping cleanly over `STAGE_ORDER = ["Local", "Network", "Config", "Final"]` guarantees networking configures before metadata fetches run.

---

## 3. Step-by-Step Code Walkthrough

1. **`route_pxe_bootfile()`**:
   - Branches on DHCP Option `93` (`BIOS`, `UEFI x86_64`, `ARM64`) and checks `Option 77 == "iPXE"` first to break recursive `PXE -> iPXE -> PXE` download loops with HTTP URLs.

2. **`TFTPPacketCodec`**:
   - Packs and unpacks RFC 2348 TFTP `RRQ` requests with `blksize=1468` and `windowsize=16`, quantifying why default RFC 1350 (`512B, W=1`) stalls over `5 ms` WAN RTT (`> 800s` vs `< 20s`).

3. **`CloudInitEngine`**:
   - Tracks `ONCE`, `PER_INSTANCE`, and `ALWAYS` execution frequencies, demonstrating why failing to update `instance-id` on cloned VM images skips `ssh_keys` and `runcmd_custom` unless `cloud_init_clean()` and a new ID are supplied.

---

## 4. How to Run & Expected Output

Execute the test script directly from the workspace root:

```bash
python 01-linux-cli-and-posix-mastery/code/day-96/pxe_tftp_and_cloud_init_provisioner.py
```

### Expected Output

```text
=== Testing PXE Arch Routing (Opt 93) & iPXE Chainload Loop Breaker (Opt 77) ===
  [PASS] PXE Option 93 architecture routing & Option 77 infinite-loop guard verified.

=== Testing TFTP RFC 2348 RRQ Encoding & Lockstep Latency Math ===
  [PASS] TFTP RRQ codec verified; OACK blksize/window cut boot transfer 819.9s -> 18.5s.

=== Testing cloud-init Semaphores & Golden-Image Rehydration ===
  [PASS] cloud-init stage ordering, ONCE/PER_INSTANCE semaphores & clean clone verified.

ALL DAY 96 AUTOMATED PROVISIONING TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

### A. `IndexError` Parsing Trailing NUL Byte in `.split(b"\x00")`
- **Cause**: Splitting `"octet\x00".split(b"\x00")` appends an extra trailing empty `b""` element at index `-1`.
- **Fix**: Slice `[:-1]` after splitting on `b"\x00"` cleanly before indexing key-value pairs.

### B. Infinite `ipxe.efi` Boot Loop
- **Cause**: Matching solely on `Option 93` (architecture) without inspecting `Option 77` (`User-Class`).
- **Fix**: Check `Option 77 == "iPXE"` **before** evaluating `Option 93` so booted iPXE clients fetch HTTP boot scripts rather than reloading themselves!

### C. Stale `cloud-init` State Across VM Clones
- **Cause**: Reusing an identical `instance-id` (`iid-001`) when booting new cloned VM instances.
- **Fix**: Rotate `instance-id` dynamically in hypervisor metadata AND execute `cloud-init clean` before imaging.

---

## 6. Beginner Exercises & Challenges

1. **TFTP 16-Bit Block Number Wraparound (`65535 -> 0`)**:
   At `blksize = 1468`, a `96 MiB` `initrd` exceeds 65,535 blocks ($65535 \times 1468 \approx 96.2\text{ MB}$). Implement block-counter wraparound tracking in `TFTPPacketCodec` so `> 100 MB` boot images succeed!

2. **Add Preseed / Autoinstall Disk Partition Validation**:
   Validate incoming cloud-init `autoinstall` storage YAML dictionaries ensuring root `/` size fits physical NVMe disk capacity cleanly before partition creation.

3. **Simulate NoCloud `CIDATA` Volume Discovery**:
   Build a precedence resolver preferring local `CIDATA` ISO metadata over remote EC2 IMDS (`169.254.169.254`) when provisioning air-gapped bare-metal racks.
