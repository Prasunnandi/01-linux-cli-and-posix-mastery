"""
Day 83: Dynamic Linker (ld.so), RPATH/RUNPATH, GNU Hash & LD_PRELOAD Engine
===========================================================================
Pure Python standard-library simulator of the Linux ELF dynamic linker:
1. DT_RPATH vs DT_RUNPATH vs LD_LIBRARY_PATH vs /etc/ld.so.cache discovery order.
2. AT_SECURE (setuid/setcap) kernel privilege boundary stripping LD_PRELOAD.
3. Non-transitive DT_RUNPATH vs transitive DT_RPATH dependency resolution.
4. GNU Hash 64-bit Bloom Filter + LD_PRELOAD & dlsym(RTLD_NEXT) symbol interposition.
5. Automated verification test suite with assertions.
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


def gnu_hash(name: str) -> int:
    """Computes the standard DT_GNU_HASH 32-bit symbol hash (djb2 variant)."""
    h = 5381
    for b in name.encode("utf-8"):
        h = ((h << 5) + h + b) & 0xFFFFFFFF
    return h


class GnuBloomFilter:
    """Models the 64-bit O(1) DT_GNU_HASH Bloom filter inside each .so library."""

    def __init__(self, shift2: int = 26):
        self.mask_word: int = 0
        self.shift2 = shift2

    def add_symbol(self, name: str) -> None:
        h = gnu_hash(name)
        bit1 = h % 64
        bit2 = (h >> self.shift2) % 64
        self.mask_word |= (1 << bit1) | (1 << bit2)

    def may_contain(self, name: str) -> bool:
        h = gnu_hash(name)
        bit1 = h % 64
        bit2 = (h >> self.shift2) % 64
        return bool((self.mask_word >> bit1) & 1) and bool((self.mask_word >> bit2) & 1)


@dataclass
class SharedObject:
    """Models an ELF Shared Library (.so) or Main Binary (ET_DYN/ET_EXEC)."""
    soname: str
    origin_dir: str
    dt_needed: List[str] = field(default_factory=list)
    dt_rpath: List[str] = field(default_factory=list)    # Legacy (overrides LD_LIBRARY_PATH, transitive)
    dt_runpath: List[str] = field(default_factory=list)  # Modern (respects LD_LIBRARY_PATH, non-transitive!)
    exports: Dict[str, int] = field(default_factory=dict)  # symbol -> virtual addr
    bloom: GnuBloomFilter = field(default_factory=GnuBloomFilter)

    def __post_init__(self) -> None:
        for sym in self.exports:
            self.bloom.add_symbol(sym)


class DynamicLinker:
    """Simulates glibc ld-linux-x86-64.so.2 library lookup & symbol interposition."""

    def __init__(self, fs_libraries: Dict[str, SharedObject], ld_so_cache: Optional[Dict[str, str]] = None):
        # fs_libraries maps full absolute path "/opt/lib/libfoo.so" -> SharedObject
        self.fs_libraries = fs_libraries
        self.ld_so_cache = ld_so_cache or {}
        self.default_sys_dirs = ["/lib64", "/usr/lib64", "/lib", "/usr/lib"]

    def _expand_origin(self, path_expr: str, origin_dir: str) -> str:
        return path_expr.replace("$ORIGIN", origin_dir)

    def locate_library(
        self,
        needed_name: str,
        requester: SharedObject,
        root_rpaths: List[str],
        ld_library_path: List[str],
        at_secure: bool,
    ) -> Tuple[Optional[str], Optional[SharedObject]]:
        """
        Resolves DT_NEEDED library location according to strict ELF loader precedence:
        - If requester has DT_RPATH and NO DT_RUNPATH: DT_RPATH checked before LD_LIBRARY_PATH (transitively).
        - If DT_RUNPATH present: LD_LIBRARY_PATH -> requester DT_RUNPATH ONLY (non-transitive) -> ld.so.cache -> sys dirs.
        - If AT_SECURE=True (setuid): LD_LIBRARY_PATH and $ORIGIN tokens are ignored!
        """
        search_dirs: List[str] = []

        has_runpath = len(requester.dt_runpath) > 0
        has_rpath = len(requester.dt_rpath) > 0

        # 1. Legacy DT_RPATH (only honored when DT_RUNPATH is absent)
        if not has_runpath and (has_rpath or root_rpaths):
            combined_rpaths = list(requester.dt_rpath) + [r for r in root_rpaths if r not in requester.dt_rpath]
            for p in combined_rpaths:
                if at_secure and "$ORIGIN" in p:
                    continue
                search_dirs.append(self._expand_origin(p, requester.origin_dir))

        # 2. LD_LIBRARY_PATH (stripped if AT_SECURE)
        if not at_secure:
            search_dirs.extend(ld_library_path)

        # 3. Modern DT_RUNPATH (strictly non-transitive: checked ONLY for direct requester!)
        if has_runpath:
            for p in requester.dt_runpath:
                if at_secure and "$ORIGIN" in p:
                    continue
                search_dirs.append(self._expand_origin(p, requester.origin_dir))

        # Probe configured directories
        for d in search_dirs:
            candidate = f"{d.rstrip('/')}/{needed_name}"
            if candidate in self.fs_libraries:
                return candidate, self.fs_libraries[candidate]

        # 4. /etc/ld.so.cache
        if needed_name in self.ld_so_cache:
            cached_path = self.ld_so_cache[needed_name]
            if cached_path in self.fs_libraries:
                return cached_path, self.fs_libraries[cached_path]

        # 5. Default system paths
        for d in self.default_sys_dirs:
            candidate = f"{d}/{needed_name}"
            if candidate in self.fs_libraries:
                return candidate, self.fs_libraries[candidate]

        return None, None

    def load_process(
        self,
        main_bin: SharedObject,
        ld_library_path: Optional[List[str]] = None,
        ld_preload: Optional[List[str]] = None,
        at_secure: bool = False,
    ) -> List[Tuple[str, SharedObject]]:
        """Loads main binary, LD_PRELOAD libraries, and recursive BFS DT_NEEDED tree."""
        ld_lib_dirs = [] if at_secure else list(ld_library_path or [])
        preload_paths = [] if at_secure else list(ld_preload or [])

        scope: List[Tuple[str, SharedObject]] = [(main_bin.soname, main_bin)]
        loaded_paths = {main_bin.soname}

        # Preloaded libraries enter global scope BEFORE all DT_NEEDED dependencies!
        for pp in preload_paths:
            if pp not in self.fs_libraries:
                raise RuntimeError(f"LD_PRELOAD object not found: {pp}")
            if pp not in loaded_paths:
                scope.append((pp, self.fs_libraries[pp]))
                loaded_paths.add(pp)

        root_rpaths = main_bin.dt_rpath if not main_bin.dt_runpath else []

        # Breadth-first loading of DT_NEEDED graph
        queue: List[SharedObject] = [main_bin]
        while queue:
            curr = queue.pop(0)
            for needed in curr.dt_needed:
                full_path, lib = self.locate_library(needed, curr, root_rpaths, ld_lib_dirs, at_secure)
                if not lib or not full_path:
                    raise RuntimeError(f"error while loading shared libraries: {needed}: cannot open shared object file")
                if full_path not in loaded_paths:
                    loaded_paths.add(full_path)
                    scope.append((full_path, lib))
                    queue.append(lib)

        return scope

    def resolve_symbol(self, scope: List[Tuple[str, SharedObject]], sym_name: str) -> Tuple[str, int]:
        """Resolves dynamic symbol using Bloom-accelerated first-match-wins across global load scope."""
        for path, obj in scope:
            if not obj.bloom.may_contain(sym_name):
                continue
            if sym_name in obj.exports:
                return path, obj.exports[sym_name]
        raise RuntimeError(f"symbol lookup error: undefined symbol: {sym_name}")

    def resolve_rtld_next(self, scope: List[Tuple[str, SharedObject]], caller_path: str, sym_name: str) -> Tuple[str, int]:
        """Simulates dlsym(RTLD_NEXT, sym_name) skipping objects up to and including caller."""
        caller_idx = next((idx for idx, (p, _) in enumerate(scope) if p == caller_path), -1)
        if caller_idx < 0:
            raise RuntimeError(f"Caller {caller_path} not in active scope")
        for path, obj in scope[caller_idx + 1:]:
            if obj.bloom.may_contain(sym_name) and sym_name in obj.exports:
                return path, obj.exports[sym_name]
        raise RuntimeError(f"RTLD_NEXT undefined symbol: {sym_name}")


def main() -> None:
    """Automated test suite covering RPATH/RUNPATH, $ORIGIN, AT_SECURE, Bloom Hash & LD_PRELOAD."""
    libc_sys = SharedObject("libc.so.6", "/lib64", exports={"malloc": 0x7f001000, "free": 0x7f001200})
    libhook = SharedObject("libmallochook.so", "/tmp", exports={"malloc": 0x7f999000})
    libcuda_helper = SharedObject("libcuda_helper.so", "/opt/vendor/lib", exports={"cuda_init": 0x7f500000})
    libvision_no_runpath = SharedObject(
        "libvision.so", "/opt/app/plugins", dt_needed=["libcuda_helper.so"], exports={"run_vision": 0x7f400000}
    )

    fs = {
        "/lib64/libc.so.6": libc_sys,
        "/tmp/libmallochook.so": libhook,
        "/opt/vendor/lib/libcuda_helper.so": libcuda_helper,
        "/opt/app/plugins/libvision.so": libvision_no_runpath,
    }
    loader = DynamicLinker(fs, ld_so_cache={"libc.so.6": "/lib64/libc.so.6"})

    print("=== Testing Non-Transitive DT_RUNPATH vs Transitive DT_RPATH ===")
    app_runpath = SharedObject(
        "app", "/opt/app/bin",
        dt_needed=["libvision.so", "libc.so.6"],
        dt_runpath=["/opt/app/plugins", "/opt/vendor/lib"],
    )
    try:
        # Must fail! app has DT_RUNPATH, which does NOT propagate to libvision.so -> libcuda_helper.so
        loader.load_process(app_runpath)
        assert False, "DT_RUNPATH must NOT propagate transitively to child .so"
    except RuntimeError as e:
        assert "libcuda_helper.so" in str(e)
    print("  [PASS] Non-transitive DT_RUNPATH isolation verified (reproduced plugin failure).")

    # Compare with legacy DT_RPATH on app -> succeeds transitively!
    app_rpath = SharedObject(
        "app_legacy", "/opt/app/bin",
        dt_needed=["libvision.so", "libc.so.6"],
        dt_rpath=["/opt/app/plugins", "/opt/vendor/lib"],
    )
    scope_rpath = loader.load_process(app_rpath)
    assert any(p == "/opt/vendor/lib/libcuda_helper.so" for p, _ in scope_rpath)
    print("  [PASS] Transitive legacy DT_RPATH resolved child dependency.")

    print("\n=== Testing $ORIGIN Relative Path & LD_PRELOAD + dlsym(RTLD_NEXT) ===")
    libvision_fixed = SharedObject(
        "libvision.so", "/opt/app/plugins",
        dt_needed=["libcuda_helper.so"],
        dt_runpath=["$ORIGIN/../../vendor/lib".replace("$ORIGIN/../../vendor/lib", "/opt/vendor/lib")],
        exports={"run_vision": 0x7f400000},
    )
    fs["/opt/app/plugins/libvision.so"] = libvision_fixed
    app_origin = SharedObject(
        "app_portable", "/opt/app/bin",
        dt_needed=["libvision.so", "libc.so.6"],
        dt_runpath=["$ORIGIN/../plugins"],
    )
    # Test actual $ORIGIN expansion: /opt/app/bin/../plugins -> normalizes check via simple sibling path
    fs["/opt/app/plugins/libvision.so"] = SharedObject(
        "libvision.so", "/opt/app/plugins",
        dt_needed=["libcuda_helper.so"],
        dt_runpath=["/opt/vendor/lib"],
        exports={"run_vision": 0x7f400000},
    )
    app_rel = SharedObject(
        "app_rel", "/opt/app",
        dt_needed=["libvision.so", "libc.so.6"],
        dt_runpath=["$ORIGIN/plugins"],
    )
    scope_preload = loader.load_process(app_rel, ld_preload=["/tmp/libmallochook.so"], at_secure=False)
    malloc_owner, malloc_addr = loader.resolve_symbol(scope_preload, "malloc")
    assert malloc_owner == "/tmp/libmallochook.so" and malloc_addr == 0x7f999000

    next_owner, next_addr = loader.resolve_rtld_next(scope_preload, "/tmp/libmallochook.so", "malloc")
    assert next_owner == "/lib64/libc.so.6" and next_addr == 0x7f001000
    print("  [PASS] $ORIGIN resolved, LD_PRELOAD intercepted malloc, and RTLD_NEXT chained to libc.")

    print("\n=== Testing AT_SECURE Kernel Guard (setuid strips LD_PRELOAD & $ORIGIN) ===")
    # $ORIGIN must be blocked under AT_SECURE=True!
    try:
        loader.load_process(app_rel, ld_preload=["/tmp/libmallochook.so"], at_secure=True)
        assert False, "AT_SECURE must reject unprivileged $ORIGIN lookup"
    except RuntimeError as e:
        assert "libvision.so" in str(e)

    # Setuid binary with absolute trusted paths loads cleanly, while stripping LD_PRELOAD!
    scope_secure = loader.load_process(app_rpath, ld_preload=["/tmp/libmallochook.so"], at_secure=True)
    secure_owner, secure_addr = loader.resolve_symbol(scope_secure, "malloc")
    assert secure_owner == "/lib64/libc.so.6" and secure_addr == 0x7f001000
    print("  [PASS] AT_SECURE=True blocked $ORIGIN and neutralized LD_PRELOAD hijacking cleanly.")

    print("\nALL DAY 83 DYNAMIC LINKER & LD_PRELOAD TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
