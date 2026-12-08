# Day 99 Lab Tutorial: Chaos Engineering Guardrails, Error Budgets & `kdump` Safety

## 1. What Are We Building & Why Does It Matter?

Injecting failures in production without mathematical guardrails turns a resilience exercise into a real outage. Real SRE teams build **Chaos Controllers** that verify quorum safety margins and `kdump` crash-recovery readiness *before* touching a node, monitor live **SLO Burn Rates** during injection, and guarantee rollback inside `finally:` blocks even if alerts fire.

In this lab, you will build a deterministic Python chaos drill engine implementing multi-window burn-rate circuit breakers, pre-flight kernel crash safety verification, and guaranteed state cleanup.

---

## 2. Python Concepts for Beginners

### A. Higher-Order Functions & Lambdas (`Callable`)
Notice the type annotation `probe_error_fn: Callable[[ClusterNode], float]`. In Python, functions are first-class objects you can pass as arguments cleanly:

```python
# Pass an inline probe function measuring synthetic error rates during a drill
ctrl.run_experiment("node-1", "tc_netem_loss", 0.1, lambda node: 0.001)
```

### B. `try ... finally` Cleanup Guarantees
When injecting disruptive system changes (such as `tc netem` packet loss or disk hangs), leaving faults active after an early return or exception is dangerous. Putting cleanup inside `finally:` ensures fault removal always runs regardless of how the drill exits.

### C. `@property` Computed Attributes
`@property` exposes read-only derived metrics like `total_budget_minutes` using normal attribute access (`slo.total_budget_minutes`) instead of calling a method, preventing stale duplicate variables.

---

## 3. Step-by-Step Code Walkthrough

1. **`SloGuardrail`**: Calculates total monthly downtime budget (`43200 * (1 - 0.9995) = 21.6 min`) and computes instantaneous burn rate (`effective_error / allowed_error`). Triggers `should_abort()` if both 5-minute and 1-hour windows exceed `14.4x`.
2. **`check_kdump_readiness()`**: Enforces Linux kernel operational rules—hosts with `>= 64 GB` RAM require `crashkernel >= 512 MB`, positive `kernel.panic` reboot delay, and `panic_on_oops == 1`.
3. **`ChaosDrillController.run_experiment()`**: Checks `healthy_count() - 1 >= quorum_required`, runs pre-flight checks, activates the fault inside `try:`, measures burn rate, and deterministically clears the fault inside `finally:`.

---

## 4. How to Run & Expected Output

```bash
python 01-linux-cli-and-posix-mastery/code/day-99/chaos_fault_injector_and_slo_drill.py
```

Expected output:

```text
=== Testing SLO Error Budget & Multi-Window Burn Rate Guardrails ===
  [PASS] Error budget=21.6m; burn gates verified (safe=0.8x, trip=32.0x).

=== Testing Kdump Readiness & Quorum Pre-Flight Blockers ===
  [PASS] Pre-flight safety blocked undersized crashkernel and quorum-loss drill.

=== Testing Valid Kdump Drill + Circuit-Breaker Abort & Deterministic Rollback ===
  [PASS] Kdump vmcore verified and circuit breaker cleanly aborted + restored state.

ALL DAY 99 CHAOS ENGINEERING & SRE DRILL TESTS PASSED (100% SUCCESS)!
```

---

## 5. Common Python Errors & Troubleshooting

- **`KeyError: 'node-x'`**: Occurs when `target_node` does not exist in `self.nodes`. Validate node names or use `self.nodes.get(target_node)` before indexing, especially when nodes are dynamically scaled down.
- **`ZeroDivisionError`**: Triggered in `evaluate_burn_rate()` if `slo_target` is set to `1.0` (100% perfection leaves zero error budget!). Keep SLO targets strictly below `1.0` (e.g., `0.9995` or `0.9999`).
- **Stuck `active_faults` State**: Happens if fault cleanup runs *only* in normal execution instead of a `finally:` block. Always isolate fault teardown in `finally:` so exceptions never strand a node in degraded mode.
- **`TypeError: 'bool' object is not callable`**: Happens if you pass a plain number instead of a `lambda node: ...` probe function into `run_experiment()`.

---

## 6. Beginner Exercises & Challenges

1. **Asymmetric Partition Fault**: Add an `iptables_split_brain` fault that prevents two healthy nodes from communicating while both remain up, verifying minority nodes step down and fail writes safely.
2. **Dynamic Auto-Drain Before Crash**: Automatically mark a node `draining=True` prior to `sysrq_panic_kdump` so user-visible error impact stays near zero (`0.0`) during planned maintenance drills.
3. **Multi-Window Burn Verification**: Extend `SloGuardrail` to track separate `burn_5m` and `burn_1h` sliding histories instead of reusing a single instantaneous burn metric.
4. **Structured JSON Telemetry**: Serialize `audit_log` records with node ID, injected fault name, observed burn rate, and pass/abort outcome for compliance reporting.
5. **Jittered Retry Simulator**: Simulate an RPC caller with exponential backoff + jitter under `tc_netem_loss_5pct` and measure whether `p99` completion beats a hard timeout SLA.
6. **Hardware Watchdog Timeout Drill**: Model an unresponsive D-state node that fails to pet its IPMI watchdog within `60` ticks and verify automated STONITH fencing restores cluster safety.

---

## Key SRE Takeaways
- Every chaos experiment requires two strict guarantees before touching production: an **automated pre-flight safety check** (quorum + `kdump`) and a **deterministic `finally:` rollback** paired with SLO burn-rate auto-abort.


