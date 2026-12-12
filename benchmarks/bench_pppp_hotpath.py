#!/usr/bin/env python3
"""PPPP hot-path benchmark (T-05.1-01, T-05.1-02): per-packet send/recv cost, channel polling,
a simulated 720p video stream (through the API alone and through PPPPService.worker_run(), the
service loop that hands the frames to the video handlers, T-07.6-01), and draining a large
channel backlog.

Loopback UDP only, no printer. Logging stays at WARNING, as in production, so debug-only work
on the hot path shows up as cost. Run from the repository root, once per code version:

    python benchmarks/bench_pppp_hotpath.py            # table
    python benchmarks/bench_pppp_hotpath.py --json     # machine-readable

Numbers are per operation (microseconds) or CPU time per packet; compare runs on the same
machine. The stream case sends 1,500 one-kilobyte DRW packets, about one second of 720p H.264
from an M5, and charges the receiving side's CPU time to each packet.
"""

import argparse
import json
import logging
import os
import socket
import statistics
import sys
import time

sys.path.insert(0, os.getcwd())

from libflagship.pppp import Duid, P2PCmdType, PktDrw, PktDrwAck, Xzyh
from libflagship.ppppapi import AnkerPPPPAsyncApi, Channel, PPPPState

DUID = Duid.from_string("EUPRAKM-100000-BENCH")
PAYLOAD = os.urandom(1024)
# Datagrams sent before the receiver reads them. 100 x ~1 KB stays well inside the default
# receive buffer cap (net.core.rmem_max is about 208 KB on Raspberry Pi OS), so none are dropped.
BATCH = 100


def _pair():
    """An API bound to one loopback socket, talking to a peer socket."""
    api_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    api_sock.bind(("127.0.0.1", 0))
    api_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    peer.bind(("127.0.0.1", 0))
    peer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    api = AnkerPPPPAsyncApi(api_sock, duid=DUID, addr=peer.getsockname())
    api.state = PPPPState.Connected
    return api, peer


def _drain(sock):
    sock.setblocking(False)
    try:
        while True:
            sock.recv(65535)
    except BlockingIOError:
        pass
    finally:
        sock.setblocking(True)


def _per_op(fn, iters, rounds=5):
    """Median microseconds per call over a few rounds."""
    results = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        for _ in range(iters):
            fn()
        results.append((time.perf_counter() - t0) / iters * 1e6)
    return round(statistics.median(results), 3)


def bench_send(api, peer):
    drw = PktDrw(chan=1, index=1, data=PAYLOAD)
    ack = PktDrwAck(chan=1, count=1, acks=[1])
    out = {}
    n = 2000
    for name, pkt in (("send_drw_1k_us", drw), ("send_ack_us", ack)):
        samples = []
        for _ in range(5):
            t0 = time.perf_counter()
            for _ in range(n):
                api.send(pkt)
            samples.append((time.perf_counter() - t0) / n * 1e6)
            _drain(peer)
        out[name] = round(statistics.median(samples), 3)
    return out


def bench_recv(api, peer):
    raw = PktDrw(chan=1, index=1, data=PAYLOAD).pack()
    n = 2000
    samples = []
    for _ in range(5):
        elapsed = 0.0
        for _ in range(n // BATCH):
            for _ in range(BATCH):
                peer.sendto(raw, api.sock.getsockname())
            t0 = time.perf_counter()
            for _ in range(BATCH):
                api.recv(timeout=1.0)
            elapsed += time.perf_counter() - t0
        samples.append(elapsed / n * 1e6)
    return {"recv_drw_1k_us": round(statistics.median(samples), 3)}


def bench_idle_poll(api):
    """api.poll() with nothing to receive and nothing queued: the per-iteration overhead the
    service's drain loop pays once per received packet."""
    return {"poll_idle_us": _per_op(lambda: api.poll(timeout=0), 5000)}


def bench_stream(api, peer, packets=1500):
    """1,500 DRW packets in, one ACK out each, drained the way PPPPService does."""
    raws = [PktDrw(chan=1, index=i, data=PAYLOAD).pack() for i in range(packets)]
    samples = []
    for _ in range(5):
        api.chans[1] = Channel(1)
        cpu = 0.0
        for start in range(0, packets, BATCH):
            batch = raws[start : start + BATCH]
            for raw in batch:
                peer.sendto(raw, api.sock.getsockname())
            c0 = time.process_time()
            got = 0
            while got < len(batch):
                if api.poll(timeout=1.0) is None:
                    raise RuntimeError(f"stream: {len(batch) - got} packet(s) lost on loopback")
                got += 1
            cpu += time.process_time() - c0
            _drain(peer)  # the ACKs
        samples.append(cpu / packets * 1e6)
        api.chans[1].rx.clear()
    return {"stream_cpu_us_per_pkt": round(statistics.median(samples), 3)}


def bench_service_stream(api, peer, packets=1500):
    """The stream case through PPPPService.worker_run(): each DRW packet carries one XZYH video
    frame, and the CPU time of the service loop (poll, drain, frame parsing, handler dispatch)
    is charged to each packet."""
    import threading

    from web.service.pppp import PPPPService

    frame = Xzyh(
        cmd=P2PCmdType.P2P_SEND_FILE,
        len=len(PAYLOAD) - 16,
        unk0=0,
        unk1=0,
        chan=1,
        sign_code=0,
        unk3=0,
        dev_type=0,
        data=PAYLOAD[16:],
    ).pack()
    raws = [PktDrw(chan=1, index=i, data=frame).pack() for i in range(packets)]
    frames = [0]

    def handler(item):
        frames[0] += 1

    svc = object.__new__(PPPPService)
    svc._api = api
    svc.wanted = True
    svc._handler_lock = threading.Lock()
    svc.xzyh_handlers = [handler]
    samples = []
    for _ in range(5):
        api.chans[1] = Channel(1)
        cpu = 0.0
        for start in range(0, packets, BATCH):
            batch = raws[start : start + BATCH]
            for raw in batch:
                peer.sendto(raw, api.sock.getsockname())
            frames[0] = 0
            c0 = time.process_time()
            for _ in range(len(batch)):
                svc.worker_run(timeout=1.0)
                if frames[0] >= len(batch):
                    break
            cpu += time.process_time() - c0
            if frames[0] != len(batch):
                raise RuntimeError(f"service stream: {len(batch) - frames[0]} frame(s) lost on loopback")
            _drain(peer)  # the ACKs
        samples.append(cpu / packets * 1e6)
    return {"service_stream_cpu_us_per_pkt": round(statistics.median(samples), 3)}


def bench_backlog(mib=10):
    """Channel.write() of a large payload, then poll/ack until the backlog is empty."""
    ch = Channel(1, max_in_flight=64)
    payload = os.urandom(mib * 1024 * 1024)
    t0 = time.perf_counter()
    ch.write(payload, block=False)
    write_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    sent = 0
    while ch.backlog or ch.txqueue:
        out = ch.poll()
        sent += len(out)
        if out:
            ch.rx_ack([p.index for p in out])
    drain_ms = (time.perf_counter() - t0) * 1000
    return {
        f"backlog_{mib}mib_write_ms": round(write_ms, 1),
        f"backlog_{mib}mib_drain_ms": round(drain_ms, 1),
        f"backlog_{mib}mib_packets": sent,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)

    api, peer = _pair()
    results = {}
    results.update(bench_send(api, peer))
    results.update(bench_recv(api, peer))
    results.update(bench_idle_poll(api))
    results.update(bench_stream(api, peer))
    results.update(bench_service_stream(api, peer))
    results.update(bench_backlog(10))
    results.update(bench_backlog(50))
    api.sock.close()
    peer.close()

    if args.json:
        print(json.dumps(results, indent=1))
    else:
        for key, value in results.items():
            print(f"{key:30} {value}")


if __name__ == "__main__":
    main()
