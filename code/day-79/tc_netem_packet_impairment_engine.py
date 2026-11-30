"""
Linux Traffic Control (tc) netem Packet Impairment Engine
Pure Python standard library implementation modeling netem queuing disciplines:
latency delay with Gaussian jitter, Gilbert-Elliott burst packet loss, duplication, and reordering.
"""

import math
import random
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class Packet:
    packet_id: int
    payload: bytes
    scheduled_delivery_ms: float
    is_duplicate: bool = False


class GilbertElliottLossModel:
    """Simulates 2-state discrete-time Markov chain for correlated burst packet loss."""

    def __init__(self, p_g_to_b: float = 0.05, p_b_to_g: float = 0.25, seed: int = 42):
        self.p_g_to_b = p_g_to_b  # Prob transition Good -> Bad
        self.p_b_to_g = p_b_to_g  # Prob transition Bad -> Good
        self.is_bad_state = False
        self.rng = random.Random(seed)

    def should_drop(self) -> bool:
        """Determines if the next packet is dropped based on Markov chain state."""
        r = self.rng.random()
        if not self.is_bad_state:
            if r < self.p_g_to_b:
                self.is_bad_state = True
        else:
            if r < self.p_b_to_g:
                self.is_bad_state = False

        # In Bad state, 100% loss; in Good state, 0% loss
        return self.is_bad_state

    @property
    def theoretical_loss_rate(self) -> float:
        """P(Bad) = p / (p + r)."""
        return self.p_g_to_b / (self.p_g_to_b + self.p_b_to_g)


class NetemQdiscSimulator:
    """Simulates the Linux kernel netem queueing discipline."""

    def __init__(
        self,
        base_delay_ms: float = 50.0,
        jitter_ms: float = 10.0,
        loss_model: Optional[GilbertElliottLossModel] = None,
        duplicate_prob: float = 0.0,
        reorder_prob: float = 0.0,
        queue_limit: int = 1000
    ):
        self.base_delay_ms = base_delay_ms
        self.jitter_ms = jitter_ms
        self.loss_model = loss_model or GilbertElliottLossModel()
        self.duplicate_prob = duplicate_prob
        self.reorder_prob = reorder_prob
        self.queue_limit = queue_limit

        self.queue: List[Packet] = []
        self.stats = {
            "enqueued": 0,
            "dropped_loss": 0,
            "dropped_overflow": 0,
            "duplicated": 0,
            "reordered": 0,
            "delivered": 0,
        }

    def enqueue_packet(self, packet_id: int, payload: bytes, current_time_ms: float):
        """Enqueues a packet, applying loss, delay, jitter, duplication, and reordering."""
        self.stats["enqueued"] += 1

        # 1. Queue capacity check (Drop-tail overflow)
        if len(self.queue) >= self.queue_limit:
            self.stats["dropped_overflow"] += 1
            return

        # 2. Correlated Packet Loss Check
        if self.loss_model.should_drop():
            self.stats["dropped_loss"] += 1
            return

        # 3. Latency & Jitter Calculation using Box-Muller Gaussian Noise
        u1 = random.uniform(1e-7, 1.0)
        u2 = random.uniform(1e-7, 1.0)
        gaussian_z = math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)
        delay = max(0.1, self.base_delay_ms + (self.jitter_ms * gaussian_z))

        # 4. Packet Reordering Simulation
        if random.random() < self.reorder_prob:
            # Transmit immediately with minimal delay, bypassing older packets
            delivery_time = current_time_ms + 0.5
            self.stats["reordered"] += 1
        else:
            delivery_time = current_time_ms + delay

        packet = Packet(packet_id, payload, delivery_time)
        self.queue.append(packet)

        # 5. Packet Duplication Simulation
        if random.random() < self.duplicate_prob:
            self.stats["duplicated"] += 1
            dup_packet = Packet(packet_id, payload, delivery_time + 1.0, is_duplicate=True)
            self.queue.append(dup_packet)

        # Sort queue by scheduled delivery time
        self.queue.sort(key=lambda p: p.scheduled_delivery_ms)

    def process_deliveries(self, current_time_ms: float) -> List[Packet]:
        """Pops and delivers all packets whose scheduled delivery time has arrived."""
        delivered = []
        while self.queue and self.queue[0].scheduled_delivery_ms <= current_time_ms:
            pkt = self.queue.pop(0)
            delivered.append(pkt)
            self.stats["delivered"] += 1
        return delivered


def main():
    print("[+] Initializing Linux tc netem Packet Impairment Simulator...")
    # Seed RNG for deterministic testing
    random.seed(42)

    loss_model = GilbertElliottLossModel(p_g_to_b=0.06, p_b_to_g=0.24)
    # Theoretical loss: 0.06 / (0.06 + 0.24) = 0.06 / 0.30 = 20.0%
    assert abs(loss_model.theoretical_loss_rate - 0.20) < 1e-4

    netem = NetemQdiscSimulator(
        base_delay_ms=30.0,
        jitter_ms=5.0,
        loss_model=loss_model,
        duplicate_prob=0.05,  # 5% duplication
        reorder_prob=0.10,    # 10% reordering
        queue_limit=5000      # Generous queue buffer to avoid premature drop-tail
    )

    all_delivered: List[Packet] = []
    total_packets = 1000
    for i in range(total_packets):
        cur_t = float(i * 10)
        all_delivered.extend(netem.process_deliveries(current_time_ms=cur_t))
        netem.enqueue_packet(
            packet_id=i,
            payload=f"PKT_{i}".encode("utf-8"),
            current_time_ms=cur_t
        )

    # Fast forward time to deliver all remaining packets
    all_delivered.extend(netem.process_deliveries(current_time_ms=100000.0))

    print("\n=== Netem Impairment Simulation Telemetry ===")
    for k, v in netem.stats.items():
        print(f"  {k:<20s}: {v}")

    # Telemetry Verifications
    empirical_loss_rate = netem.stats["dropped_loss"] / total_packets
    print(f"\n[*] Empirical Loss Rate: {empirical_loss_rate * 100:.2f}% (Theoretical: 20.00%)")
    assert 0.16 <= empirical_loss_rate <= 0.24, "Empirical loss rate must align with Markov steady state"

    assert netem.stats["duplicated"] > 20, "Must simulate duplicate packets"
    assert netem.stats["reordered"] > 50, "Must simulate reordered packets"

    # Verify that reordering actually occurred (delivery sequence != original packet_id order)
    delivered_ids = [p.packet_id for p in all_delivered]
    is_reordered = any(delivered_ids[i] > delivered_ids[i+1] for i in range(len(delivered_ids)-1))
    assert is_reordered is True, "Packet delivery stream must contain reordered sequences"
    print("[+] Packet reordering confirmed in delivered stream!")

    print("\n[*] All tc netem Packet Impairment Engine test assertions passed successfully!")


if __name__ == "__main__":
    main()
