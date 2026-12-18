# CDDAP - Coordinated Deadline-Driven Action Protocol

CSE 351 Computer Networks, Fall 2026 · Project 3 · Team 54 Ammar Ahmed (24p0212) · Islam Bassem (24p0209) · Mohammed Osama (24p0211)

Demo videos (Phase 1 & Final): https://drive.google.com/file/d/1fuIn6z7fZgbiEgMoKwCn3gUDtFhR3lnZ/view?usp=drive_link

## Setup

Python 3.8+ and the standard library only. Final evaluation ran on Ubuntu 26.04.1 LTS (kernel 7.0.0-48-generic x86_64) in VirtualBox (6 vCPUs) with Python 3.14.4, tc (iproute2-6.19.0, libbpf 1.6.3), TShark 4.6.4, matplotlib 3.10.7+dfsg1, and numpy 2.3.5. Plots require `pip install -r requirements-plots.txt`.

## Run

```bash
./run_baseline.sh                     # Linux / WSL2 / Git Bash
python run_windows.py                 # any OS
python3 -m unittest discover -s tests -v
```

Manual: `python3 server.py`, then in four terminals `python3 client.py --client-id N --skew-ms X` for N = 1..4.

## server.py

| Flag | Default | Meaning |
| --- | --- | --- |
| `--host`, `--port` | 127.0.0.1, 9000 | bind address |
| `--clients` | 4 | executors to wait for (1-31) |
| `--lead-ms` | 500 | lead time, 300-1000 |
| `--actions` | 5 | sequential EXECUTE_AT rounds |
| `--action-interval-ms` | 800 | spacing between rounds |
| `--sync-samples` | 5 | probes required per client |
| `--confirm-timeout-ms` | 1500 | wait after the last deadline |
| `--start-timeout-s` | 60 | give up if clients never appear |
| `--accept-ms` | 5 | TRUE divergence pass limit |
| `--log-dir`, `--csv-out` | logs, none | outputs |
| `--key` (or `CDDAP_KEY`) | none | enable HMAC trailer |
| `--verbose` | off | echo packet log |

Exit status: 0 all pass, 1 some action failed, 2 never started.

## client.py

| Flag | Default | Meaning |
| --- | --- | --- |
| `--client-id` (`--id`) | required | 1-31 |
| `--server-host` (`--host`) | 127.0.0.1 | Master address |
| `--server-port` (`--port`) | 9000 | Master port |
| `--skew-ms` | 0 | injected clock error |
| `--window` | 5 | sample window W |
| `--burst-ms`, `--steady-ms` | 100, 500 | polling intervals |
| `--jitter-thresh-ms` | 5 | lock threshold on RTT std dev |
| `--duration` | none | stop after N seconds |
| `--idle-exit-s` | 3 | exit after Master silence |
| `--connect-timeout-s` | 60 | give up if Master never answers |
| `--log-dir`, `--key`, `--verbose` |  | as above |

For jittery links use `server.py --sync-samples 17` with `client.py --window 17`.

## Experiments

```bash
sudo python3 evaluate_netem.py --runs 5 --actions 5 --window 17 --out results
python3 evaluate_netem.py --simulate-only       # userspace relay, any OS
python3 evaluate_netem.py --dry-run             # print the tc commands
sudo python3 evaluate_netem.py --convergence-demo --window 17 --out results
python3 plot_results.py --results results
```

Options: `--iface`, `--runs`, `--actions`, `--window`, `--seed`, `--port`, `--out`, `--scenarios`, `--no-pcap`. Netem on `lo` affects all loopback traffic while it runs; rules are removed on exit or Ctrl+C (`tc qdisc show dev lo` returns `qdisc noqueue 0: root refcnt 2`). If a run is killed with SIGKILL: `sudo tc qdisc del dev lo root`.

`results/` holds the final `tc netem` measurements (Ubuntu 26.04.1 LTS, interface `lo`, W = 17, 5 runs x 5 actions = 25 actions per scenario, 125 total across 5 scenarios) and regenerated 300 DPI plots in `results/plots/`.

**VM timing note:** On Windows-hosted VirtualBox, idle vCPU wakeups caused 200-596 ms sleep overshoots. Final runs disabled Hyper-V/VBS on the host, ran 6 `nice -n 19` background CPU burners strictly during evaluation (terminated afterward), and used `SPIN_MARGIN_US = 20000` (20 ms) in `client.py`. On bare-metal Linux, a 1-2 ms spin margin and no burners are expected to suffice.

## Packet inspection

```bash
sudo tcpdump -i lo -X udp port 9000
wireshark -X lua_script:wireshark/cddap.lua results/pcap/baseline.pcap
```

Display filter: `udp.port == 9000` (add `|| udp.port == 9100` for relay runs).

## Layout

`cddap_common.py` `server.py` `client.py` `run_baseline.sh` `run_windows.py` `evaluate_netem.py` `netem_proxy.py` `plot_results.py` `spike_model.py` `tests/` `wireshark/` `docs/` `results/`
