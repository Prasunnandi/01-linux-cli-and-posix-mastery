"""Day 99 Lab: Chaos Engineering Fault Injector, SLO Burn-Rate Circuit Breaker & Kdump Validator.

Pure Python standard library simulation covering SRE chaos game-day engineering:
  1. Multi-Window SLO Error Budget & Burn-Rate Abort Circuit Breaker.
  2. Quorum & Blast-Radius Pre-Flight Gates (blocks unsafe drills cleanly).
  3. Kernel Fault Injectors (tc-netem loss/delay, OOM cgroup pressure, SysRq kdump).
  4. Automated Rollback Guarantee (ensuring every injected fault restores clean state).
"""

from dataclasses import dataclass, field
from typing import Callable, Dict, List


@dataclass
class SloGuardrail:
    """Computes error budget consumption and triggers emergency chaos kill-switch."""

    slo_target: float = 0.9995         # 99.95% monthly availability
    window_minutes: float = 43_200.0   # 30 days
    abort_burn_rate: float = 14.4      # Consumes 2% of monthly budget in 1 hour

    @property
    def total_budget_minutes(self) -> float:
        return round(self.window_minutes * (1.0 - self.slo_target), 4)

    def evaluate_burn_rate(self, observed_error_ratio: float, blast_fraction: float) -> float:
        allowed_error = 1.0 - self.slo_target
        if allowed_error <= 0:
            return float("inf")
        effective_error = observed_error_ratio * blast_fraction
        return effective_error / allowed_error

    def should_abort(self, burn_5m: float, burn_1h: float) -> bool:
        return burn_5m > self.abort_burn_rate and burn_1h > self.abort_burn_rate


@dataclass
class ClusterNode:
    name: str
    ram_gb: int
    crashkernel_mb: int
    panic_timeout_sec: int
    panic_on_oops: int
    healthy: bool = True
    active_faults: List[str] = field(default_factory=list)
    vmcore_captured: bool = False


class ChaosDrillController:
    """Executes bounded chaos drills with strict pre-flight, quorum & rollback safety."""

    def __init__(self, nodes: List[ClusterNode], slo: SloGuardrail) -> None:
        self.nodes: Dict[str, ClusterNode] = {n.name: n for n in nodes}
        self.slo = slo
        self.quorum_required = (len(nodes) // 2) + 1
        self.audit_log: List[str] = []

    def healthy_count(self) -> int:
        return sum(1 for n in self.nodes.values() if n.healthy)

    def check_kdump_readiness(self, node_name: str) -> bool:
        n = self.nodes[node_name]
        min_crash_mb = 512 if n.ram_gb >= 64 else 256
        return (
            n.crashkernel_mb >= min_crash_mb
            and n.panic_timeout_sec > 0
            and n.panic_on_oops == 1
        )

    def run_experiment(
        self,
        target_node: str,
        fault_name: str,
        blast_fraction: float,
        probe_error_fn: Callable[[ClusterNode], float],
    ) -> str:
        node = self.nodes[target_node]

        # Pre-flight 1: Quorum margin guard (must still stay above quorum if target drops!)
        if self.healthy_count() - 1 < self.quorum_required:
            msg = f"ABORTED_PREFLIGHT:{fault_name}:insufficient_quorum_margin"
            self.audit_log.append(msg)
            return msg

        # Pre-flight 2: Kdump safety check for panic triggers
        if fault_name == "sysrq_panic_kdump" and not self.check_kdump_readiness(target_node):
            msg = f"ABORTED_PREFLIGHT:{fault_name}:unsafe_crashkernel_policy"
            self.audit_log.append(msg)
            return msg

        # Inject fault safely inside try/finally to GUARANTEE clean rollback
        aborted_by_circuit_breaker = False
        try:
            node.active_faults.append(fault_name)
            if fault_name == "sysrq_panic_kdump":
                node.healthy = False
                node.vmcore_captured = True

            obs_err = probe_error_fn(node)
            burn = self.slo.evaluate_burn_rate(obs_err, blast_fraction)
            if self.slo.should_abort(burn_5m=burn, burn_1h=burn):
                aborted_by_circuit_breaker = True
        finally:
            # Automatic deterministic rollback!
            if fault_name in node.active_faults:
                node.active_faults.remove(fault_name)
            node.healthy = True

        status = (
            f"CIRCUIT_BREAKER_ABORTED:{fault_name}"
            if aborted_by_circuit_breaker
            else f"PASSED:{fault_name}"
        )
        self.audit_log.append(status)
        return status


def main() -> None:
    print("=== Testing SLO Error Budget & Multi-Window Burn Rate Guardrails ===")
    slo = SloGuardrail(slo_target=0.9995, window_minutes=43_200.0, abort_burn_rate=14.4)
    assert slo.total_budget_minutes == 21.6
    low_burn = slo.evaluate_burn_rate(observed_error_ratio=0.002, blast_fraction=0.2)
    high_burn = slo.evaluate_burn_rate(observed_error_ratio=0.08, blast_fraction=0.2)
    assert not slo.should_abort(low_burn, low_burn)
    assert slo.should_abort(high_burn, high_burn)
    print(f"  [PASS] Error budget={slo.total_budget_minutes}m; burn gates verified "
          f"(safe={low_burn:.1f}x, trip={high_burn:.1f}x).")

    print("\n=== Testing Kdump Readiness & Quorum Pre-Flight Blockers ===")
    nodes = [
        ClusterNode("node-1", ram_gb=128, crashkernel_mb=512, panic_timeout_sec=5, panic_on_oops=1),
        ClusterNode("node-2", ram_gb=128, crashkernel_mb=128, panic_timeout_sec=5, panic_on_oops=1),
        ClusterNode("node-3", ram_gb=128, crashkernel_mb=512, panic_timeout_sec=5, panic_on_oops=1),
    ]
    ctrl = ChaosDrillController(nodes, slo)
    # node-2 has undersized crashkernel=128MB for 128GB RAM -> blocked preflight
    blocked_kdump = ctrl.run_experiment("node-2", "sysrq_panic_kdump", 0.33, lambda _: 0.0)
    assert blocked_kdump == "ABORTED_PREFLIGHT:sysrq_panic_kdump:unsafe_crashkernel_policy"

    # Simulated already-degraded cluster (1 node down -> only 2 healthy = quorum of 3) blocks drill!
    nodes[1].healthy = False
    blocked_quorum = ctrl.run_experiment("node-1", "tc_netem_loss_5pct", 0.33, lambda _: 0.0)
    assert blocked_quorum == "ABORTED_PREFLIGHT:tc_netem_loss_5pct:insufficient_quorum_margin"
    nodes[1].healthy = True
    print("  [PASS] Pre-flight safety blocked undersized crashkernel and quorum-loss drill.")

    print("\n=== Testing Valid Kdump Drill + Circuit-Breaker Abort & Deterministic Rollback ===")
    ok_res = ctrl.run_experiment("node-1", "sysrq_panic_kdump", 0.1, lambda _: 0.001)
    assert ok_res == "PASSED:sysrq_panic_kdump"
    assert nodes[0].vmcore_captured is True and nodes[0].healthy is True
    assert len(nodes[0].active_faults) == 0

    # Fault that causes severe error spike (25% error across 50% traffic -> burn=250x) auto-aborts & rolls back
    trip_res = ctrl.run_experiment("node-3", "block_io_stall", 0.50, lambda _: 0.25)
    assert trip_res == "CIRCUIT_BREAKER_ABORTED:block_io_stall"
    assert nodes[2].healthy is True and len(nodes[2].active_faults) == 0
    print("  [PASS] Kdump vmcore verified and circuit breaker cleanly aborted + restored state.")
    print("\nALL DAY 99 CHAOS ENGINEERING & SRE DRILL TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
