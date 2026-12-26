import datetime
import json
import os
from datetime import time
from enum import Enum, auto
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import appdaemon.plugins.hass.hassapi as hass
import requests

# Policy engine lives next to this file in the AppDaemon apps directory.
from blinds_policy import Action, BlindsPolicy, PolicyError
from lux_dusk import LuxDuskDetector


class BlindsState(Enum):
    INITIAL = auto()
    MORNING_SCHEME = auto()
    AFTERNOON_UP = auto()
    DUSK_MODE = auto()
    PRIVACY_MODE = auto()
    NIGHT_VENT = auto()
    NIGHT_MODE = auto()
    PRE_DAWN_MODE = auto()


class Blinds(hass.Hass):
    """
    TODO: collect manual state changes. manual state change cancels the next routine
    TODO: add pause automation toggle
    TODO: add sync - sets state appropriate for this time of a day
    TODO: add new webhook to listen for all manual blinds movements. collect it
    """

    BLIND_LIV_BIG = "LivBig"
    BLIND_LIV_DOOR = "LivDoor"
    BLIND_BEDROOM = "Bedroom"
    BLIND_STUDY = "Study"
    BLIND_SKLAD = "Sklad"
    ALL_BLINDS = [BLIND_LIV_BIG, BLIND_LIV_DOOR, BLIND_BEDROOM, BLIND_STUDY, BLIND_SKLAD]
    ALL_WINDOW_BLINDS = [BLIND_LIV_BIG, BLIND_BEDROOM, BLIND_STUDY, BLIND_SKLAD]
    OPEN_HALF = 0.9
    OPEN_PRIVACY = 0.7
    DEFAULT_RECENT_WINDOW = datetime.timedelta(hours=4)

    # The evening timers (pre-dusk, dusk) leave a blind alone for this long after somebody moved it (scene or wall switch)
    MANUAL_CLOSED_WINDOW = datetime.timedelta(hours=4)
    MANUAL_OTHER_WINDOW = datetime.timedelta(hours=1)  # shorter, so that opened blinds still close at dusk

    # Wall switches: HA has event.<prefix>_input_0 (up) and _input_1 (down), the state is the time of the last press.
    # The prefix is the ha_name of the blind, except for these.
    INPUT_PREFIX = {BLIND_LIV_DOOR: "custom_name"}

    # Commands to the Shelly covers
    REQ_TIMEOUT = (3, 5)  # connect, read [s]
    RETRY_DELAYS = (2, 5, 15)  # [s] waits before the 2nd, 3rd and 4th attempt
    VERIFY_DELAY = 4  # [s] after a move command; a lost command shows as a stopped cover off its target
    POS_TOLERANCE = 5  # [%] covers end a few % off after the slats are tilted

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.blinds = None
        self.policy: Optional[BlindsPolicy] = None
        self.weekdays_open_time: Optional[datetime.time] = None
        self.weekends_open_time: Optional[datetime.time] = None
        self.guest_weekdays_open_time: Optional[datetime.time] = None
        self.guest_weekends_open_time: Optional[datetime.time] = None
        self.guest_mode: bool = False
        self.automation_enabled: bool = True
        self.bedroom_automation_enabled: bool = True
        self.night_venting_enabled: bool = True
        self.close_on_dawn_enabled: bool = True
        self.dusk_automation_enabled = True
        self.full_open_automation_enabled = None
        self.morning_automation_enabled = None
        self.morning_weekend_automation_enabled = None
        self.winter_mode: bool = False
        self.living_position: int = 40
        self.living_tilt: float = 0.2
        self.tilt: float = 0.9

        self.next_dawn_time: Optional[datetime.datetime] = None
        self.next_dusk_time: Optional[datetime.datetime] = None
        self.next_noon_time: Optional[datetime.datetime] = None
        self.next_sunrise_time: Optional[datetime.datetime] = None
        self.next_sunset_time: Optional[datetime.datetime] = None
        self.next_midnight_time: Optional[datetime.datetime] = None
        self.dusk_offset: datetime.time = datetime.time(hour=12)
        self.pre_dusk_offset: datetime.time = datetime.time(hour=12)
        self.pre_dawn_offset: datetime.time = datetime.time(hour=12)
        self.current_state = BlindsState.INITIAL
        self.morning_adjusted_time = None
        self.morning_timer = None
        self.pre_dusk_timer = None
        self.pre_dusk_adjusted_time = None
        self.dusk_timer = None
        self.dusk_adjusted_time = None
        self.dawn_timer = None
        self.dawn_adjusted_time = None
        self.last_morning_event: Optional[datetime.time] = None
        self.last_morning_context_event: Optional[datetime.time] = None
        # Last scene requested through HA or wall switch press per blind: (time, closed). Timers do not write here.
        self.manual_moves: Dict[str, Tuple[datetime.datetime, bool]] = {}
        self.wall_inputs: Dict[str, Tuple[str, bool]] = {}  # event entity -> (blind, closing)

        self.field_weekdays_open_time = None
        self.field_weekends_open_time = None
        self.field_guest_mode = None
        self.field_automation_enabled = None
        self.field_guest_weekdays_open_time = None
        self.field_guest_weekends_open_time = None
        self.field_bedroom_automation_enabled = None
        self.field_dusk_offset = None
        self.field_dusk_automation_enabled = None
        self.field_full_open_automation_enabled = None
        self.field_night_venting_enabled = None
        self.field_close_on_dawn_enabled = None
        self.field_morning_automation_enabled = None
        self.field_morning_weekend_automation_enabled = None
        self.field_blinds_pre_dusk_offset = None
        self.field_sunset_offset_time = None
        self.field_full_open_time = None
        self.field_full_close_time = None
        self.field_winter_mode = None
        self.field_living_position = None
        self.field_living_tilt = None
        self.field_tilt = None

        # Latest command per blind. A newer command replaces it, so pending retries of the old one stop.
        self.commands: Dict[str, Dict[str, Any]] = {}
        self.command_seq = 0

        self.holiday_checker = CzechHolidayChecker()

        # Optional dusk from a light sensor (apps.yaml `lux_dusk`), the dusk timer stays as the fallback
        self.lux_dusk: Optional[LuxDuskDetector] = None
        self.lux_dusk_sensor: Optional[str] = None
        self.lux_dusk_earliest: datetime.time = datetime.time(hour=13)
        self.lux_dusk_after_pre_dusk = datetime.timedelta(minutes=10)
        self.lux_dusk_blind: Optional[str] = None  # the blind in front of the sensor
        self.lux_dusk_min_position = 90  # [%] lux counts when that blind is at least this far up ...
        self.lux_dusk_flat_tilt: Tuple[float, float] = (30.0, 70.0)  # [%] ... or its slats are about flat (vented)
        self.lux_dusk_blind_up: Optional[bool] = None  # last seen, to log changes only
        self.dusk_done_on: Optional[datetime.date] = None

    def initialize(self):
        self.blinds = {x["name"]: x for x in self.args["blinds"]}
        self._load_policy()
        self.field_weekdays_open_time = self.args["weekdays_open_time"]
        self.field_weekends_open_time = "input_datetime.blinds_weekends_open_time"
        self.field_guest_weekdays_open_time = self.args["guest_weekdays_open_time_input"]
        self.field_guest_weekends_open_time = "input_datetime.blinds_weekends_guest_open_time"
        self.field_guest_mode = self.args["guest_mode_input"]
        self.field_automation_enabled = self.args["automation_enabled_input"]
        self.field_bedroom_automation_enabled = self.args["bedroom_automation_enabled_input"]
        self.field_night_venting_enabled = self.args["night_venting_enabled_input"]
        self.field_close_on_dawn_enabled = self.args["close_on_dawn_enabled_input"]
        self.field_dusk_offset = self.args["dusk_offset_input"]
        self.field_dusk_automation_enabled = self.args["dusk_automation_enabled_input"]
        self.field_full_open_automation_enabled = self.args["full_open_automation_enabled_input"]
        self.field_blinds_pre_dusk_offset = self.args["blinds_pre_dusk_offset_input"]
        self.field_morning_automation_enabled = "input_boolean.blinds_morning_automation_enabled"
        self.field_morning_weekend_automation_enabled = "input_boolean.blinds_morning_weekend_automation_enabled"
        self.field_winter_mode = "input_boolean.blinds_winter_mode_enabled"
        self.field_living_position = "input_number.blinds_living_position"
        self.field_living_tilt = "input_number.blinds_living_tilt"
        self.field_tilt = "input_number.blinds_tilt"

        # self.field_sunset_offset_time = self.args["sunset_offset_time_input"]
        # self.field_full_open_time = self.args["full_open_time_input"]
        # self.field_full_close_time = self.args["full_close_time_input"]

        # Set initial blind open time
        self.update_weekdays_open_time()
        self.update_weekends_open_time()
        self.update_guest_weekdays_open_time_guest()
        self.update_guest_weekends_open_time_guest()
        self.update_blind_guest_mode()
        self.update_blind_automation_enabled()
        self.update_blind_dusk_automation_enabled()
        self.update_blind_bedroom_automation_enabled()
        self.update_blind_full_open_automation_enabled()
        self.update_blind_night_venting_enabled()
        self.update_blind_close_on_dawn_enabled()
        self.update_blind_dusk_offset()
        self.update_blind_pre_dusk_offset()
        self.update_blinds_morning_automation_enabled()
        self.update_blinds_morning_weekend_automation_enabled()
        self.update_winter_mode()
        self.update_living_position()
        self.update_living_tilt()
        self.update_tilt()
        self.wall_inputs = self.find_wall_inputs()
        try:
            self.restore_manual_moves()
        except Exception as e:  # nice to have, must not stop the app
            self.log(f"Cannot restore manual moves: {e!r}")
        self.update_sun_times()

        # Listen for changes to the input_datetime entity
        self.listen_state(self.update_weekdays_open_time, self.field_weekdays_open_time)
        self.listen_state(self.update_weekends_open_time, self.field_weekends_open_time)
        self.listen_state(self.update_guest_weekdays_open_time_guest, self.field_guest_weekdays_open_time)
        self.listen_state(self.update_guest_weekends_open_time_guest, self.field_guest_weekends_open_time)

        self.listen_state(self.update_blind_guest_mode, self.field_guest_mode)
        self.listen_state(self.update_blind_automation_enabled, self.field_automation_enabled)
        self.listen_state(self.update_blind_dusk_automation_enabled, self.field_dusk_automation_enabled)
        self.listen_state(self.update_blind_bedroom_automation_enabled, self.field_bedroom_automation_enabled)
        self.listen_state(self.update_blind_full_open_automation_enabled, self.field_full_open_automation_enabled)
        self.listen_state(self.update_blind_night_venting_enabled, self.field_night_venting_enabled)
        self.listen_state(self.update_blind_close_on_dawn_enabled, self.field_close_on_dawn_enabled)
        self.listen_state(self.update_blinds_morning_automation_enabled, self.field_morning_automation_enabled)
        self.listen_state(
            self.update_blinds_morning_weekend_automation_enabled, self.field_morning_weekend_automation_enabled
        )
        self.listen_state(self.update_winter_mode, self.field_winter_mode)
        self.listen_state(self.update_living_position, self.field_living_position)
        self.listen_state(self.update_living_tilt, self.field_living_tilt)
        self.listen_state(self.update_tilt, self.field_tilt)
        self.listen_state(self.update_blind_dusk_offset, self.field_dusk_offset)
        self.listen_state(self.update_blind_pre_dusk_offset, self.field_blinds_pre_dusk_offset)

        self.setup_lux_dusk()

        # Listen to scene changes
        self.listen_event(self.scene_activated, "call_service", domain="scene", service="turn_on")

        # Listen to wall switches
        for entity_id in self.wall_inputs:
            self.listen_state(self.on_wall_switch, entity_id)

        # Daily update new dusk time
        self.run_daily(self.update_sun_times, time(hour=1, minute=30))

        # TODO: separate bedroom - add another timer, bedroom mode.
        # TODO: dusk timer, sensor.sun_next_dusk

        # # Schedule for weekdays
        # self.run_daily(self.open_blinds, time(hour=7, minute=30), weekdays="mon,tue,wed,thu,fri")
        #
        # # Schedule for weekends
        # self.run_daily(self.open_blinds_weekends, time(hour=11, minute=0), weekdays="sat,sun")
        #
        # # Schedule to raise blinds at 18:00 every day
        # self.run_daily(self.raise_blinds, time(hour=18, minute=0))
        #
        # # Schedule to lower blinds at 22:00 every day
        # self.run_daily(self.lower_blinds, time(hour=22, minute=0))
        #
        # # Schedule to lower and tilt blinds 1 hour after sunset
        # self.run_at_sunset(self.lower_and_tilt_blinds, offset=3600)  # offset in seconds

        self.log(
            f"initialized, {self.weekdays_open_time=}, {self.guest_mode=}, now: {datetime.datetime.now()}"
            f", {self.full_open_automation_enabled=}, {self.dusk_automation_enabled=}"
            f", {self.bedroom_automation_enabled=}, {self.automation_enabled=}"
            f", {self.dusk_offset=}, {self.pre_dusk_offset=}, {self.winter_mode=}"
        )

    def transition_function(self):
        pass

    def on_change_to_dusk(self):
        pass

    def on_change_to_morning(self):
        pass

    def on_change_to_night(self):
        pass

    def on_change_from_time(self):
        # Determine current state from the current time
        # E.g. if automation was disabled for a while or system is reconfigured
        # Find the next state in the timeline
        pass

    def update_sun_times(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")

        dusk_time_str = self.get_state("sensor.sun_next_dusk")
        if dusk_time_str is None:
            self.log("Failed to retrieve dusk time state.")
            return

        sun_next_noon_str = self.get_state("sensor.sun_next_noon")
        sun_next_midnight_str = self.get_state("sensor.sun_next_midnight")
        sun_next_dawn_str = self.get_state("sensor.sun_next_dawn")
        sun_next_sunrise_str = self.get_state("sensor.sun_next_rising")
        sun_next_sunset_str = self.get_state("sensor.sun_next_setting")
        try:
            self.next_dusk_time = datetime.datetime.fromisoformat(dusk_time_str.replace("Z", "+00:00"))
            self.next_noon_time = (
                datetime.datetime.fromisoformat(sun_next_noon_str.replace("Z", "+00:00"))
                if sun_next_noon_str is not None
                else self.next_noon_time
            )
            self.next_midnight_time = (
                datetime.datetime.fromisoformat(sun_next_midnight_str.replace("Z", "+00:00"))
                if sun_next_midnight_str is not None
                else self.next_midnight_time
            )
            self.next_dawn_time = (
                datetime.datetime.fromisoformat(sun_next_dawn_str.replace("Z", "+00:00"))
                if sun_next_dawn_str is not None
                else self.next_dawn_time
            )
            self.next_sunrise_time = (
                datetime.datetime.fromisoformat(sun_next_sunrise_str.replace("Z", "+00:00"))
                if sun_next_sunrise_str is not None
                else self.next_sunrise_time
            )
            self.next_sunset_time = (
                datetime.datetime.fromisoformat(sun_next_sunset_str.replace("Z", "+00:00"))
                if sun_next_sunset_str is not None
                else self.next_sunset_time
            )

            self.log(f"{self.next_dusk_time=}")
            self.log(f"{self.next_midnight_time=}")
            self.log(f"{self.next_noon_time=}")
            self.log(f"{self.next_dawn_time=}")
            self.log(f"{self.next_sunrise_time=}")
            self.log(f"{self.next_sunset_time=}")
            self.on_sun_recompute()
        except Exception as e:
            self.log(f"Failed to retrieve dusk time state: {e!r}, {dusk_time_str=}")

    def on_sun_recompute(self):
        self.on_morning_recompute()
        self.on_pre_dusk_recompute()
        self.on_dusk_recompute()
        self.on_dawn_recompute()

    def get_time_attribute(self, field: str) -> Optional[datetime.time]:
        try:
            val = self.get_state(field)
            return self.parse_time(val) if val is not None else None
        except Exception as e:
            self.log(f"Error parsing time attribute {field}, e: {e!r}")
        return None

    def update_weekdays_open_time(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_weekdays_open_time: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        parsed_time = self.get_time_attribute(self.field_weekdays_open_time)
        if parsed_time is None:
            self.log("Failed to retrieve weekday_blind_open_time state.")
            return

        self.weekdays_open_time = parsed_time
        self.log(f"{self.weekdays_open_time=}")
        self.on_morning_recompute()

    def update_weekends_open_time(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_weekends_open_time: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        parsed_time = self.get_time_attribute(self.field_weekends_open_time)
        if parsed_time is None:
            self.log("Failed to retrieve weekday_blind_open_time state.")
            return

        self.weekends_open_time = parsed_time
        self.log(f"{self.weekdays_open_time=}")
        self.on_morning_recompute()

    def update_guest_weekdays_open_time_guest(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_guest_weekdays_open_time_guest: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        open_time = self.get_time_attribute(self.field_guest_weekdays_open_time)

        if open_time is None:
            self.log(f"Failed to retrieve {self.field_guest_weekdays_open_time} state.")
            return

        self.guest_weekdays_open_time = open_time
        self.log(f"{self.guest_weekdays_open_time=}")
        self.on_morning_recompute()

    def update_guest_weekends_open_time_guest(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        open_time = self.get_time_attribute(self.field_guest_weekends_open_time)

        if open_time is None:
            self.log(f"Failed to retrieve {self.field_guest_weekends_open_time} state.")
            return

        self.guest_weekends_open_time = open_time
        self.log(f"{self.guest_weekends_open_time=}")
        self.on_morning_recompute()

    def update_blind_guest_mode(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_blind_guest_mode: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        self.guest_mode = self.to_bool(self.get_state(self.field_guest_mode))
        self.log(f"{self.guest_mode=}")

    def update_blind_automation_enabled(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_blind_automation_enabled: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        self.automation_enabled = self.to_bool(self.get_state(self.field_automation_enabled))
        self.log(f"{self.automation_enabled=}")
        self.on_morning_recompute()

    def update_blind_bedroom_automation_enabled(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(
            f"on_update update_blind_bedroom_automation_enabled: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}"
        )
        self.bedroom_automation_enabled = self.to_bool(self.get_state(self.field_bedroom_automation_enabled))
        self.log(f"{self.bedroom_automation_enabled=}")

    def update_blind_night_venting_enabled(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_blind_night_venting_enabled: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        self.night_venting_enabled = self.to_bool(self.get_state(self.field_night_venting_enabled))
        self.log(f"{self.night_venting_enabled=}")

    def update_blind_close_on_dawn_enabled(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_blind_close_on_dawn_enabled: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        self.close_on_dawn_enabled = self.to_bool(self.get_state(self.field_close_on_dawn_enabled))
        self.log(f"{self.close_on_dawn_enabled=}")

    def update_blind_dusk_offset(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_blind_dusk_offset: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        value = self.get_state(self.field_dusk_offset)

        if value is None:
            self.log("Failed to retrieve field_dusk_offset state.")
            return

        self.dusk_offset = self.parse_time(value)
        self.log(f"{self.dusk_offset=}")
        self.on_dusk_recompute()

    def update_blind_dusk_automation_enabled(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update update_blind_dusk_automation_enabled: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        self.dusk_automation_enabled = self.to_bool(self.get_state(self.field_dusk_automation_enabled))
        self.log(f"{self.dusk_automation_enabled=}")

    def update_blind_full_open_automation_enabled(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(
            f"on_update update_blind_full_open_automation_enabled: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}"
        )
        self.full_open_automation_enabled = self.to_bool(self.get_state(self.field_full_open_automation_enabled))
        self.log(f"{self.full_open_automation_enabled=}")

    def update_blinds_morning_automation_enabled(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(
            f"on_update update_blinds_morning_automation_enabled: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}"
        )
        self.morning_automation_enabled = self.to_bool(self.get_state(self.field_morning_automation_enabled))
        self.log(f"{self.morning_automation_enabled=}")
        self.on_morning_recompute()

    def update_blinds_morning_weekend_automation_enabled(
        self, entity=None, attribute=None, old=None, new=None, kwargs=None
    ):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        self.morning_weekend_automation_enabled = self.to_bool(
            self.get_state(self.field_morning_weekend_automation_enabled)
        )
        self.log(f"{self.morning_weekend_automation_enabled=}")
        self.on_morning_recompute()

    def update_blind_pre_dusk_offset(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        value = self.get_state(self.field_blinds_pre_dusk_offset)

        if value is None:
            self.log("Failed to retrieve field_blinds_pre_dusk_offset state.")
            return

        self.pre_dusk_offset = self.parse_time(value)
        self.log(f"{self.pre_dusk_offset=}")
        self.on_pre_dusk_recompute()

    def update_winter_mode(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        self.winter_mode = self.to_bool(self.get_state(self.field_winter_mode))
        self.log(f"{self.winter_mode=}")
        self.on_sun_recompute()

    def update_living_position(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        tmp_pos = try_fnc(lambda: self.get_state(self.field_living_position))
        if tmp_pos is not None:
            self.living_position = tmp_pos
        self.log(f"{self.living_position=}")

    def update_living_tilt(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        tmp_pos = try_fnc(lambda: self.get_state(self.field_living_tilt))
        if tmp_pos is not None:
            self.living_tilt = tmp_pos
        self.log(f"{self.living_tilt=}")

    def update_tilt(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        self.log(f"on_update: {entity=}, {attribute=}, {old=}, {new=}, {kwargs=}")
        tmp = try_fnc(lambda: self.get_state(self.field_tilt))
        if tmp is not None:
            self.tilt = tmp
        self.log(f"{self.tilt=}")

    def on_morning_recompute(self):
        """Automation for mornings"""
        # TODO: implement, weekend mode, guest mode, away mode
        try:
            # Scheduling can happen in any time, it is needed to determine if the scheduling is for today or tomorrow.
            # by the given day it is needed to determine if it is holiday or not and use corresponding open times
            now = datetime.datetime.now()
            tomorrow = datetime.datetime.now() + datetime.timedelta(days=1)
            is_holiday = [  # today, tomorrow
                self.holiday_checker.is_weekend_or_holiday(now),
                self.holiday_checker.is_weekend_or_holiday(tomorrow),
            ]

            open_times_all = [  # today, tomorrow
                self.weekends_open_time if is_holiday[0] else self.weekdays_open_time,
                self.weekends_open_time if is_holiday[1] else self.weekdays_open_time,
            ]

            # open_times_guest = (
            #     [  # today, tomorrow
            #         self.guest_weekends_open_time if is_holiday[0] else self.guest_weekdays_open_time,
            #         self.guest_weekends_open_time if is_holiday[1] else self.guest_weekdays_open_time,
            #     ]
            #     if self.guest_mode
            #     else open_times_all
            # )

            open_datetimes_all = [  # today, tomorrow
                self.get_datetimes(open_times_all[0]),
                self.get_datetimes(open_times_all[1], tomorrow),
            ]

            # open_datetimes_guest = [  # today, tomorrow
            #     self.get_datetimes(open_times_guest[0]),
            #     self.get_datetimes(open_times_guest[1], tomorrow),
            # ]

            plan_all_idx = int(open_datetimes_all[0] < now)
            # plan_guest_idx = int(open_datetimes_all[0] < now)

            adjusted_time = open_datetimes_all[plan_all_idx]
            self.log(
                f"Scheduling event for morning at {plan_all_idx=}, {adjusted_time=}, {self.morning_automation_enabled=},"
                f" {self.automation_enabled=}"
            )

            if self.morning_timer is not None:
                self.try_cancel_timer(self.morning_timer)
                self.log("Previous morning timer canceled.")

            self.morning_adjusted_time = adjusted_time
            self.morning_timer = self.run_at(self.blinds_morning_context_automated, adjusted_time)
            # self.set_state("input_datetime.blinds_morning_final", state=self.fmt_datetime(adjusted_time))
        except Exception as e:
            self.log(f"Error in morning recomputation: {e!r}")

    def compute_evening_mode_dusk_timer(self):
        # TODO: maybe (dusk + (midnight - dusk) / 2) in summer
        target_time = self.next_sunset_time if self.winter_mode else self.next_dusk_time
        total_offset = self.get_timedelta_offset(self.dusk_offset)
        adjusted_dusk_time = target_time + total_offset
        return adjusted_dusk_time, total_offset

    def on_dusk_recompute(self):
        try:
            adjusted_dusk_time, total_offset = self.compute_evening_mode_dusk_timer()
            self.log(
                f"Scheduling event for dusk at {adjusted_dusk_time}, {total_offset=}"
                f", {self.dusk_automation_enabled=}, {self.automation_enabled}"
            )

            if self.dusk_timer is not None:
                self.try_cancel_timer(self.dusk_timer)
                self.log("Previous dusk timer canceled.")

            self.dusk_adjusted_time = adjusted_dusk_time
            self.dusk_timer = self.run_at(self.blinds_on_dusk_event, adjusted_dusk_time)
            self.set_state("input_datetime.blinds_dusk_final", state=self.fmt_datetime(adjusted_dusk_time))
        except Exception as e:
            self.log(f"Error in dusk recomputation: {e!r}")

    def compute_noon_full_open_theme_pre_dusk_timer(self):
        target_time = self.next_sunset_time if self.winter_mode else self.next_dusk_time
        total_offset = self.get_timedelta_offset(self.pre_dusk_offset)
        time_diff = (
            datetime.datetime(year=2000, day=1, month=1, hour=target_time.hour, minute=target_time.minute)
            - datetime.datetime(
                year=2000, day=1, month=1, hour=self.next_noon_time.hour, minute=self.next_noon_time.minute
            )
        ) / 2

        adjusted_pre_dusk_time = target_time - time_diff + total_offset
        return adjusted_pre_dusk_time, time_diff, total_offset

    def on_pre_dusk_recompute(self):
        """Pre-dusk theme to full open blinds to maximize natural light"""
        try:
            adjusted_pre_dusk_time, time_diff, total_offset = self.compute_noon_full_open_theme_pre_dusk_timer()
            self.log(
                f"Scheduling event for pre-dusk at {adjusted_pre_dusk_time}, {total_offset=}, {time_diff=}"
                f", {self.full_open_automation_enabled=}, {self.automation_enabled=}"
            )

            if self.pre_dusk_timer is not None:
                self.try_cancel_timer(self.pre_dusk_timer)
                self.log("Previous pre-dusk timer canceled.")

            self.pre_dusk_adjusted_time = adjusted_pre_dusk_time
            self.pre_dusk_timer = self.run_at(self.blinds_on_pre_dusk_event, adjusted_pre_dusk_time)
            self.set_state("input_datetime.blinds_pre_dusk_final", state=self.fmt_datetime(adjusted_pre_dusk_time))
        except Exception as e:
            self.log(f"Error in pre-dusk recomputation: {e!r}")

    def compute_adjusted_pre_dawn_time(self):
        total_offset = self.get_timedelta_offset(self.pre_dawn_offset)
        adjusted_pre_dawn_time = self.next_dawn_time + total_offset
        return adjusted_pre_dawn_time, total_offset

    def on_dawn_recompute(self):
        """Full close to prevent morning light from waking people up"""
        try:
            adjusted_pre_dawn_time, total_offset = self.compute_adjusted_pre_dawn_time()
            self.log(
                f"Scheduling event for pre-dawn at {adjusted_pre_dawn_time},"
                f", {self.full_open_automation_enabled=}, {self.automation_enabled=}"
            )

            if self.dawn_timer is not None:
                self.try_cancel_timer(self.dawn_timer)
                self.log("Previous dawn_timer timer canceled.")

            self.dawn_adjusted_time = adjusted_pre_dawn_time
            self.dawn_timer = self.run_at(self.blinds_on_pre_dawn_event, adjusted_pre_dawn_time)
        except Exception as e:
            self.log(f"Error in pre-dawn recomputation: {e!r}")

    # ------------------------------------------------------------------
    # Scene dispatch: declarative policy first, template fallback after
    # ------------------------------------------------------------------

    def scene_activated(self, event_name, data, kwargs):
        scene_id = data.get("service_data", {}).get("entity_id")
        self.log(f"scene_activated: {scene_id}")
        scenes = scene_id if isinstance(scene_id, list) else [scene_id]
        for scene in scenes:
            self.handle_scene(scene)
            self.note_manual_scene(scene, datetime.datetime.now())

    def handle_scene(self, scene_id):
        """Resolve a scene.* entity ID into actions, via policy then templates."""
        if scene_id is None:
            return
        name = scene_id[len("scene.") :] if scene_id.startswith("scene.") else scene_id

        # 1. Policy-defined scene wins.
        if self.policy is not None and self.policy.has_scene(name):
            return self.apply_scene(name)

        # 2. Per-blind template fallback (open_<bld>, close_<bld>, vent_<bld>,
        #    tilt_open_<bld>, tilt_close_<bld>). Kept in code because expanding
        #    these into 25+ YAML entries adds verbosity for no real benefit.
        moves = self.template_moves(scene_id)
        if moves is None:
            self.log(f"Scene {scene_id} not found")
            return
        for bld, pos, tilt in moves:
            self.blind_move(bld, pos, tilt)

    def template_moves(self, scene_id: str) -> Optional[List[Tuple[str, Optional[float], float]]]:
        """(blind, pos, tilt) for a per-blind template scene, None if the scene is not one."""
        templates = {
            "scene.blinds_vent_": (0, self.OPEN_HALF),
            "scene.blinds_close_": (0, 0),
            "scene.blinds_open_": (100, 0),
            "scene.blinds_tilt_open_": (None, self.OPEN_HALF),
            "scene.blinds_tilt_close_": (None, 0),
        }
        has_window = "_window" in scene_id
        blind_set = self.ALL_WINDOW_BLINDS if has_window else self.ALL_BLINDS
        for prefix, (pos, tilt) in templates.items():
            if scene_id.startswith(prefix):
                return [(b, pos, tilt) for b in blind_set if has_window or scene_id.endswith(f"_{b.lower()}")]
        return None

    # ------------------------------------------------------------------
    # Manual override of the evening timers
    # ------------------------------------------------------------------

    def note_manual_scene(self, scene_id: Optional[str], when: datetime.datetime) -> None:
        """Remember which blinds a scene requested through HA has moved."""
        if scene_id is None:
            return
        name = scene_id[len("scene.") :] if scene_id.startswith("scene.") else scene_id
        if self.policy is not None and self.policy.has_scene(name):
            hooks = self.policy.hooks(name)
            if "mark_morning" in hooks or "mark_morning_context" in hooks:
                self.manual_moves.clear()  # a new day starts, the evening timers run as usual
                return
            try:
                actions = self.policy.evaluate(name, self._build_context())
            except PolicyError:
                return  # already logged by apply_scene
            moves = [(b, a.pos) for b, a in actions.items() if not a.skip and not a.is_noop()]
        else:
            moves = [(b, pos) for b, pos, _ in self.template_moves(scene_id) or []]
        for blind, pos in moves:
            self.manual_moves[blind] = (when, pos is not None and float(pos) == 0)

    def find_wall_inputs(self) -> Dict[str, Tuple[str, bool]]:
        res = {}
        for blind, conf in self.blinds.items():
            prefix = self.INPUT_PREFIX.get(blind) or conf["ha_name"].replace("-", "_")
            res[f"event.{prefix}_input_0"] = (blind, False)
            res[f"event.{prefix}_input_1"] = (blind, True)
        return res

    def on_wall_switch(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        if old in (None, "unknown", "unavailable"):
            return  # HA or the Shelly came back, this is an old press
        when = self.parse_activation(new)
        if when is not None:
            blind, closing = self.wall_inputs[entity]
            self.log(f"Wall switch: {blind}, {closing=}")
            self.manual_moves[blind] = (when, closing)

    @staticmethod
    def parse_activation(state: Optional[str]) -> Optional[datetime.datetime]:
        """Time from the state of a scene or event entity (last activation) as local time, None if there is none."""
        try:
            when = datetime.datetime.fromisoformat(state.replace("Z", "+00:00"))
        except (TypeError, ValueError, AttributeError):
            return None
        return when.astimezone().replace(tzinfo=None)

    def restore_manual_moves(self) -> None:
        """After a restart, replay the recent scenes and wall switch presses from the entity states in HA."""
        entities = {**(self.get_state("scene") or {}), **(self.get_state("event") or {})}
        recent = []
        for entity_id, state in entities.items():
            if entity_id.startswith("scene.blinds_") or entity_id in self.wall_inputs:
                when = self.parse_activation((state or {}).get("state"))
                if self.happened_recently(when):
                    recent.append((when, entity_id))
        for when, entity_id in sorted(recent):
            if entity_id in self.wall_inputs:
                blind, closing = self.wall_inputs[entity_id]
                self.manual_moves[blind] = (when, closing)
                continue
            self.note_manual_scene(entity_id, when)
            self._run_hooks(entity_id[len("scene.") :], when)
        self.log(f"Restored: {self.manual_moves=}, {self.last_morning_event=}")

    def manually_opened(self, blind: str) -> bool:
        """Opened a short time ago. Vented blinds (down, slats open) do not count."""
        return self.manually_moved(blind) and not self.manual_moves[blind][1]

    def manually_moved(self, blind: str) -> bool:
        if blind not in self.manual_moves:
            return False
        when, closed = self.manual_moves[blind]
        return self.happened_recently(when, self.MANUAL_CLOSED_WINDOW if closed else self.MANUAL_OTHER_WINDOW)

    # ------------------------------------------------------------------
    # Policy-driven scene application
    # ------------------------------------------------------------------

    def apply_scene(
        self, name: str, extra_context: Optional[Mapping[str, Any]] = None, keep: Optional[Callable[[str], bool]] = None
    ) -> Dict[str, Action]:
        """Evaluate a policy-defined scene and apply each per-blind action.

        Blinds for which keep(blind) is true are left alone.

        Returns the resolved {blind: Action} mapping (useful for tests/inspection).
        """
        if self.policy is None:
            self.log(f"apply_scene({name!r}): no policy loaded; ignoring")
            return {}
        try:
            ctx = self._build_context(extra_context)
            actions = self.policy.evaluate(name, ctx)
        except PolicyError as e:
            self.log(f"apply_scene({name!r}) failed: {e!r}")
            return {}

        if keep is not None:
            kept = [blind for blind in actions if keep(blind)]
            if kept:
                self.log(f"apply_scene({name!r}): moved manually, leaving alone: {kept}")
            actions = {blind: action for blind, action in actions.items() if blind not in kept}

        if not actions:
            self.log(f"apply_scene({name!r}): no-op (gated by 'requires:' or all blinds skipped)")
            return actions

        for blind, action in actions.items():
            self._apply_action(blind, action)
        self._run_hooks(name)
        self.log(f"apply_scene({name!r}) applied {len(actions)} action(s)")
        return actions

    def _build_context(self, extra: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """Snapshot of runtime flags + bound $inputs for policy evaluation."""
        ctx: Dict[str, Any] = {
            # mode flags
            "guest_mode": bool(self.guest_mode),
            "automation_enabled": bool(self.automation_enabled),
            "bedroom_automation_enabled": bool(self.bedroom_automation_enabled),
            "night_venting_enabled": bool(self.night_venting_enabled),
            "close_on_dawn_enabled": bool(self.close_on_dawn_enabled),
            "dusk_automation_enabled": bool(self.dusk_automation_enabled),
            "full_open_automation_enabled": bool(self.full_open_automation_enabled),
            "morning_automation_enabled": bool(self.morning_automation_enabled),
            "morning_weekend_automation_enabled": bool(self.morning_weekend_automation_enabled),
            "winter_mode": bool(self.winter_mode),
            # event-local
            "early": False,
            # $-bindings (as named in the policy YAML 'inputs:' section)
            "living_position": self.living_position,
            "living_tilt": self.living_tilt,
            "tilt_default": self.tilt,
        }
        if extra:
            ctx.update(extra)
        return ctx

    def _apply_action(self, blind: str, action: Action) -> None:
        if action.skip or action.is_noop():
            return
        if action.pos is None and action.tilt is not None:
            self.blinds_tilt(blind, action.tilt)
        elif action.pos is not None and action.tilt is not None:
            self.blinds_pos_tilt(blind, action.pos, action.tilt)
        elif action.pos is not None and action.tilt is None:
            # Position-only (no tilt change). Only v2 blinds support this cleanly;
            # for v1 send pos with current tilt fallback.
            if self.is_blind_v2(blind):
                self.blinds_pos_tilt_v2(blind, pos=action.pos)
            else:
                self.blinds_pos_tilt_v1(blind, pos=action.pos, tilt=self.OPEN_HALF)

    def _run_hooks(self, scene_name: str, when: Optional[datetime.datetime] = None) -> None:
        if self.policy is None or not self.policy.has_scene(scene_name):
            return
        for hook in self.policy.hooks(scene_name):
            now = when or datetime.datetime.now()
            if hook == "mark_morning":
                self.last_morning_event = now
            elif hook == "mark_morning_context":
                self.last_morning_context_event = now
            else:
                self.log(f"Unknown on_apply hook in scene {scene_name!r}: {hook!r}")

    def _load_policy(self) -> None:
        """Load the declarative policy file referenced from apps.yaml."""
        policy_file = self.args.get("policy_file")
        if not policy_file:
            self.log("No policy_file configured; running without declarative scenes")
            self.policy = None
            return
        if not os.path.isabs(policy_file):
            # Resolve relative paths against the AppDaemon config dir if available.
            base = self.config_dir if hasattr(self, "config_dir") else os.getcwd()
            policy_file = os.path.normpath(os.path.join(base, policy_file))
        try:
            self.policy = BlindsPolicy.from_yaml_file(policy_file, list(self.blinds.keys()))
            self.log(f"Loaded blinds policy from {policy_file}: " f"{len(self.policy.scene_names)} scene(s)")
        except PolicyError as e:
            self.log(f"Failed to load policy file {policy_file}: {e!r}")
            self.policy = None

    # ------------------------------------------------------------------
    # Timer entry points (preserve dedup + logging guards)
    # ------------------------------------------------------------------

    def blinds_morning_context_automated(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        if not self.morning_automation_enabled:
            self.log("Morning automation disabled")
            return
        if self.happened_recently(self.last_morning_context_event):
            self.log("Morning context already happened")
            return
        if self.happened_recently(self.last_morning_event):
            self.log("Morning already happened")
            return
        return self.apply_scene("blinds_morning_context")

    def blinds_on_dusk_event(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        today = self.local_now().date()
        if self.dusk_done_on == today:
            self.log("Dusk timer: dusk already handled today (light sensor), skipping")
            return
        return self.run_dusk("timer")

    def run_dusk(self, source: str):
        # `requires:` in the policy YAML enforces the same gates; this log line
        # keeps parity with the previous behavior.
        if not self.dusk_automation_enabled or not self.automation_enabled:
            self.log(f"Dusk automation disabled, {self.dusk_automation_enabled=}, {self.automation_enabled=}")
            return
        today = self.local_now().date()
        self.dusk_done_on = today
        if self.lux_dusk is not None:
            self.lux_dusk.mark_done(today)
        self.log(f"Dusk from {source}")
        return self.apply_scene("blinds_dusk", keep=self.manually_moved)

    # ------------------------------------------------------------------
    # Dusk from a light sensor
    # ------------------------------------------------------------------
    @staticmethod
    def local_now() -> datetime.datetime:
        return datetime.datetime.now(datetime.timezone.utc).astimezone()

    def setup_lux_dusk(self):
        """apps.yaml lux_dusk: {sensor, blind, min_position, threshold, hold_min, earliest}. Absent = off."""
        cfg = self.args.get("lux_dusk") if isinstance(self.args, dict) else None
        if not cfg or not cfg.get("sensor"):
            return
        self.lux_dusk_sensor = cfg["sensor"]
        self.lux_dusk = LuxDuskDetector(
            threshold=float(cfg.get("threshold", 2.0)),
            hold=datetime.timedelta(minutes=float(cfg.get("hold_min", 5))),
        )
        if cfg.get("earliest"):
            self.lux_dusk_earliest = datetime.time.fromisoformat(str(cfg["earliest"]))
        self.lux_dusk_blind = cfg.get("blind")
        self.lux_dusk_min_position = int(cfg.get("min_position", self.lux_dusk_min_position))
        if cfg.get("flat_tilt"):
            lo, hi = cfg["flat_tilt"]
            self.lux_dusk_flat_tilt = (float(lo), float(hi))
        if self.lux_dusk_blind and self.lux_dusk_blind not in (self.blinds or {}):
            self.log(f"Lux dusk: unknown blind {self.lux_dusk_blind!r}, not checking its position")
            self.lux_dusk_blind = None
        self.listen_state(self.on_lux, self.lux_dusk_sensor)
        self.log(
            f"Lux dusk on {self.lux_dusk_sensor}: below {self.lux_dusk.threshold} lx for {self.lux_dusk.hold}"
            f", not before {self.lux_dusk_earliest} and pre-dusk + {self.lux_dusk_after_pre_dusk}"
            f", only while {self.lux_dusk_blind} is at least {self.lux_dusk_min_position}% up"
            f" or its tilt is {self.lux_dusk_flat_tilt[0]:g}-{self.lux_dusk_flat_tilt[1]:g}%"
        )

    def lux_blind_up(self) -> bool:
        """True when the sensor sees daylight through the blind in front of it: the blind is up, or down with
        about flat slats (vented, the most light a lowered blind lets in). Closed slats or unknown: False."""
        if not self.lux_dusk_blind:
            return True
        ha_name = self.blinds[self.lux_dusk_blind].get("ha_name", "")
        entity = "cover." + ha_name.replace("-", "_")

        def num(attr):
            try:
                return float(self.get_state(entity, attribute=attr))
            except (TypeError, ValueError):
                return None

        pos, tilt = num("current_position"), num("current_tilt_position")
        if pos is not None and pos >= self.lux_dusk_min_position:
            return True
        lo, hi = self.lux_dusk_flat_tilt
        return pos is not None and tilt is not None and lo <= tilt <= hi

    def lux_dusk_window(self, now: datetime.datetime) -> Tuple[datetime.datetime, datetime.datetime]:
        """From the earliest time (and after the pre-dusk full open, so the blinds are up) to midnight."""
        start = now.replace(
            hour=self.lux_dusk_earliest.hour, minute=self.lux_dusk_earliest.minute, second=0, microsecond=0
        )
        pre = self.pre_dusk_adjusted_time
        if self.full_open_automation_enabled and pre is not None:
            pre = pre.astimezone(now.tzinfo) if pre.tzinfo else pre.replace(tzinfo=now.tzinfo)
            if pre.date() == now.date():
                start = max(start, pre + self.lux_dusk_after_pre_dusk)
        end = now.replace(hour=0, minute=0, second=0, microsecond=0) + datetime.timedelta(days=1)
        return start, end

    def on_lux(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        if self.lux_dusk is None:
            return
        try:
            now = self.local_now()
            if self.dusk_done_on == now.date():
                return
            up = self.lux_blind_up()
            if up != self.lux_dusk_blind_up:
                self.log(
                    f"Lux dusk: {self.lux_dusk_blind} {'open, using' if up else 'closed, ignoring'} the light sensor"
                )
                self.lux_dusk_blind_up = up
            if not up:
                self.lux_dusk.below_since = None  # dark because of the blind, not dusk
                return
            start, end = self.lux_dusk_window(now)
            if self.lux_dusk.update(LuxDuskDetector.parse(new), now, start, end):
                self.log(f"Lux dusk: {new} lx on {entity}, below {self.lux_dusk.threshold} for {self.lux_dusk.hold}")
                self.run_dusk("light sensor")
        except Exception as e:  # must not break the timers
            self.log(f"Lux dusk error: {e!r}")

    def blinds_on_pre_dusk_event(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        if not self.full_open_automation_enabled or not self.automation_enabled:
            self.log(f"Pre Dusk automation disabled, {self.full_open_automation_enabled=}, {self.automation_enabled=}")
            return
        return self.apply_scene("blinds_pre_dusk", keep=self.manually_moved)

    def blinds_on_pre_dawn_event(self, entity=None, attribute=None, old=None, new=None, kwargs=None):
        if not self.close_on_dawn_enabled or not self.automation_enabled:
            self.log(f"Pre Dawn automation disabled, {self.close_on_dawn_enabled=}, {self.automation_enabled=}")
            return
        # Somebody is already up, do not undo the manual opening.
        if self.happened_recently(self.last_morning_event) or self.happened_recently(self.last_morning_context_event):
            self.log("Morning already happened, skipping pre-dawn close")
            return
        return self.apply_scene("blinds_pre_dawn", keep=self.manually_opened)

    def blind_move(self, blind, pos: Optional[float], tilt: float):
        if pos is None:
            self.blinds_tilt(blind, tilt)
        else:
            self.blinds_pos_tilt(blind, pos, tilt)

    def blinds_tilt(self, blind, tilt):
        if self.is_blind_v2(blind):
            return self.blinds_pos_tilt_v2(blind, tilt=self.tilt2slat(tilt))
        else:
            return self.blinds_tilt_v1(blind, tilt=tilt)

    def blinds_pos_tilt(self, blind, pos, tilt):
        if self.is_blind_v2(blind):
            return self.blinds_pos_tilt_v2(blind, pos=pos, tilt=self.tilt2slat(tilt))
        else:
            return self.blinds_pos_tilt_v1(blind, pos=pos, tilt=tilt)

    def is_blind_v2(self, blind):
        blind_rec = self.blinds[blind]
        return bool(blind_rec.get("tilt", 0))

    def blinds_pos_tilt_v1(self, blind, pos, tilt):
        data = {"id": 1, "method": "Script.Eval", "params": {"id": 1, "code": f"posAndTilt({pos}, {tilt})"}}
        return self.blinds_req(blind, data)

    def blinds_tilt_v1(self, blind, tilt):
        data = {"id": 1, "method": "Script.Eval", "params": {"id": 1, "code": f"tilt({tilt})"}}
        return self.blinds_req(blind, data)

    @classmethod
    def tilt2slat(cls, tilt: Optional[float]) -> Optional[float]:
        if tilt is None:
            return None
        middle = 60.0
        res = middle + ((tilt - cls.OPEN_HALF) / cls.OPEN_HALF) * middle
        return int(max(0.0, min(100.0, res)))

    def blinds_pos_tilt_v2(self, blind, pos: Optional[float] = None, tilt: Optional[float] = None):
        payload: Dict[str, Any] = {"id": 0}
        if pos is not None:
            payload["pos"] = int(float(pos))
        if tilt is not None:
            payload["slat_pos"] = int(float(tilt))
        data = {"id": 1, "method": "Cover.GoToPosition", "params": payload}
        return self.blinds_req(blind, data)

    def blinds_req(self, blind, data):
        """Send a command to a blind. Failed attempts are retried in the background, see _send_command."""
        self.command_seq += 1
        command = {"seq": self.command_seq, "data": data, "attempt": 0}
        self.commands[blind] = command
        return self._send_command(blind, command)

    def _send_command(self, blind, command):
        try:
            result = self._rpc(blind, command["data"])
        except Exception as e:
            self.log(f"Exception in setting blind: {blind}, data: {command['data']}, exc: {e!r}")
            self._schedule_retry(blind, command)
            return None

        self.log(f"Req: {blind}, data: {json.dumps(command['data'])}, attempt: {command['attempt'] + 1}, ok")
        if command["data"].get("params", {}).get("pos") is not None:
            self.run_in(self._verify_command, self.VERIFY_DELAY, blind=blind, seq=command["seq"])
        return result

    def _rpc(self, blind, data):
        """Shelly RPC call. Raises on a network error, on an HTTP error and on an RPC error (sent with HTTP 200)."""
        blind_host = self.blinds[blind]["ip_address"]
        response = requests.post(f"http://{blind_host}/rpc", json=data, timeout=self.REQ_TIMEOUT)
        response.raise_for_status()
        body = response.json()
        if body.get("error"):
            raise RuntimeError(f"RPC error from {blind_host}: {body['error']}")
        return body.get("result")

    def _schedule_retry(self, blind, command):
        if command["attempt"] >= len(self.RETRY_DELAYS):
            self.log(f"Giving up on blind {blind} after {command['attempt'] + 1} attempts", level="ERROR")
            return
        delay = self.RETRY_DELAYS[command["attempt"]]
        command["attempt"] += 1
        self.run_in(self._retry_command, delay, blind=blind, seq=command["seq"])

    def _retry_command(self, **kwargs):
        command = self._current_command(**kwargs)
        if command is not None:
            self._send_command(kwargs["blind"], command)

    def _current_command(self, blind, seq, **kwargs):
        """The command with this number, None if a newer one replaced it."""
        command = self.commands.get(blind)
        return command if command is not None and command["seq"] == seq else None

    def _verify_command(self, **kwargs):
        """Resend a move that the blind dropped, which happens when it was still moving because of another command.

        Runs once, shortly after sending. A blind that is moving is fine and is not checked again, so stopping it
        by the wall switch later is respected.
        """
        blind, command = kwargs["blind"], self._current_command(**kwargs)
        if command is None:
            return
        try:
            status = self._rpc(blind, {"id": 1, "method": "Cover.GetStatus", "params": {"id": 0}})
            pos = status.get("current_pos")
            moving = status.get("state") in ("opening", "closing")
        except Exception as e:
            self.log(f"Cannot verify blind {blind}: {e!r}")
            return
        target = command["data"]["params"]["pos"]
        if moving or pos is None or abs(pos - target) <= self.POS_TOLERANCE:
            return
        self.log(f"Blind {blind} stopped at {pos}, target {target}, sending again")
        self._schedule_retry(blind, command)

    def to_bool(self, inp):
        return inp == "on"

    def fmt_datetime(self, dtime):
        return dtime.strftime("%Y-%m-%d %H:%M:%S")

    def get_timedelta_offset(self, offset: datetime.time) -> datetime.timedelta:
        """Computes timedelta from a datetime.time, centered around 12:00, i.e., 13:00 -> +1h, 11:00 -> -1h"""
        return datetime.timedelta(minutes=60 * offset.hour + offset.minute - 12 * 60)

    def get_datetimes(self, inp: datetime.time, now: Optional[datetime.datetime] = None) -> datetime.datetime:
        now = now or datetime.datetime.now()
        return datetime.datetime(year=now.year, month=now.month, day=now.day, hour=inp.hour, minute=inp.minute)

    def try_cancel_timer(self, timer):
        try:
            self.cancel_timer(timer)
        except Exception as e:
            self.log(f"Try cancel timer failed: {timer=}, {e=}")

    def happened_recently(
        self, event_time: Optional[datetime.datetime], recent_offset: datetime.timedelta = DEFAULT_RECENT_WINDOW
    ) -> bool:
        if event_time is None:
            return False
        diff = datetime.datetime.now() - event_time
        return datetime.timedelta(seconds=0) < diff < recent_offset


def try_fnc(x, msg=None):
    try:
        return x()
    except Exception as e:
        print(f'Err {msg or ""}: {e}')


class CzechHolidayChecker:
    def __init__(self):
        # Define fixed-date public holidays in the Czech Republic
        self.fixed_holidays = {
            (1, 1),  # New Year's Day / Restoration Day of the Independent Czech State
            (5, 1),  # Labour Day
            (5, 8),  # Liberation Day
            (7, 5),  # Saints Cyril and Methodius Day
            (7, 6),  # Jan Hus Day
            (9, 28),  # Czech Statehood Day
            (10, 28),  # Independent Czechoslovak State Day
            (11, 17),  # Struggle for Freedom and Democracy Day
            (12, 24),  # Christmas Eve
            (12, 25),  # Christmas Day
            (12, 26),  # St. Stephen's Day
        }

    def is_weekend(self, date: datetime.date) -> bool:
        """Check if the date is a Saturday (5) or Sunday (6)."""
        return date.weekday() >= 5

    def is_fixed_holiday(self, date: datetime.date) -> bool:
        """Check if the date is a fixed-date public holiday."""
        return (date.month, date.day) in self.fixed_holidays

    def calculate_easter(self, year: int) -> datetime.date:
        """
        Calculate the date of Easter Sunday for a given year using the Anonymous Gregorian algorithm.
        """
        a = year % 19
        b = year // 100
        c = year % 100
        d = b // 4
        e = b % 4
        f = (b + 8) // 25
        g = (b - f + 1) // 3
        h = (19 * a + b - d - g + 15) % 30
        i = c // 4
        k = c % 4
        holl = (32 + 2 * e + 2 * i - h - k) % 7
        m = (a + 11 * h + 22 * holl) // 451
        month = (h + holl - 7 * m + 114) // 31
        day = ((h + holl - 7 * m + 114) % 31) + 1
        return datetime.date(year, month, day)

    def is_easter_related_holiday(self, date: datetime.date) -> bool:
        """Check if the date is Good Friday or Easter Monday."""
        easter_sunday = self.calculate_easter(date.year)
        good_friday = easter_sunday - datetime.timedelta(days=2)
        easter_monday = easter_sunday + datetime.timedelta(days=1)
        return date in {good_friday, easter_monday}

    def is_weekend_or_holiday(self, date: datetime.date) -> bool:
        """
        Check if a given date is a weekend or a public holiday in the Czech Republic.
        """
        return self.is_weekend(date) or self.is_fixed_holiday(date) or self.is_easter_related_holiday(date)
