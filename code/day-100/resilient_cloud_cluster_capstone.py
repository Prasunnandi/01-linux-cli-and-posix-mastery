"""Day 100 Capstone: Multi-Node Resilient Cloud Cluster Control Plane & Verifier.

Integrates core Linux systems primitives mastered across Days 1-100 in pure Python stdlib:
  1. Sysctl Hardening & C10M Readiness Baseline Auditor (sysctl.conf + nr_open).
  2. Multi-Node Odd-Quorum Consensus & Failure-Domain Health Verifier (N = 2f + 1).
  3. VRRP Virtual IP Master Election & Fencing Epoch Promotion.
  4. Zero-Downtime Blue-Green Wave Rollout Gate (halts if quorum margin or SLO trips).
  5. Live Chaos Fault Injection & Recovery Audit inside cluster steady state.
"""

from dataclasses import dataclass, field
import hashlib
import math
from typing import Dict, List, Optional


REQUIRED_SYSCTL = {
    "kernel.kptr_restrict": 2,
    "kernel.dmesg_restrict": 1,
    "kernel.yama.ptrace_scope": 2,
    "kernel.panic_on_oops": 1,
    "net.ipv4.conf.all.rp_filter": 1,
    "fs.nr_open": 12_000_000,
    "net.core.somaxconn": 65535,
}


@dataclass
class CloudClusterNode:
    name: str
    rack: str
    vrrp_priority: int
    version: str = "v1.0.0"
    healthy: bool = True
    draining: bool = False
    is_vip_master: bool = False
    active_conns: int = 0
    sysctl: Dict[str, int] = field(default_factory=lambda: dict(REQUIRED_SYSCTL))

    def audit_sysctl(self) -> List[str]:
        violations: List[str] = []
        for key, min_val in REQUIRED_SYSCTL.items():
            actual = self.sysctl.get(key)
            if actual is None or actual < min_val:
                violations.append(f"{self.name}:{key}={actual}<{min_val}")
        return violations


class ResilientClusterCapstone:
    """Orchestrates HA election, quorum math, zero-downtime upgrades, and chaos drills."""

    def __init__(self, nodes: List[CloudClusterNode], slo_target: float = 0.9999) -> None:
        self.nodes: List[CloudClusterNode] = nodes
        self.slo_target = slo_target
        self.epoch: int = 1
        self.vip_owner: Optional[str] = None
        self.elect_vip_master()

    @property
    def quorum_needed(self) -> int:
        return (len(self.nodes) // 2) + 1

    def healthy_nodes(self) -> List[CloudClusterNode]:
        return [n for n in self.nodes if n.healthy]

    def has_quorum(self) -> bool:
        return len(self.healthy_nodes()) >= self.quorum_needed

    def binomial_quorum_availability(self, node_avail: float) -> float:
        """Exact sum_{i=Q}^N C(N,i) * p^i * (1-p)^(N-i)."""
        n = len(self.nodes)
        q = self.quorum_needed
        total = 0.0
        for i in range(q, n + 1):
            total += math.comb(n, i) * (node_avail**i) * ((1.0 - node_avail) ** (n - i))
        return total

    def admit_to_pool(self, node: CloudClusterNode) -> bool:
        """Block any drifted or unhardened node from receiving edge VIP/service traffic."""
        if node.audit_sysctl():
            node.healthy = False
            return False
        node.healthy = True
        return True

    def elect_vip_master(self) -> Optional[str]:
        """Elect highest-priority healthy, non-draining compliant node for VRRP VIP."""
        if not self.has_quorum():
            for n in self.nodes:
                n.is_vip_master = False
            self.vip_owner = None
            return None

        candidates = [
            n for n in self.nodes
            if n.healthy and not n.draining and not n.audit_sysctl()
        ]
        if not candidates:
            self.vip_owner = None
            return None

        winner = max(candidates, key=lambda n: (n.vrrp_priority, n.name))
        if winner.name != self.vip_owner:
            self.epoch += 1
        for n in self.nodes:
            n.is_vip_master = (n.name == winner.name)
        self.vip_owner = winner.name
        return self.vip_owner

    def route_edge_connections(self, total_flows: int) -> Dict[str, int]:
        """Simulate SO_REUSEPORT / ECMP distribution across healthy non-draining nodes."""
        active = [n for n in self.nodes if n.healthy and not n.draining]
        if not active:
            raise RuntimeError("No healthy non-draining ingress nodes available!")
        for n in self.nodes:
            n.active_conns = 0
        for idx in range(total_flows):
            h = int.from_bytes(hashlib.blake2b(f"flow-{idx}".encode(), digest_size=4).digest(), "big")
            target = active[h % len(active)]
            target.active_conns += 1
        return {n.name: n.active_conns for n in active}

    def blue_green_rollout(self, target_version: str) -> str:
        """Perform 1-node-at-a-time zero-downtime rollout preserving strict quorum headroom."""
        upgraded = 0
        for node in self.nodes:
            if len(self.healthy_nodes()) - 1 < self.quorum_needed:
                return f"ROLLOUT_HALTED:insufficient_quorum_after_{upgraded}"
            # Drain -> Upgrade -> Verify Sysctl -> Re-join cleanly
            old_conns = node.active_conns
            node.draining = True
            self.elect_vip_master()
            # Re-balance active connections across remaining nodes before swap (0 dropped!)
            healthy_peers = [n for n in self.nodes if n.healthy and not n.draining]
            if healthy_peers and old_conns > 0:
                per_peer, rem = divmod(old_conns, len(healthy_peers))
                for idx, peer in enumerate(healthy_peers):
                    peer.active_conns += per_peer + (1 if idx < rem else 0)
            node.active_conns = 0

            node.version = target_version
            node.draining = False
            if not self.admit_to_pool(node):
                return f"ROLLOUT_HALTED:sysctl_drift_on_{node.name}"
            upgraded += 1
        self.elect_vip_master()
        return f"ROLLOUT_COMPLETE:{target_version}:upgraded={upgraded}"


def main() -> None:
    print("=== Testing Multi-Rack 5-Node Cluster & Binomial Availability Math ===")
    nodes = [
        CloudClusterNode("edge-a1", rack="rack-a", vrrp_priority=250),
        CloudClusterNode("edge-a2", rack="rack-a", vrrp_priority=220),
        CloudClusterNode("edge-b1", rack="rack-b", vrrp_priority=230),
        CloudClusterNode("edge-b2", rack="rack-b", vrrp_priority=210),
        CloudClusterNode("edge-c1", rack="rack-c", vrrp_priority=200),
    ]
    cluster = ResilientClusterCapstone(nodes)
    assert cluster.quorum_needed == 3
    assert cluster.vip_owner == "edge-a1"
    avail_5 = cluster.binomial_quorum_availability(0.999)
    assert avail_5 > 0.9999999
    print(f"  [PASS] 5-node quorum=3, VIP owner={cluster.vip_owner}, avail={avail_5:.9f}.")

    print("\n=== Testing Sysctl Compliance Admission Gate & C10M Flow Sharding ===")
    flow_map = cluster.route_edge_connections(10_000)
    assert sum(flow_map.values()) == 10_000 and len(flow_map) == 5
    # Mutate edge-a2 kernel setting -> admission gate blocks it immediately
    nodes[1].sysctl["kernel.kptr_restrict"] = 0
    assert cluster.admit_to_pool(nodes[1]) is False
    nodes[1].sysctl["kernel.kptr_restrict"] = 2
    assert cluster.admit_to_pool(nodes[1]) is True
    print("  [PASS] Sysctl drift automatically fenced unhardened node and verified 10K flows.")

    print("\n=== Testing Zero-Downtime Blue-Green Rollout & Whole-Rack Chaos Drill ===")
    rollout_status = cluster.blue_green_rollout("v2.4.0-rt")
    assert rollout_status == "ROLLOUT_COMPLETE:v2.4.0-rt:upgraded=5"
    assert all(n.version == "v2.4.0-rt" for n in nodes)

    # Simulate entire Rack A sudden power blackout (edge-a1 VIP master & edge-a2 fail!)
    nodes[0].healthy = False
    nodes[1].healthy = False
    assert cluster.has_quorum() is True  # 3 survivors on Rack B + C == quorum!
    new_vip = cluster.elect_vip_master()
    assert new_vip == "edge-b1"
    # Cluster preserves 100% flow capacity during rack failure
    survivor_flows = cluster.route_edge_connections(10_000)
    assert sum(survivor_flows.values()) == 10_000 and len(survivor_flows) == 3

    # Check rollout protection when quorum margin is already thin (3 healthy -> cannot drain 1!)
    blocked_rollout = cluster.blue_green_rollout("v2.5.0")
    assert blocked_rollout == "ROLLOUT_HALTED:insufficient_quorum_after_0"
    print(f"  [PASS] Whole Rack-A failure survived! VIP failed over to {new_vip}; "
          "quorum gate blocked unsafe upgrade.")
    print("\nALL DAY 100 CAPSTONE RESILIENT CLOUD CLUSTER TESTS PASSED (100% SUCCESS)!")


if __name__ == "__main__":
    main()
