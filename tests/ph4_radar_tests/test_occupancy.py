"""ph4_radar occupancy, zones and digests on synthetic frames (cases taken from the 2026-12 test session)."""

import pytest

from ph4_radar.frames import Frame, Target
from ph4_radar.occupancy import OccupancyConfig, OccupancyEngine
from ph4_radar.pipeline import Pipeline

CFG = {
    "exit_delay_s": 60,
    "zones": {"desk": {"x": [-800, 200], "y": [200, 1100]}, "door": {"x": [1000, 2500], "y": [600, 2000]}},
    "room": {"x": [-1700, 2600], "y": [0, 3400]},
}


def frame(ts, *targets, ld2412=False):
    ts_targets = [Target(i + 1, x, y, (x * x + y * y) ** 0.5, speed) for i, (x, y, speed) in enumerate(targets)]
    return Frame(ts, ts_targets, {}, {"ld2412_presence": 1.0 if ld2412 else 0.0})


def run(engine, frames):
    return [engine.step(f) for f in frames]


def ticks(t0, t1, dt=0.25):
    t = t0
    while t < t1:
        yield round(t, 2)
        t += dt


def test_single_reading_ghost_is_ignored():
    e = OccupancyEngine(OccupancyConfig.from_dict(CFG))
    states = run(e, [frame(t, (-300, 700, 0)) if t == 1.0 else frame(t) for t in ticks(0, 10)])
    assert not any(s.occupied for s in states)


def test_target_outside_room_is_ignored():
    e = OccupancyEngine(OccupancyConfig.from_dict(CFG))
    states = run(e, [frame(t, (-900, 7200, 300)) for t in ticks(0, 20)])  # outside, behind the window
    assert not any(s.occupied for s in states) and e.outside == 1


def test_cables_in_front_of_the_sensor_are_ignored():
    cables = [frame(t, (-40, 140, 80)) for t in ticks(0, 120)]
    assert run(OccupancyEngine(OccupancyConfig.from_dict(CFG)), cables)[-1].occupied  # off by default
    e = OccupancyEngine(OccupancyConfig.from_dict({**CFG, "min_distance_mm": 300}))
    states = run(e, cables)
    assert not any(s.occupied or any(s.zones.values()) for s in states)
    # a person beside the cables counts as one, and leaning in close is held by the LD2412
    states = run(e, [frame(t, (-40, 140, 0), (-350, 750, 0), ld2412=True) for t in ticks(120, 130)])
    assert states[-1].occupied and states[-1].people_count == 1 and states[-1].zones["desk"]
    states = run(e, [frame(t, (-50, 250, 0), ld2412=True) for t in ticks(130, 300)])
    assert states[-1].occupied


def test_sit_still_with_ld2412_then_leave():
    e = OccupancyEngine(OccupancyConfig.from_dict(CFG))
    walk_in = [frame(t, (1500, 1200, -400)) for t in ticks(0, 3)]
    sit = [frame(t, (-350, 750, 0)) for t in ticks(3, 60)]
    lost = [frame(t, ld2412=True) for t in ticks(60, 80)]  # LD2450 lost the still person, LD2412 still sees them
    gone = [frame(t) for t in ticks(80, 200)]
    states = run(e, walk_in + sit + lost + gone)
    by_t = {f.ts: s for f, s in zip(walk_in + sit + lost + gone, states)}
    assert by_t[2.0].occupied and by_t[2.0].zones["door"]
    assert by_t[30.0].people_count == 1 and by_t[30.0].zones["desk"] and not by_t[30.0].zones["door"]
    assert by_t[79.75].occupied  # held by the LD2412
    assert by_t[139.0].occupied and not by_t[140.0].occupied  # 60 s after the last presence
    assert by_t[140.0].people_count == 0


def test_people_count_is_median_and_two_people():
    e = OccupancyEngine(OccupancyConfig.from_dict(CFG))
    fr = [frame(t, (-350, 750, 0), (500, 2000, 300)) for t in ticks(0, 10)]
    fr += [frame(t, (-350, 750, 0), (500, 2000, 300)) if t != 10.5 else frame(t, (-350, 750, 0)) for t in ticks(10, 12)]
    states = run(e, fr)
    assert states[-1].people_count == 2  # one dropped reading does not change the median


def test_pipeline_digest_window():
    p = Pipeline(OccupancyConfig.from_dict(CFG), digest_s=60)
    digests = []
    for t in ticks(1000, 1125):
        if t < 1060:
            for k, v in (("x", -350), ("y", 750), ("distance", 830), ("speed", 0)):
                p.update(f"ld2450_target-1_{k}", v, t)
        r = p.tick(t)
        if r.digest:
            digests.append(r.digest)
    assert len(digests) == 2
    d0 = digests[0]
    assert d0["count_max"] == 1 and d0["occupied_s"] > 58 and d0["zone_desk_dwell_s"] > 55
    assert d0["nearest_mm_min"] == 830 and d0["outside_s"] == 0
    assert digests[1]["occupied_s"] == 60.0  # exit delay keeps it occupied after the target is gone
    assert p.silent_for(1125.0) > 60


def test_empty_room_is_not_a_silent_sensor():
    """The radar sends nothing in an empty room; uptime every 60 s must keep the sensor alive until the exit."""
    p = Pipeline(OccupancyConfig.from_dict(CFG), digest_s=60)
    occupied_at, silent_max, digests = {}, 0.0, 0
    for t in ticks(1000, 1600):
        if t % 60 == 0:
            p.update("uptime", t, t)
        if t < 1060:
            for k, v in (("x", -350), ("y", 750), ("distance", 830), ("speed", 0)):
                p.update(f"ld2450_target-1_{k}", v, t)
        r = p.tick(t)
        occupied_at[t] = r.state.occupied
        digests += bool(r.digest)
        silent_max = max(silent_max, p.silent_for(t) or 0.0)
    assert occupied_at[1050.0] and not occupied_at[1130.0]
    assert digests == 9 and silent_max < 61  # the daemon's default limit is 180 s


def test_digest_sensors_force_update():
    mqtt = pytest.importorskip("paho.mqtt.client")
    if not hasattr(mqtt, "CallbackAPIVersion"):
        pytest.skip("ph4_radar needs paho-mqtt >= 2")
    from ph4_radar.mqtt_pub import Publisher

    pub = Publisher("192.0.2.1", "room1", ["desk"])
    d = pub.discovery_payloads()
    digest = [v for k, v in d.items() if "_digest_" in k]
    assert digest and all(v["force_update"] for v in digest)
    assert all(v["availability_topic"] == "ph4radar/room1/status" for v in d.values())
    assert d["homeassistant/binary_sensor/ph4radar_room1_zone_desk/config"]["state_topic"] == "ph4radar/room1/state"
