# Day 79: Network Emulation & Packet Loss with tc netem

In cloud-native, distributed, and microservice architectures, software is designed to execute across distributed nodes communicating over physical and overlay networks. While applications behave reliably in clean local development environments with sub-millisecond latencies and zero packet loss, real-world wide area networks (WANs), cross-region data transfers, and mobile wireless networks routinely experience unpredictable latency jitter, burst packet loss, packet duplication, and packet reordering. To validate application resilience, verify TCP congestion control behavior, and test RPC retry backoff algorithms before deploying to production, systems engineers use the Linux Traffic Control (**`tc`**) subsystem and its Network Emulator (**`netem`**) queueing discipline.

---

## 1. The Linux Traffic Control (`tc`) Subsystem & Qdisc Architecture

The Linux kernel processes all outgoing network packets through the Traffic Control subsystem located between the network protocol layer (IP, TCP, UDP) and the Network Interface Card (NIC) driver:

```text
[Sockets / Protocols: TCP, UDP]
                 |
                 V
         ip_output() / dev_queue_xmit()
                 |
                 V
+-------------------------------------------------+
|   Root Queueing Discipline (qdisc)              |
|                                                 |
|   +-----------------------------------------+   |
|   |   netem Impairment Engine               |   |
|   |   - Latency Delay & Jitter              |   |
|   |   - Gilbert-Elliott Packet Loss         |   |
|   |   - Duplication & Reordering            |   |
|   +-----------------------------------------+   |
|                 |                               |
+-------------------------------------------------+
                 |
                 V
   NIC Driver Ring Buffer (tx_ring) ---> Physical Ethernet / WiFi Wire
```

### Queueing Disciplines (Qdiscs)

A **qdisc** (Queueing Discipline) is an algorithm that manages how outgoing packets are queued, scheduled, delayed, and transmitted on a network interface:
- **Classless Qdiscs**: Apply scheduling or shaping uniformly to all traffic on an interface (e.g. `pfifo_fast`, `fq_codel`, `netem`).
- **Classful Qdiscs**: Organize traffic into hierarchical classes using filters (e.g. `HTB` - Hierarchical Token Bucket, `CBQ`).

`netem` operates as a classless qdisc (or can be attached as a leaf qdisc inside classful trees) to selectively degrade packet transmission according to configured parameters.

---

## 2. Kernel C Data Structures & Binary Netlink Options

The Linux kernel defines `netem` configuration parameters in `<linux/pkt_sched.h>`. When user space runs `tc qdisc add dev eth0 root netem ...`, the command communicates with the kernel using **Netlink** sockets (`NETLINK_ROUTE` with message type `RTM_NEWQDISC`):

```c
#include <linux/pkt_sched.h>
#include <stdint.h>

/*
 * struct tc_netem_qopt - Basic netem queue options
 * Passed via netlink attribute TCA_OPTIONS
 */
struct tc_netem_qopt {
    uint32_t latency;           /* Base latency in clock ticks (converted from us/ms) */
    uint32_t limit;             /* Maximum packet capacity in queue buffer */
    uint32_t loss;              /* Random packet loss probability (0 to 2^32 - 1) */
    uint32_t gap;               /* Reordering interval (e.g. reorder every Nth packet) */
    uint32_t duplicate;         /* Packet duplication probability */
    uint32_t jitter;            /* Latency variation / jitter */
};

/*
 * struct tc_netem_corr - Inter-packet correlation parameters
 * Models burstiness by correlating the probability of event(n) with event(n-1)
 */
struct tc_netem_corr {
    uint32_t delay_corr;        /* Delay correlation percentage */
    uint32_t loss_corr;         /* Packet loss correlation percentage */
    uint32_t dup_corr;          /* Duplication correlation percentage */
};

/*
 * struct tc_netem_reorder - Dedicated packet reordering configuration
 */
struct tc_netem_reorder {
    uint32_t probability;       /* Probability that packet is transmitted immediately */
    uint32_t correlation;       /* Inter-packet reordering correlation */
};
```

### Representation of Probabilities

In `tc_netem_qopt`, probabilities are not stored as floating-point percentages ($0.0 - 100.0\%$). Instead, they are represented as 32-bit unsigned integers where `0xFFFFFFFF` ($2^{32} - 1 = 4,294,967,295$) represents $100\%$ probability:
$$\text{Binary Value} = \text{Percentage} \times \frac{2^{32} - 1}{100}$$

For example, a $5\%$ packet loss rate is encoded as:
$$0.05 \times 4,294,967,295 = 214,748,364 \quad (\text{0x0CCCCCCC})$$

---

## 3. Mathematical Foundations of Network Impairment

### 1. Latency Jitter Distributions (Normal & Pareto)

Real network propagation delays are never static. In `netem`, latency is modeled as:
$$t_{\text{packet}} = \mu + (\sigma \times Z)$$
Where $\mu$ is base latency, $\sigma$ is jitter, and $Z$ is a random variate drawn from a probability distribution:

- **Normal (Gaussian) Distribution**: Symmetric bell curve representing standard queuing variation around a mean.
- **Pareto Distribution**: Heavy-tailed distribution capturing occasional extreme latency spikes caused by bufferbloat or routing reconvergence:
$$f(x) = \frac{\alpha \cdot x_m^\alpha}{x^{\alpha + 1}} \quad \text{for } x \ge x_m$$

### 2. The Gilbert-Elliott Two-State Markov Loss Model

Real packet loss does not occur as independent, identically distributed (IID) events. In wireless fading, switch buffer overflows, and route flap events, packet loss occurs in **bursts**: if packet $N$ is dropped, the probability that packet $N+1$ is also dropped is dramatically higher.

`netem` implements the **Gilbert-Elliott model**, a discrete-time Markov chain with two states:
- **State G (Good)**: Channel transmits packets with very low loss probability ($P_G \approx 0$).
- **State B (Bad)**: Channel experiences severe packet loss ($P_B \approx 1.0$).

```text
            1 - p
          +-------+
          |       |
          V       |
       +-------------+        p        +-------------+
       |   State G   | --------------> |   State B   | <----+
       |   (Good)    | <-------------- |    (Bad)    |      | 1 - r
       +-------------+        r        +-------------+      |
                                              |             |
                                              +-------------+
```

The transition probabilities are:
- $p = P(G \to B)$: Probability of transitioning from Good to Bad state.
- $r = P(B \to G)$: Probability of transitioning from Bad to Good state.

The steady-state probability of being in the Bad state (the overall loss rate) is derived as:
$$P(\text{Bad}) = \frac{p}{p + r}$$

The average length of a packet loss burst is the expected duration of remaining in State B:
$$\text{Average Burst Length} = \frac{1}{r}$$

By configuring $p$ and $r$, engineers can accurately simulate mobile cellular handoffs (short bursts of 100% loss) versus congested backhaul links (frequent isolated drops).

---

## 4. Production Runbook: Emulating Networks with tc netem

All commands require root privileges (`CAP_NET_ADMIN`):

### 1. Adding Latency and Jitter
Introduce $50\text{ ms}$ of base delay with $\pm 10\text{ ms}$ of normal jitter:
```bash
sudo tc qdisc add dev eth0 root netem delay 50ms 10ms distribution normal
```

### 2. Simulating Correlated Burst Packet Loss
Drop $2\%$ of packets with $25\%$ correlation (modeling burst loss):
```bash
sudo tc qdisc add dev eth0 root netem loss 2% 25%
```

### 3. Simulating Packet Duplication and Reordering
Reorder packets by delaying every 5th packet with $50\%$ correlation, and duplicate $1\%$ of packets:
```bash
sudo tc qdisc add dev eth0 root netem delay 10ms reorder 25% 50% duplicate 1%
```

### 4. Inspecting Active Qdisc Configuration & Packet Drop Statistics
```bash
tc -s qdisc show dev eth0
```
Sample output:
```text
qdisc netem 8001: root refcnt 2 limit 1000 delay 50ms  10ms loss 2% 25%
 Sent 14812040 bytes 12410 pkt (dropped 254, overlimits 0 requeues 0) 
 backlog 0b 0p requeues 0
```

### 5. Resetting / Removing All Emulation Rules
Always clean up netem rules after testing:
```bash
sudo tc qdisc del dev eth0 root
```

---

## 5. Compilable C Implementation: Simulated Socket-Level Packet Impairment

The following compilable C program implements a user-space packet impairment engine using Gaussian Box-Muller transformation and the Gilbert-Elliott Markov chain to simulate latency jitter and burst packet loss on network packets.

```c
/*
 * netem_impairment.c - Standalone Network Impairment Engine (Delay, Jitter, Burst Loss)
 * Compile with: gcc -O2 -Wall -Wextra -pthread -lm netem_impairment.c -o netem_impairment
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <math.h>
#include <time.h>
#include <unistd.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

/* Gilbert-Elliott Markov Chain States */
typedef enum {
    STATE_GOOD = 0,
    STATE_BAD = 1
} markov_state_t;

struct netem_simulator {
    double base_latency_ms;
    double jitter_ms;
    double p_g_to_b;            /* Transition probability Good -> Bad */
    double p_b_to_g;            /* Transition probability Bad -> Good */
    markov_state_t current_state;
    uint64_t packets_sent;
    uint64_t packets_dropped;
};

/* Generates standard normal random variate using Box-Muller transform */
static double generate_gaussian_noise(void) {
    double u1 = ((double)rand() + 1.0) / ((double)RAND_MAX + 1.0);
    double u2 = ((double)rand() + 1.0) / ((double)RAND_MAX + 1.0);
    return sqrt(-2.0 * log(u1)) * cos(2.0 * M_PI * u2);
}

/* Evaluates whether packet should be dropped based on Gilbert-Elliott model */
static int should_drop_packet(struct netem_simulator *sim) {
    double rand_val = (double)rand() / (double)RAND_MAX;

    if (sim->current_state == STATE_GOOD) {
        if (rand_val < sim->p_g_to_b) {
            sim->current_state = STATE_BAD;
        }
    } else {
        if (rand_val < sim->p_b_to_g) {
            sim->current_state = STATE_GOOD;
        }
    }

    /* In Bad state: 100% loss. In Good state: 0% loss */
    return (sim->current_state == STATE_BAD);
}

/* Calculates simulated packet latency with jitter */
static double calculate_packet_latency(const struct netem_simulator *sim) {
    double noise = generate_gaussian_noise();
    double latency = sim->base_latency_ms + (sim->jitter_ms * noise);
    return (latency > 0.1) ? latency : 0.1; /* Clamp to minimum physical delay */
}

int main(void) {
    srand((unsigned int)time(NULL));
    printf("[+] Initializing Network Emulation & Packet Loss Simulator...\n");

    struct netem_simulator sim = {
        .base_latency_ms = 40.0,
        .jitter_ms = 8.0,
        .p_g_to_b = 0.05,       /* 5% chance of entering burst loss */
        .p_b_to_g = 0.30,       /* 30% chance of recovering from burst */
        .current_state = STATE_GOOD,
        .packets_sent = 0,
        .packets_dropped = 0
    };

    printf("Emulation Profile: Base Latency=%.1f ms (+/- %.1f ms jitter) | Gilbert-Elliott Loss\n\n",
           sim.base_latency_ms, sim.jitter_ms);

    const int total_packets = 25;
    for (int i = 1; i <= total_packets; i++) {
        sim.packets_sent++;
        int dropped = should_drop_packet(&sim);

        if (dropped) {
            sim.packets_dropped++;
            printf("  Packet #%02d: [DROPPED] State=%s (Burst Packet Loss)\n",
                   i, (sim.current_state == STATE_BAD) ? "BAD " : "GOOD");
        } else {
            double latency = calculate_packet_latency(&sim);
            printf("  Packet #%02d: [FORWARD] Latency=%5.2f ms | State=%s\n",
                   i, latency, (sim.current_state == STATE_BAD) ? "BAD " : "GOOD");
        }
    }

    double empirical_loss = ((double)sim.packets_dropped / (double)sim.packets_sent) * 100.0;
    double theoretical_loss = (sim.p_g_to_b / (sim.p_g_to_b + sim.p_b_to_g)) * 100.0;

    printf("\n=== Telemetry Summary ===\n");
    printf("Total Packets Transmitted : %lu\n", sim.packets_sent);
    printf("Total Packets Dropped     : %lu\n", sim.packets_dropped);
    printf("Empirical Packet Loss Rate: %.2f%%\n", empirical_loss);
    printf("Theoretical Steady-State  : %.2f%% (P(Bad) = p / (p + r))\n", theoretical_loss);

    return 0;
}
```

---

## 6. Production War Story: The Microservice Retry Storm Outage

### The Incident
An online ticketing platform deployed an updated microservices architecture across multiple cloud availability zones. During a high-profile concert release, an edge gateway routed checkout requests across an inter-zone link.

Suddenly, an optical fiber transponder in the cloud provider's network began taking micro-errors, introducing an intermittent **$1.8\%$ packet loss** with $20\text{ ms}$ jitter.

Under normal conditions, a $1.8\%$ packet loss should cause a minor drop in TCP throughput. Instead, the ticketing service suffered a total catastrophic collapse:
1. Backend database connection pools saturated within 45 seconds.
2. CPU utilization on internal RPC servers spiked to $100\%$.
3. All checkout transactions failed with $504\text{ Gateway Timeout}$.

### The Root Cause
A code review of the gRPC checkout client revealed an aggressive retry policy combined with lack of jitter:
```go
// The flawed RPC client retry configuration:
retryPolicy := grpc.WithMaxRetries(5)
timeout := 100 * time.Millisecond // Too tight for cross-AZ calls under jitter!
```

When the $1.8\%$ packet loss caused TCP packets to retransmit, round-trip time briefly exceeded the $100\text{ ms}$ RPC deadline. The client immediately aborted the RPC call and fired an instantaneous retry.

With 5 retries per request and 15,000 active users:
$$\text{Request Multiplier} = 15,000 \times 5 = 75,000 \text{ concurrent RPC queries}$$

This triggered a classic **cascading retry storm**: the backend servers spent all their resources processing duplicate retries for transactions that had already timed out on the client, starving real traffic.

### The Verification with tc netem
Before deploying the fix to production, the engineering team reproduced the incident in their staging cluster using `tc netem`:
```bash
sudo tc qdisc add dev eth0 root netem delay 20ms 5ms loss 2%
```

Under this simulated impairment, they verified their new client configuration:
1. **Exponential Backoff with Full Jitter**:
$$t_{\text{sleep}} = \text{random}(0, \min(M, B \times 2^{\text{attempt}}))$$
2. **Circuit Breaking**: Aborting retries if more than $10\%$ of recent calls failed.
3. **Adaptive Deadlines**: Increasing the RPC timeout from $100\text{ ms}$ to $500\text{ ms}$.

Under identical simulated network impairment, the revised service handled traffic smoothly with zero retry storms.
