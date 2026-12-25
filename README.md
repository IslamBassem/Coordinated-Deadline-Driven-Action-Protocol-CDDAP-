# CDDAP: Coordinated Deadline-Driven Action Protocol

**CSE 351 Computer Networks (Fall 2026) | Project 3: Synchronized Tactical Breach | Team 54**  
Ain Shams University, Faculty of Engineering  

**Demo Videos (Phase 1 & Final):** [Google Drive Link](https://drive.google.com/file/d/1fuIn6z7fZgbiEgMoKwCn3gUDtFhR3lnZ/view?usp=drive_link)

---

## Overview

**CDDAP (v1.0)** is a custom binary application-layer protocol built over raw **UDP/IPv4** using only the Python standard library (`socket`, `struct`, `hmac`, `hashlib`, `time`). A single **Master Node** directs `N >= 4` distributed **Executor Nodes** to trigger a simulated action at the exact same physical instant despite independent clock skew, propagation delay, high jitter, and bursty packet loss.

TCP retransmissions and head-of-line blocking introduce unbounded tail latency, while raw UDP lacks a shared time base, sequencing, and expiration semantics. CDDAP solves this inside a compact **28-byte big-endian header** (`!BBBBIQQI`) with:

- **Four-timestamp NTP-style clock synchronization** using turnaround delta compression (`T3 - T2` packed in a 32-bit `Aux_Field`, saving 4 bytes per reply at full microsecond resolution).
- **Lowest-RTT-half sliding-window offset filter** (`W = 17` evaluated; `W = 5` default) with a 2 ms causality-interval clock-step guard.
- **Jitter-adaptive probe cadence** packed into a single `Flags` byte (`URG = 0x80`, `DRP = 0x40`, `LCK = 0x20`, 5-bit `Client_ID` supporting up to 31 Executors): polls every `100 ms` during convergence or jitter spikes and relaxes to `500 ms` when `sigma_RTT < 5 ms` (80% control-plane overhead reduction).
- **Strict deadline-aware packet expiration**: commands arriving past `T_target` are deterministically dropped (`FLAG_DRP = 1`, `TS2 = 0`) and never retransmitted.
- **Guarded sleep-and-spin firing** anchored to a monotonic `EpochClock`, plus an optional 16-byte truncated HMAC-SHA256 authentication trailer (max datagram 60 bytes, well under the 256-byte limit).

---

## Protocol Architecture & Wire Format

### Star Topology & Client FSM

The Master (`Client_ID = 0`) acts as time authority, action dispatcher, and telemetry collector. Executors (`Client_ID = 1..31`) independently synchronize their offset `theta_bar`, buffer incoming `EXECUTE_AT` commands, fire at `T_target`, and return `ACTION_CONFIRM`. Executors never communicate directly with each other.

```text
[UNSYNCHRONIZED] --(W valid sync samples)--> [SYNCHRONIZED] <--(CONFIRM sent, queue empty)--+
                                                |      ^                                     |
                                 (EXECUTE_AT,   |      | (EXECUTE_AT, T_adj > T_target:      |
                                 T_adj<=T_tgt)  v      |  LATE_DROP + CONFIRM DRP=1)         |
                                       [ACTION_BUFFERED] --(guard + spin + fire)--> [CONFIRMING]
```

### 28-Byte Binary Header (`!BBBBIQQI`, Big-Endian)

| Offset | Field | Size / Format | Description |
| :--- | :--- | :--- | :--- |
| `0x00` | `Protocol_ID` | 1 B (`B`) | Magic byte `0xCD` (invalid values silently discarded) |
| `0x01` | `Version` | 1 B (`B`) | `0x01` (unsupported versions discarded) |
| `0x02` | `Msg_Type` | 1 B (`B`) | `0x01` SYNC_REQ, `0x02` SYNC_RESP, `0x03` EXECUTE_AT, `0x04` ACTION_CONFIRM |
| `0x03` | `Flags` | 1 B (`B`) | Bit 7 `URG` (`0x80`), Bit 6 `DRP` (`0x40`), Bit 5 `LCK` (`0x20`), Bits 4..0 `Client_ID` (`0x1F`) |
| `0x04` | `Sequence_Number` | 4 B (`I`) | Monotonic unsigned 32-bit sequence counter per sender |
| `0x08` | `Timestamp_1` | 8 B (`Q`) | Unsigned 64-bit microsecond timestamp (`T1`, `T_bcast`, or `T_target`) |
| `0x10` | `Timestamp_2` | 8 B (`Q`) | Unsigned 64-bit microsecond timestamp (`0`, `T2`, `T_target`, or `T_exec`) |
| `0x18` | `Aux_Field` | 4 B (`I`) | Server turnaround delta `T3 - T2` (us) or `Action_ID` |

When `DRP = 0`, `ACTION_CONFIRM` appends a 16-byte evaluation trailer (`!Qq`: unskewed ground-truth `t_true_exec` and frozen `theta_bar`, total 44 bytes). With `--key` / `CDDAP_KEY`, a 16-byte truncated HMAC-SHA256 tag is appended (max 60 bytes).

---

## Experimental Evaluation Results

All final measurements in `results/` were collected on **Ubuntu 26.04.1 LTS** (`7.0.0-48-generic x86_64`, VirtualBox 6 vCPUs) using real Linux kernel **`tc netem`** on loopback `lo` (`W = 17`, `LEAD_MS = 500 ms`, 4 Executors with injected skews `-35, +20, -15, +45 ms`, 5 seeded runs x 5 actions = 25 coordinated actions / 100 client-actions per scenario; 125 coordinated actions total).

### Summary Verdict (`results/summary_stats.csv`)

| Scenario | `tc netem` Profile | TRUE Divergence Min / Med / Max (ms) | Offset Error Min / Med / Max (us) | RTT Stddev Med (ms) | Drop / Lost / Expired | Limit & Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `baseline` | None (`noqueue`) | `0.247 / 0.518 / 0.876` | `24 / 105 / 156` | `1.606` | `0 / 0 / 0` | `<= 5 ms`, 0 misses: **PASS** |
| `symmetric_delay` | `delay 50ms` | `0.338 / 0.554 / 1.459` | `52 / 102 / 184` | `1.301` | `0 / 0 / 0` | `<= 15 ms`: **PASS** |
| `high_jitter` | `delay 40ms 20ms distribution normal` | `1.071 / 6.751 / 15.318` | `1271 / 3382 / 5781` | `27.463` | `0 / 0 / 0` | `<= 25 ms`: **PASS** |
| `bursty_loss` | `loss 5% 10%` | `0.144 / 0.338 / 0.940` | `19 / 68 / 222` | `1.947` | `0 / 3 / 0` | 0 expired: **PASS** |
| `late_drop_stress` (suppl.) | `delay 500ms 40ms distribution normal` | `0.225 / 10.627 / 24.125`* | `2668 / 5243 / 9885` | `56.054` | `49 / 0 / 3` | Supplementary late-drop proof |

*\*Computed over the 15 of 25 stress actions with at least two executing clients. In `bursty_loss`, 97 of 100 client-actions executed and 3 commands were lost in transit (2 in run 3, 1 in run 4) with 0 late drops and 0 expired executions.*

### Key Evaluation Plots

#### 1. Cross-Client Execution Divergence (`W = 17`, `tc_netem`)
Baseline, symmetric delay, and bursty loss achieve sub-millisecond median divergence (`0.338-0.554 ms`). High jitter remains well inside its 25 ms threshold (`6.751 ms` median, `15.318 ms` max).

![Cross-client divergence by scenario](results/plots/divergence_by_scenario.png)

#### 2. Adaptive Sync Convergence (`results/convergence_sync.csv`)
All four clients lock on sample #17 at `1.628-1.640 s` (`-149` to `+36 us` error), switch immediately to `100 ms` urgent polling upon `40 +/- 20 ms` jitter injection (`3.810-3.840 s`), and re-lock after exactly 17 clean samples at `9.246-9.334 s` (`-8` to `+68 us` residual error; peak-to-peak swing `4.62-9.88 ms`).

![Sync convergence and adaptive cadence](results/plots/sync_convergence.png)

#### 3. Command Outcomes & Deterministic Late Drops
Primary scenarios record 0 deadline misses (`97` executed, `3` lost in `bursty_loss`). The supplementary `late_drop_stress` scenario directly exercises the `FLAG_DRP` path with `49` deterministic late drops (`7-13` per run, median `10`) and `51` executions.

![Outcome of dispatched commands](results/plots/deadline_misses.png)

#### 4. Offline Estimator Replay & Why `W = 17` Was Chosen
Under independent Gaussian jitter, `corr(RTT, |offset error|) = 0.062` across `1,019` high-jitter probes. Widening `W` from `5` to `17` cuts lowest-RTT-half offset RMSE by **50.11%** (`7.767 ms` to `3.875 ms`), while retaining ~10x better protection than a plain mean against rare asymmetric queueing spikes (verified in `spike_model.py`).

![Offline estimator comparison](results/plots/estimator_comparison.png)

---

## Setup & Reproduction

### Environment

- **Core protocol:** Python 3.8+ standard library only (no third-party networking or game libraries).
- **Verified evaluation environment:** Ubuntu 26.04.1 LTS (`7.0.0-48-generic x86_64`), Python 3.14.4, `tc` (`iproute2-6.19.0`, `libbpf 1.6.3`), TShark 4.6.4, `matplotlib 3.10.7+dfsg1`, `numpy 2.3.5`.
- **Plot dependencies:** `pip install -r requirements-plots.txt`

### Quick Start & Tests

```bash
./run_baseline.sh                         # Linux / WSL2 / Git Bash baseline test
python run_windows.py                     # Windows / cross-platform quick check
python3 -m unittest discover -s tests -v  # Run 8 unit & integration tests
```

Manual execution: run `python3 server.py`, then launch four clients in separate terminals via `python3 client.py --client-id N --skew-ms X` for `N = 1..4`. For jittery links, match `server.py --sync-samples 17` with `client.py --window 17`.

### Automated `tc netem` Evaluation

```bash
# Run all 5 scenarios on loopback (requires Linux + root for tc netem and tcpdump)
sudo python3 evaluate_netem.py --runs 5 --actions 5 --window 17 --out results
> **Note on command count:** The harness default in `evaluate_netem.py` is `--runs 5 --actions 10` (**50 coordinated commands** per `netem` profile). The published outputs in `results/` were recorded with `--runs 5 --actions 5 --window 17` (**25 coordinated commands** × 4 clients = 100 client-actions per scenario). Pass `--actions 10` to reproduce the full 50-command run.


# Run clean -> 40+/-20 ms jitter -> clean convergence demo
sudo python3 evaluate_netem.py --convergence-demo --window 17 --out results

# Regenerate all 300 DPI plots and estimator_comparison.csv
python3 plot_results.py --results results

# Non-root / cross-platform development alternatives
python3 evaluate_netem.py --simulate-only   # userspace UDP relay (netem_proxy.py)
python3 evaluate_netem.py --dry-run         # print exact tc netem plan without executing
```

Exact kernel `tc netem` commands applied per run (with automatic teardown via `Netem.__exit__` and `SIGTERM` handler):

```bash
sudo tc qdisc add dev lo root netem delay 50ms seed 5401                                  # symmetric_delay
sudo tc qdisc add dev lo root netem delay 40ms 20ms distribution normal seed 5401         # high_jitter
sudo tc qdisc add dev lo root netem loss 5% 10% seed 5401                                 # bursty_loss
sudo tc qdisc add dev lo root netem delay 500ms 40ms distribution normal seed 5401        # late_drop_stress
sudo tc qdisc del dev lo root                                                             # cleanup
tc qdisc show dev lo                                                                      # verify: qdisc noqueue 0: root refcnt 2
```

### Transparent VirtualBox Timing-Control Note

On Windows-hosted VirtualBox, Hyper-V/VBS caused multi-second clocksource watchdog skips and idle vCPU wakeups caused 206-596 ms sleep overshoots (verified independently with a protocol-free 4-process barrier test). For the final `results/` run, Hyper-V/VBS was disabled on the host, 6 `nice -n 19` background busy loops kept the 6 vCPUs awake strictly during evaluation (terminated cleanly afterward), and `SPIN_MARGIN_US = 20000` (20 ms) was set in `client.py` to absorb residual ~9.8 ms VM wake jitter. No CDDAP framing, sync math, or drop logic was altered, and no runs were discarded. On bare-metal Linux, a 1-2 ms spin margin and no burners are expected to suffice.

---

## CLI Reference

### `server.py` (Master Node)

| Flag | Default | Meaning |
| :--- | :--- | :--- |
| `--host`, `--port` | `127.0.0.1`, `9000` | Bind address and UDP port |
| `--clients` | `4` | Minimum Executors required before dispatch (`1-31`) |
| `--lead-ms` | `500` | Command lead time in ms (`300-1000`) |
| `--actions` | `5` | Number of sequential `EXECUTE_AT` commands |
| `--action-interval-ms` | `800` | Spacing between commands (ms) |
| `--sync-samples` | `5` | Probes required per client before first dispatch (set to `17` for `W = 17`) |
| `--confirm-timeout-ms` | `1500` | Wait window after final `T_target` |
| `--start-timeout-s` | `60` | Exit with code `2` if clients fail to register |
| `--accept-ms` | `5` | TRUE divergence pass limit (ms) |
| `--log-dir`, `--csv-out` | `logs`, `None` | Log directory and action summary CSV |
| `--key` (or `CDDAP_KEY`) | `None` | Pre-shared key enabling 16-byte HMAC-SHA256 trailer |
| `--verbose` | `False` | Echo packet log to stdout |

Exit codes: `0` all actions passed, `1` at least one failed, `2` start timeout.

### `client.py` (Executor Node)

| Flag | Default | Meaning |
| :--- | :--- | :--- |
| `--client-id` (`--id`) | Required | Unique Executor ID (`1-31`) |
| `--server-host` (`--host`) | `127.0.0.1` | Master IP/hostname |
| `--server-port` (`--port`) | `9000` | Master UDP port |
| `--skew-ms` | `0` | Injected artificial clock skew (ms) |
| `--window` | `5` | Sliding-window size `W` (`17` in final evaluation) |
| `--burst-ms`, `--steady-ms` | `100`, `500` | Urgent vs. locked sync polling intervals (ms) |
| `--jitter-thresh-ms` | `5` | `sigma_RTT` lock threshold (ms) |
| `--duration` | `None` | Optional hard runtime cap (seconds) |
| `--idle-exit-s` | `3` | Clean exit after Master silence (seconds) |
| `--connect-timeout-s` | `60` | Exit if Master never responds (seconds) |
| `--log-dir`, `--key`, `--verbose` | | Same as `server.py` |

---

## Packet Inspection (Wireshark / `tcpdump`)

```bash
sudo tcpdump -i lo -X udp port 9000
wireshark -X lua_script:wireshark/cddap.lua results/pcap/baseline.pcap
```

Display filter: `udp.port == 9000` (add `|| udp.port == 9100` when inspecting `netem_proxy.py` relay captures).

---

## Repository Layout

```text
.
├── cddap_common.py      # Wire codec (!BBBBIQQI), EpochClock, OffsetEstimator, PacketLog
├── server.py            # Master Node (time authority, dispatcher, telemetry)
├── client.py            # Executor Node (FSM, adaptive sync, deadline execution)
├── evaluate_netem.py    # Automated Linux tc netem / relay test harness & CSV/PCAP collector
├── netem_proxy.py       # Cross-platform userspace UDP impairment relay (dev fallback)
├── plot_results.py      # 300 DPI Matplotlib plot generator & offline estimator replay
├── spike_model.py       # Synthetic Monte Carlo asymmetric spike comparison
├── run_baseline.sh      # Local Linux/WSL2 baseline launcher
├── run_windows.py       # Cross-platform baseline launcher
├── tests/               # Unit and integration tests (codec, sync, late-drop, HMAC)
├── wireshark/           # Custom Lua dissector (cddap.lua)
├── docs/                # Phase 2 & Phase 3 Mini-RFCs, Evaluation Report, Presentation slides
└── results/             # Final tc netem CSVs, per-run logs, PCAPs, and results/plots/ PNGs
```
