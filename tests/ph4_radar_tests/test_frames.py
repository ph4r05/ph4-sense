"""ph4_radar frame assembly, staleness, NA handling, slot jumps and replay."""

import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "ph4_radar"))

from ph4_radar import cli  # noqa: E402
from ph4_radar.frames import FrameAssembler, SlotJumpCounter, clean  # noqa: E402


def feed_target(a, slot, x, y, d, ts, speed=0):
    for k, v in (("x", x), ("y", y), ("distance", d), ("speed", speed)):
        a.update(f"ld2450_target-{slot}_{k}", v, ts)


def test_clean():
    assert clean(5) == 5.0 and clean(True) == 1.0
    assert clean(None) is None and clean("NA") is None and clean(float("nan")) is None


def test_ignores_non_radar_entities():
    a = FrameAssembler()
    assert not a.update("co2", 700, 0)
    assert a.update("ld2450_target-1_x", 1, 0) and a.update("ld2412_still_energy", 5, 0)


def test_valid_target_and_nearest():
    a = FrameAssembler()
    feed_target(a, 1, -385, 800, 876, 10.0, speed=-80)
    feed_target(a, 2, 100, 600, 610, 10.0)
    f = a.frame(10.5)
    assert [t.slot for t in f.targets] == [1, 2]
    assert f.targets[0].speed == -80
    assert f.nearest == 610


def test_stale_and_empty_slots_dropped():
    a = FrameAssembler(stale_s=2.0)
    feed_target(a, 1, 10, 20, 30, 0.0)
    assert len(a.frame(1.9).targets) == 1
    assert a.frame(2.5).targets == []  # no fresh update -> gone
    feed_target(a, 2, 0, 0, 0, 3.0)  # distance 0 = empty slot
    feed_target(a, 3, None, 5, 5, 3.0)  # NA coordinate
    assert a.frame(3.1).targets == []


def test_ld2412_and_counts_in_frame():
    a = FrameAssembler()
    a.update("ld2412_still_distance", 159, 0)
    a.update("ld2450_presence_target_count", 1, 0)
    f = a.frame(0)
    assert f.ld2412["ld2412_still_distance"] == 159
    assert f.counts["ld2450_presence_target_count"] == 1
    json.dumps(f.to_dict())  # serialisable


def test_slot_jump_counter():
    a, j = FrameAssembler(), SlotJumpCounter(jump_mm=800, max_gap_s=1.0)
    feed_target(a, 1, 0, 1000, 1000, 0.0)
    j.feed(a.frame(0.0))
    feed_target(a, 1, 50, 1050, 1050, 0.25)  # normal walking step
    assert j.feed(a.frame(0.25)) == 0
    feed_target(a, 1, 2000, 3000, 3600, 0.5)  # slot 1 now someone else
    assert j.feed(a.frame(0.5)) == 1
    assert (j.jumps, j.pairs) == (1, 2)


def test_replay(tmp_path, capsys):
    rec = tmp_path / "r.jsonl"
    rows = []
    for i in range(8):  # 2 s of one person walking away, 4 updates per 0.25 s
        t = 100 + i * 0.25
        rows += [
            {"t": t, "id": f"ld2450_target-1_{k}", "v": v}
            for k, v in (("x", 0), ("y", 500 + 50 * i), ("distance", 500 + 50 * i), ("speed", 200))
        ]
    rows.append({"t": 101, "id": "co2", "v": 650})
    rec.write_text("\n".join(json.dumps(r) for r in rows))
    cli.main(["replay", str(rec), "--frames"])
    out = capsys.readouterr().out.strip().splitlines()
    frames = [json.loads(line) for line in out[:-1]]
    assert len(frames) == 8 and all(len(f["targets"]) == 1 for f in frames)
    assert frames[-1]["targets"][0]["y"] == 850
    assert "slot_jumps=0/7" in out[-1]
