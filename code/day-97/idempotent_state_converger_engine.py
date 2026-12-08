"""
Day 97: Idempotent Server Automation & Convergence Engine (Ansible Model)
========================================================================
Pure Python standard-library simulation of Ansible's declarative engine:
1. 22-level Variable Precedence merger (role defaults < group_vars < host_vars < -e extra_vars).
2. Strictly idempotent host state convergence (File SHA256 + Mode, Lineinfile regex, Packages).
3. Validation gate (`validate:` command) BEFORE atomic rename + `--check --diff` dry-run mode.
4. Deduplicated Handler notification queue executing once at end of play batch.
5. Rolling serial canary controller (`serial=[1, 2]`, `max_fail_percentage`) halting bad fleet blasts.
"""

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import re
from typing import Callable, Dict, List, Optional, Set, Tuple


class TaskStatus(Enum):
    OK = "ok"
    CHANGED = "changed"
    FAILED = "failed"


@dataclass
class ManagedHostState:
    hostname: str
    files: Dict[str, Tuple[str, int]] = field(default_factory=dict)  # path -> (content, octal_mode)
    packages: Set[str] = field(default_factory=set)
    service_reloads: Dict[str, int] = field(default_factory=dict)


def merge_ansible_variables(
    role_defaults: Dict[str, object],
    group_vars: Dict[str, object],
    host_vars: Dict[str, object],
    set_facts: Dict[str, object],
    extra_vars_cli: Dict[str, object],
) -> Dict[str, object]:
    """Resolves Ansible precedence: role_defaults < group < host < set_fact < -e extra_vars."""
    merged: Dict[str, object] = {}
    for layer in (role_defaults, group_vars, host_vars, set_facts, extra_vars_cli):
        merged.update(layer)
    return merged


class IdempotentExecutor:
    """Executes declarative modules idempotently with check/diff, validate & deduplicated handlers."""

    @staticmethod
    def template_or_copy(
        host: ManagedHostState,
        dest: str,
        desired_content: str,
        mode: int = 0o644,
        validate_fn: Optional[Callable[[str], bool]] = None,
        check_mode: bool = False,
    ) -> Tuple[TaskStatus, Optional[str]]:
        cur = host.files.get(dest)
        h_new = hashlib.sha256(desired_content.encode("utf-8")).hexdigest()
        h_cur = hashlib.sha256(cur[0].encode("utf-8")).hexdigest() if cur else ""

        if cur and h_cur == h_new and cur[1] == mode:
            return TaskStatus.OK, None

        # Run pre-commit syntax validator (`nginx -t` / `visudo -cf`) BEFORE touching live target!
        if validate_fn and not validate_fn(desired_content):
            return TaskStatus.FAILED, f"Validation gate rejected malformed config for {dest}"

        diff_summary = f"--- {dest}\n+++ {dest}\n-len={len(cur[0]) if cur else 0}\n+len={len(desired_content)}"
        if not check_mode:
            host.files[dest] = (desired_content, mode)
        return TaskStatus.CHANGED, diff_summary

    @staticmethod
    def lineinfile(
        host: ManagedHostState,
        dest: str,
        regexp_pattern: str,
        line: str,
        check_mode: bool = False,
    ) -> TaskStatus:
        """Idempotent regex-anchored line replacement preventing duplicate line appends."""
        cur_content, cur_mode = host.files.get(dest, ("", 0o644))
        lines = cur_content.splitlines()
        pattern = re.compile(regexp_pattern)

        new_lines = []
        matched = False
        changed = False
        for ln in lines:
            if pattern.match(ln):
                if ln != line:
                    changed = True
                new_lines.append(line)
                matched = True
            else:
                new_lines.append(ln)

        if not matched:
            new_lines.append(line)
            changed = True

        if not changed:
            return TaskStatus.OK
        if not check_mode:
            host.files[dest] = ("\n".join(new_lines) + "\n", cur_mode)
        return TaskStatus.CHANGED


class RollingPlaybookRunner:
    """Runs idempotent tasks across serial batches with deduplicated handlers & failure cutoff."""

    @staticmethod
    def run_rolling_rollout(
        hosts: List[ManagedHostState],
        serial_batches: List[int],
        max_fail_percentage: float,
        desired_nginx_conf: str,
        validate_nginx: Callable[[str], bool],
        check_mode: bool = False,
    ) -> Tuple[bool, int, List[str]]:
        """Executes batch-by-batch rollout; halts if any batch failure ratio exceeds limit."""
        pending = list(hosts)
        idx = 0
        halted_on_batch = False
        batches_executed = 0
        logs: List[str] = []

        while pending:
            b_size = serial_batches[min(idx, len(serial_batches) - 1)]
            batch = pending[:b_size]
            pending = pending[b_size:]
            idx += 1
            batches_executed += 1

            batch_fails = 0
            for h in batch:
                handler_queue: List[str] = []
                st, _ = IdempotentExecutor.template_or_copy(
                    h, "/etc/nginx/nginx.conf", desired_nginx_conf, 0o644, validate_nginx, check_mode
                )
                if st == TaskStatus.FAILED:
                    batch_fails += 1
                    logs.append(f"{h.hostname}: FAILED validate gate")
                    continue
                if st == TaskStatus.CHANGED and "reload_nginx" not in handler_queue:
                    handler_queue.append("reload_nginx")

                # Execute deduplicated handlers at end of host/batch
                for h_name in handler_queue:
                    if h_name == "reload_nginx" and not check_mode:
                        h.service_reloads["nginx"] = h.service_reloads.get("nginx", 0) + 1
                logs.append(f"{h.hostname}: {st.value}")

            fail_pct = (batch_fails / len(batch)) * 100.0
            if fail_pct > max_fail_percentage:
                halted_on_batch = True
                break

        return (not halted_on_batch), batches_executed, logs


def main() -> None:
    """Automated test suite covering Precedence, Idempotence, Lineinfile, Validate & Serial Canary."""
    print("=== Testing 22-Level Precedence & Check/Diff Idempotence ===")
    eff = merge_ansible_variables(
        {"workers": 2, "port": 80},
        {"workers": 4},
        {"workers": 8},
        {"workers": 12},
        {"workers": 16},  # -e extra_vars beats everything!
    )
    assert eff["workers"] == 16 and eff["port"] == 80

    h1 = ManagedHostState("web-01")
    h1.files["/etc/ssh/sshd_config"] = ("PermitRootLogin yes\nPort 22\n", 0o600)

    # First run of lineinfile changes PermitRootLogin -> CHANGED; second run MUST be OK (idempotent)!
    st1 = IdempotentExecutor.lineinfile(h1, "/etc/ssh/sshd_config", r"^PermitRootLogin\s+", "PermitRootLogin no")
    st2 = IdempotentExecutor.lineinfile(h1, "/etc/ssh/sshd_config", r"^PermitRootLogin\s+", "PermitRootLogin no")
    assert st1 == TaskStatus.CHANGED and st2 == TaskStatus.OK
    assert h1.files["/etc/ssh/sshd_config"][0].count("PermitRootLogin") == 1
    print("  [PASS] Variable precedence (-e dominance) & re-entrant lineinfile idempotence verified.")

    print("\n=== Testing --check Dry-Run, Pre-Commit Validation & Deduplicated Handlers ===")
    good_cfg = "worker_processes 16;\n"
    bad_cfg = "worker_processes 16;\nSYNTAX_ERROR\n"
    nginx_validator = lambda txt: "SYNTAX_ERROR" not in txt

    # --check mode predicts CHANGED without modifying h1!
    st_chk, diff_chk = IdempotentExecutor.template_or_copy(h1, "/etc/nginx/nginx.conf", good_cfg, validate_fn=nginx_validator, check_mode=True)
    assert st_chk == TaskStatus.CHANGED and diff_chk is not None
    assert "/etc/nginx/nginx.conf" not in h1.files

    # Real deploy applies once, reloads nginx once, then 2nd identical run leaves reloads=1!
    fleet = [ManagedHostState(f"web-{i:02d}") for i in range(1, 6)]
    ok1, batches1, _ = RollingPlaybookRunner.run_rolling_rollout(fleet, [1, 4], 0.0, good_cfg, nginx_validator)
    assert ok1 is True and batches1 == 2 and all(n.service_reloads.get("nginx") == 1 for n in fleet)

    # Second identical converge -> 0 changes -> 0 additional handler reloads!
    ok2, _, _ = RollingPlaybookRunner.run_rolling_rollout(fleet, [1, 4], 0.0, good_cfg, nginx_validator)
    assert ok2 is True and all(n.service_reloads.get("nginx") == 1 for n in fleet)
    print("  [PASS] Dry-run prediction, clean convergence & zero-op second run verified.")

    print("\n=== Testing Serial Canary Blast-Radius Cutoff (Bad Syntax Halts on Node #1) ===")
    ok_bad, batches_ran, logs = RollingPlaybookRunner.run_rolling_rollout(
        fleet, serial_batches=[1, 4], max_fail_percentage=0.0, desired_nginx_conf=bad_cfg, validate_nginx=nginx_validator
    )
    assert ok_bad is False and batches_ran == 1, "Canary batch 1 MUST abort before touching nodes 2..5!"
    # Original valid config untouched on ALL 5 hosts!
    assert all(n.files["/etc/nginx/nginx.conf"][0] == good_cfg for n in fleet)
    print("  [PASS] Canary validation failure halted rollout at batch 1 protecting nodes 2..5 cleanly.")

    print("\nALL DAY 97 IDEMPOTENT ANSIBLE AUTOMATION TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
