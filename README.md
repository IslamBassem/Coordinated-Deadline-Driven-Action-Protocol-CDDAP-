# CDDAP — Coordinated Deadline-Driven Action Protocol

CSE 351 Computer Networks, Fall 2026 · Project 3 · Team 54
Ammar Ahmed (24p0212) · Islam Bassem (24p0209) · Mohammed Osama (24p0211)

Phase 1 demo video: https://drive.google.com/file/d/1fuIn6z7fZgbiEgMoKwCn3gUDtFhR3lnZ/view?usp=drive_link

## Setup

Python 3.8+ and the standard library only. Developed and tested on Linux with Python 3.12;
Windows has not been re-tested since Phase 1. Plots need `pip install -r requirements-plots.txt`.

## Run

```bash
./run_baseline.sh                     # Linux / WSL2 / Git Bash
python run_windows.py                 # any OS
python3 -m unittest discover -s tests -v
```

Manual: `python3 server.py`, then in four terminals
`python3 client.py --client-id N --skew-ms X` for N = 1..4.

## server.py

| Flag | Default | Meaning |
|---|---|---|
| `--host`, `--port` | 127.0.0.1, 9000 | bind address |
| `--clients` | 4 | executors to wait for (1–31) |
| `--lead-ms` | 500 | lead time, 300–1000 |
| `--actions` | 5 | sequential EXECUTE_AT rounds |
| `--action-interval-ms` | 800 | spacing between rounds |
| `--sync-samples` | 5 | probes required per client |
| `--confirm-timeout-ms` | 1500 | wait after the last deadline |
| `--start-timeout-s` | 60 | give up if clients never appear |
| `--accept-ms` | 5 | TRUE divergence pass limit |
| `--log-dir`, `--csv-out` | logs, none | outputs |
| `--key` (or `CDDAP_KEY`) | none | enable HMAC trailer |
| `--realtime` | off | SCHED_FIFO priority (Linux, root) |
| `--verbose` | off | echo packet log |

Exit status: 0 all pass, 1 some action failed, 2 never started.

## client.py

| Flag | Default | Meaning |
|---|---|---|
| `--client-id` (`--id`) | required | 1–31 |
| `--server-host` (`--host`) | 127.0.0.1 | Master address |
| `--server-port` (`--port`) | 9000 | Master port |
| `--skew-ms` | 0 | injected clock error |
| `--window` | 5 | sample window W |
| `--burst-ms`, `--steady-ms` | 100, 500 | polling intervals |
| `--jitter-thresh-ms` | 5 | lock threshold on RTT std dev |
| `--spin-margin-ms` | 2 | final busy-wait before the deadline (spec default 2) |
| `--realtime` | off | SCHED_FIFO priority (Linux, root) |
| `--duration` | none | stop after N seconds |
| `--idle-exit-s` | 3 | exit after Master silence |
| `--connect-timeout-s` | 60 | give up if Master never answers |
| `--log-dir`, `--key`, `--verbose` | | as above |

For jittery links use `server.py --sync-samples 17` with `client.py --window 17`.

## Experiments

```bash
sudo python3 evaluate_netem.py                  # tc netem on lo (Linux, root)
python3 evaluate_netem.py --simulate-only       # userspace relay, any OS
python3 evaluate_netem.py --dry-run             # print the tc commands
sudo python3 evaluate_netem.py --convergence-demo
python3 plot_results.py
```

Options: `--spin-margin-ms`, `--realtime` (pass through to the nodes), `--iface`, `--runs`, `--actions`, `--window`, `--seed`, `--port`, `--out`, `--scenarios`,
`--no-pcap`. Netem on `lo` affects all loopback traffic while it runs; rules are removed on
exit or Ctrl+C. If a run is killed with SIGKILL: `sudo tc qdisc del dev lo root`.

`results/` holds the real `tc netem` measurements (Ubuntu, interface `lo`, W = 5, 5 runs x 5 actions). `results_relay_sandbox/` holds earlier development runs through the userspace relay `netem_proxy.py`; do not report those as netem results.

If clients wake up late on a virtual machine (large TRUE divergence while offset error stays small), try
`sudo python3 evaluate_netem.py --realtime --spin-margin-ms 30` with more vCPUs and the host on mains power.

## Packet inspection

```bash
sudo tcpdump -i lo -X udp port 9000
wireshark -X lua_script:wireshark/cddap.lua results/pcap/baseline.pcap
```
Display filter: `udp.port == 9000` (add `|| udp.port == 9100` for relay runs).

## Layout

`cddap_common.py` `server.py` `client.py` `run_baseline.sh` `run_windows.py`
`evaluate_netem.py` `netem_proxy.py` `plot_results.py` `spike_model.py`
`tests/` `wireshark/` `docs/` `results/`
