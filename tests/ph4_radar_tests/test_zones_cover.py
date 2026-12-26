"""Zones: multi-rectangle zones; optional check that a real config covers its room box exactly once.

Set PH4RADAR_COVER_CONFIG=/path/to/config.yaml to run the coverage check (private configs stay out of this repo).
"""

import os

import pytest
import yaml

from ph4_radar.occupancy import OccupancyConfig, Zone

CONFIG = os.environ.get("PH4RADAR_COVER_CONFIG", "")


def test_multi_rect_zone():
    z = Zone.from_dict("l", [{"x": [0, 100], "y": [0, 100]}, {"x": [100, 0], "y": [100, 300]}])
    assert z.contains_xy(50, 50) and z.contains_xy(50, 250)
    assert not z.contains_xy(150, 250)
    single = Zone.from_dict("s", {"x": [10, 0], "y": [0, 5]})
    assert single.rects() == [(0.0, 10.0, 0.0, 5.0)]


@pytest.mark.skipif(not os.path.isfile(CONFIG), reason="PH4RADAR_COVER_CONFIG not set")
def test_config_zones_cover_room_once():
    cfg = OccupancyConfig.from_dict(yaml.safe_load(open(CONFIG))["occupancy"])
    r = cfg.room
    bad = []
    for x in range(int(r.x_min) + 25, int(r.x_max), 50):  # cell centres, 5 cm grid: boundaries don't count
        for y in range(int(r.y_min) + 25, int(r.y_max), 50):
            hits = [z.name for z in cfg.zones if z.contains_xy(x, y)]
            if len(hits) != 1:
                bad.append((x, y, hits))
    assert not bad, f"{len(bad)} cells not covered exactly once, e.g. {bad[:5]}"
