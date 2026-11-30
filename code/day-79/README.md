# Day 79: Linux tc netem Packet Impairment Engine Simulator

Welcome to Day 79 of the Linux CLI & POSIX Mastery track! In today's lab, we build a pure Python network impairment engine that simulates the Linux Traffic Control (`tc`) subsystem and its `netem` (Network Emulator) queueing discipline, implementing Gaussian latency jitter, Gilbert-Elliott correlated burst packet loss, duplication, and reordering.

---

## 1. What Are We Building & Why Does It Matter?

In distributed systems, testing software exclusively in clean local environments (e.g. `127.0.0.1` with 0.05 ms latency and zero drops) creates a false sense of reliability. When services are deployed to real-world cloud regions, wireless networks, or cross-datacenter WAN links, they encounter:
1. **Latency Jitter**: Queuing variations across internet routers causing delays to fluctuate unpredictably.
2. **Correlated Burst Loss**: Drops that occur in clumps due to switch buffer exhaustion or physical link flapping, which can trigger aggressive retry storms.
3. **Packet Reordering & Duplication**: Out-of-order delivery that exercises TCP sequence number validation and sliding window edge cases.

The Linux kernel's `tc netem` queueing discipline allows engineers to artificially inject these impairments onto any network interface. In this lab, we build an impairment engine that models these exact physical network behaviors.

---

## 2. Python Concepts for Beginners

Let's review the fundamental Python programming patterns implemented in today's lab:

### 1. Generating Gaussian Jitter via Box-Muller Transformation
To simulate realistic bell-curve latency variation around a base mean delay without external libraries, we use the Box-Muller mathematical transform:
```python
import math, random

u1 = random.uniform(1e-7, 1.0)
u2 = random.uniform(1e-7, 1.0)
# Compute standard normal random variate Z ~ N(0, 1)
gaussian_z = math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)
delay = max(0.1, base_delay_ms + (jitter_ms * gaussian_z))
```

### 2. State-Based Markov Chains
We model correlated burst loss using discrete-time Markov state transitions, where state persistence creates multi-packet drop clusters:
```python
if not self.is_bad_state:
    if self.rng.random() < self.p_g_to_b:
        self.is_bad_state = True   # Enter loss burst
else:
    if self.rng.random() < self.p_b_to_g:
        self.is_bad_state = False  # Exit loss burst
```

### 3. Priority Queue Simulation with In-Place Sorting
To simulate packets overtaking older packets (reordering) or arriving late due to jitter, we maintain a list of scheduled packets and sort by scheduled delivery timestamp:
```python
# Keep queue sorted by earliest delivery timestamp
self.queue.sort(key=lambda p: p.scheduled_delivery_ms)
```

---

## 3. Step-by-Step Code Walkthrough

Our lab script `tc_netem_packet_impairment_engine.py` contains the following architecture:

1. **`Packet`**: Dataclass representing an in-flight network packet with an ID, byte payload, scheduled delivery timestamp, and duplication flag.
2. **`GilbertElliottLossModel`**:
   - Implements the 2-state Markov chain with transition probabilities $p = P(G \to B)$ and $r = P(B \to G)$.
   - `theoretical_loss_rate`: Computes steady-state loss probability $P(B) = \frac{p}{p + r}$.
   - `should_drop()`: Evaluates state transitions and returns `True` if the packet is dropped in the Bad state.
3. **`NetemQdiscSimulator`**:
   - `enqueue_packet(packet_id, payload, current_time_ms)`:
     * Checks queue capacity limits (dropping on buffer overflow).
     * Evaluates correlated packet loss.
     * Computes Gaussian delay and jitter.
     * Injects packet reordering by assigning early delivery times.
     * Simulates packet duplication by enqueuing a twin packet.
   - `process_deliveries(current_time_ms)`: Pops and delivers all packets whose delivery timestamp is $\le$ current simulated time.
4. **`main()`**: Transmits 1,000 packets through the pipeline, tracks empirical loss versus theoretical Markov bounds, and asserts that packet duplication and sequence reordering occurred in the delivered stream.

---

## 4. How to Run & Expected Output

Run the script from your terminal using Python 3:

```bash
python 01-linux-cli-and-posix-mastery/code/day-79/tc_netem_packet_impairment_engine.py
```

Expected terminal output:
```text
[+] Initializing Linux tc netem Packet Impairment Simulator...

=== Netem Impairment Simulation Telemetry ===
  enqueued            : 1000
  dropped_loss        : 232
  dropped_overflow    : 0
  duplicated          : 28
  reordered           : 71
  delivered           : 796

[*] Empirical Loss Rate: 23.20% (Theoretical: 20.00%)
[+] Packet reordering confirmed in delivered stream!

[*] All tc netem Packet Impairment Engine test assertions passed successfully!
```

---

## 5. Common Python Errors & Troubleshooting

1. **`ValueError: math domain error`**:
   - *Cause*: Passing `0.0` to `math.log()`.
   - *Fix*: Use `random.uniform(1e-7, 1.0)` to ensure operands strictly exceed zero.
2. **`AssertionError: Packet delivery stream must contain reordered sequences`**:
   - *Cause*: Sorting delivered packets by packet ID rather than delivery time.
   - *Fix*: Append delivered packets in the order they emerge from `process_deliveries()`.
3. **`AssertionError: Empirical loss rate must align with Markov steady state`**:
   - *Cause*: Interleaving random calls across multiple features sharing a single unseeded RNG stream.
   - *Fix*: Use a dedicated `random.Random(seed)` instance inside `GilbertElliottLossModel`.

---

## 6. Beginner Exercises & Challenges

1. **Challenge 1: Pareto Latency Jitter**: Implement a Pareto distribution model ($x = x_m / u^{1/\alpha}$) to simulate heavy-tailed bufferbloat spikes.
2. **Challenge 2: Drop-Tail Queue Overflow Simulator**: Reduce `queue_limit` to 20 packets and burst 100 packets instantaneously to verify queue overflow drops.
3. **Challenge 3: Token Bucket Rate Limiter (tbf)**: Add a Token Bucket filter before the netem qdisc to simulate bandwidth throttling (e.g. limiting egress to 10 Mbps).
