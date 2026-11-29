"""
Day 68: OverlayFS Layered Filesystem, Whiteout & Copy-on-Write Simulator
Pure Python standard library implementation of union mount filesystems.
Simulates lowerdir (read-only), upperdir (read-write), workdir (staging),
Copy-on-Write (CoW) on file modification, and whiteout character nodes (char 0:0).
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple


@dataclass
class OverlayEntry:
    """Represents a file or directory inside an OverlayFS layer."""
    name: str
    content: Optional[str] = None  # None indicates directory
    is_dir: bool = False
    is_whiteout: bool = False      # True if character device with major 0, minor 0
    is_opaque: bool = False        # True if trusted.overlay.opaque attribute is set


class OverlayFsEngine:
    """Simulates a multi-layer union mount filesystem."""

    def __init__(self, lower_layers: List[Dict[str, OverlayEntry]]):
        # lower_layers ordered from top to bottom (index 0 is highest lower layer)
        self.lower_layers = lower_layers
        self.upper_layer: Dict[str, OverlayEntry] = {}
        self.work_layer: Dict[str, OverlayEntry] = {}

    def lookup(self, path: str) -> Optional[OverlayEntry]:
        """
        Resolves a file path across merged layers.
        Precedence: upperdir -> lower_layers[0] -> lower_layers[1] ...
        Whiteout in upperdir masks entries in lower layers!
        """
        # 1. Check upper layer
        if path in self.upper_layer:
            entry = self.upper_layer[path]
            if entry.is_whiteout:
                return None  # Masked / deleted!
            return entry

        # 2. Check lower layers in order
        for lower in self.lower_layers:
            if path in lower:
                entry = lower[path]
                if entry.is_whiteout:
                    return None
                return entry

        return None

    def read_file(self, path: str) -> Optional[str]:
        """Reads content of a file from the merged view."""
        entry = self.lookup(path)
        if entry and not entry.is_dir and not entry.is_whiteout:
            return entry.content
        return None

    def write_file(self, path: str, content: str) -> None:
        """
        Writes or modifies a file.
        Executes Copy-on-Write (CoW): writes are committed ONLY to upperdir!
        """
        # Write directly to upper layer
        self.upper_layer[path] = OverlayEntry(name=path, content=content, is_dir=False)

    def delete_file(self, path: str) -> bool:
        """
        Deletes a file.
        If file exists in lowerdir, creates a whiteout (char 0:0) in upperdir!
        """
        # Check if file exists anywhere
        exists_in_lower = any(path in lower for lower in self.lower_layers)
        exists_in_upper = path in self.upper_layer and not self.upper_layer[path].is_whiteout

        if not exists_in_lower and not exists_in_upper:
            return False  # File not found

        if exists_in_upper and not exists_in_lower:
            # Only in upper -> simple remove
            del self.upper_layer[path]
            return True

        # Exists in lower -> MUST create a whiteout node in upper to mask it
        self.upper_layer[path] = OverlayEntry(name=path, is_whiteout=True)
        return True

    def list_merged_dir(self) -> List[str]:
        """Returns all visible filenames in the merged root view."""
        visible: Set[str] = set()
        masked: Set[str] = set()

        # Upper layer overrides
        for path, entry in self.upper_layer.items():
            if entry.is_whiteout:
                masked.add(path)
            else:
                visible.add(path)

        # Lower layers
        for lower in self.lower_layers:
            for path, entry in lower.items():
                if path not in masked and path not in visible:
                    visible.add(path)

        return sorted(list(visible))


def main():
    print("=================================================================")
    print("Testing Day 68: OverlayFS Whiteout & Copy-on-Write Simulator")
    print("=================================================================")

    # 1. Setup Lower Layer (Base OS Image)
    lower_base = {
        "etc/hosts": OverlayEntry(name="etc/hosts", content="127.0.0.1 localhost\n"),
        "bin/sh": OverlayEntry(name="bin/sh", content="ELF_SHELL_BINARY"),
        "usr/lib/libc.so": OverlayEntry(name="usr/lib/libc.so", content="ELF_LIBC_BINARY"),
    }

    engine = OverlayFsEngine(lower_layers=[lower_base])

    # 2. Verify initial merged read-only view
    assert engine.read_file("etc/hosts") == "127.0.0.1 localhost\n"
    assert engine.read_file("bin/sh") == "ELF_SHELL_BINARY"
    assert engine.list_merged_dir() == ["bin/sh", "etc/hosts", "usr/lib/libc.so"]
    print("[PASS] Initial merged view correctly reflects lower layer content.")

    # 3. Modify existing file (Copy-on-Write to upper layer)
    engine.write_file("etc/hosts", "127.0.0.1 localhost\n10.0.0.1 container-host\n")
    # Verify upperdir has the modified copy
    assert "etc/hosts" in engine.upper_layer
    assert engine.upper_layer["etc/hosts"].content == "127.0.0.1 localhost\n10.0.0.1 container-host\n"
    # Verify lower layer remains 100% untouched and immutable!
    assert lower_base["etc/hosts"].content == "127.0.0.1 localhost\n"
    print("[PASS] Copy-on-Write (CoW) verified: Upper layer modified, lower layer immutable.")

    # 4. Create new file (Written directly to upper layer)
    engine.write_file("var/log/app.log", "Started service\n")
    assert "var/log/app.log" in engine.upper_layer
    assert engine.read_file("var/log/app.log") == "Started service\n"
    print("[PASS] New file created exclusively in upper layer.")

    # 5. Delete a file that exists in the lower layer (Whiteout creation)
    assert engine.delete_file("bin/sh") is True
    assert "bin/sh" in engine.upper_layer
    assert engine.upper_layer["bin/sh"].is_whiteout is True
    # Merged view must no longer see bin/sh!
    assert engine.read_file("bin/sh") is None
    assert "bin/sh" not in engine.list_merged_dir()
    # But lower layer still retains the original binary
    assert "bin/sh" in lower_base
    print("[PASS] Whiteout (char 0:0) successfully masked lower layer file from merged view.")

    print("\nALL DAY 68 OVERLAYFS TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
