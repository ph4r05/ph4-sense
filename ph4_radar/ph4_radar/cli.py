"""ph4-radar command line.

  ph4-radar live   [--host H] [--record raw.jsonl] [--frames] [--duration S] [--stats 10]
  ph4-radar replay raw.jsonl [--frames] [--tick 0.25]

Milestone 1: connect, assemble frames, record raw state updates (JSONL: {"t","id","v"}),
print rate / frame / slot-jump statistics. MQTT digests come in milestone 2.
Config: env vars or /etc/ph4radar.env / ./.env: APOLLO_HOST, ESPHOME_PORT, ESPHOME_API_KEY.
"""

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from collections import Counter
from typing import Optional, TextIO

from .frames import FrameAssembler, SlotJumpCounter

log = logging.getLogger("ph4_radar")


def load_env(paths=("/etc/ph4radar.env", ".env")) -> None:
    """Fill os.environ from simple KEY=VALUE files without overriding existing vars."""
    for p in paths:
        if not os.path.exists(p):
            continue
        for line in open(p):
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


class Stats:
    def __init__(self):
        self.t0 = None
        self.updates = Counter()
        self.frames = 0
        self.frames_with_targets = 0
        self.max_targets = 0
        self.jumps = SlotJumpCounter()

    def on_update(self, oid: str, ts: float) -> None:
        self.t0 = self.t0 or ts
        self.updates[oid] += 1

    def on_frame(self, f) -> None:
        self.frames += 1
        if f.targets:
            self.frames_with_targets += 1
        self.max_targets = max(self.max_targets, len(f.targets))
        self.jumps.feed(f)

    def report(self, now: float) -> str:
        dt = max(now - (self.t0 or now), 1e-6)
        radar = {k: v for k, v in self.updates.items() if k.startswith(("ld2450", "ld2412"))}
        top = ", ".join(f"{k}={v / dt:.2f}/s" for k, v in sorted(radar.items(), key=lambda kv: -kv[1])[:6])
        return (
            f"{dt:6.0f}s updates={sum(self.updates.values())} radar_rate={sum(radar.values()) / dt:.1f}/s "
            f"frames={self.frames} with_targets={self.frames_with_targets} max_targets={self.max_targets} "
            f"slot_jumps={self.jumps.jumps}/{self.jumps.pairs} | top: {top or '-'}"
        )


# Not written to recordings: network identifiers of the device (recordings may be committed).
RECORD_SKIP = frozenset({"ip_address", "mac_address", "ssid", "bssid", "ld2412_bt_mac", "ld2450_bt_mac"})


async def cmd_live(a) -> None:
    from .collector import run_collector

    host = a.host or os.environ.get("APOLLO_HOST")
    if not host:
        raise SystemExit("no sensor address: set APOLLO_HOST or use --host")
    port = int(os.environ.get("ESPHOME_PORT", "6053"))
    psk = os.environ.get("ESPHOME_API_KEY") or None
    asm, stats = FrameAssembler(), Stats()
    rec: Optional[TextIO] = open(a.record, "a", buffering=1) if a.record else None
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    def on_state(oid: str, value, ts: float) -> None:
        stats.on_update(oid, ts)
        asm.update(oid, value, ts)
        if rec and oid not in RECORD_SKIP:
            v = value if isinstance(value, (int, float, str, bool)) or value is None else str(value)
            rec.write(json.dumps({"t": round(ts, 3), "id": oid, "v": v}) + "\n")

    async def ticker() -> None:
        next_report = time.time() + a.stats
        while not stop.is_set():
            f = asm.frame(time.time())
            stats.on_frame(f)
            if a.frames and f.targets:
                print(json.dumps(f.to_dict()), flush=True)
            if time.time() >= next_report:
                log.info(stats.report(time.time()))
                next_report += a.stats
            try:
                await asyncio.wait_for(stop.wait(), timeout=a.tick)
            except asyncio.TimeoutError:
                pass

    if a.duration:
        loop.call_later(a.duration, stop.set)
    log.info("live: host=%s port=%s encryption=%s record=%s", host, port, "yes" if psk else "no", a.record or "-")
    try:
        await asyncio.gather(run_collector(host, on_state, port, psk, stop), ticker())
    finally:
        log.info("final: %s", stats.report(time.time()))
        if rec:
            rec.close()


def cmd_replay(a) -> None:
    asm, stats = FrameAssembler(), Stats()
    events = sorted((json.loads(line) for line in open(a.file) if line.strip()), key=lambda e: e["t"])
    if not events:
        print("empty recording")
        return
    t, i, end = events[0]["t"], 0, events[-1]["t"]
    while t <= end:
        while i < len(events) and events[i]["t"] <= t:
            e = events[i]
            stats.on_update(e["id"], e["t"])
            asm.update(e["id"], e["v"], e["t"])
            i += 1
        f = asm.frame(t)
        stats.on_frame(f)
        if a.frames and f.targets:
            print(json.dumps(f.to_dict()))
        t += a.tick
    print(stats.report(end))


def main(argv=None) -> None:
    load_env()
    ap = argparse.ArgumentParser(
        prog="ph4-radar", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lv = sub.add_parser("live", help="connect to the sensor")
    lv.add_argument("--host")
    lv.add_argument("--record", help="append raw state updates to this JSONL file")
    lv.add_argument("--frames", action="store_true", help="print frames with targets as JSON lines")
    lv.add_argument("--tick", type=float, default=0.25, help="frame sampling period [s]")
    lv.add_argument("--stats", type=float, default=10.0, help="stats log period [s]")
    lv.add_argument("--duration", type=float, help="stop after N seconds")
    rp = sub.add_parser("replay", help="replay a recording offline")
    rp.add_argument("file")
    rp.add_argument("--frames", action="store_true")
    rp.add_argument("--tick", type=float, default=0.25)
    a = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    if a.cmd == "live":
        asyncio.run(cmd_live(a))
    else:
        cmd_replay(a)


if __name__ == "__main__":
    main()
