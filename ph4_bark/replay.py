#!/usr/bin/env python3
"""Runs the bark detector on recordings from record.py and compares limits. See README, Calibration.

Usage: replay.py recording.wav [--barks 0:43-1:07] [--min-db -50 -30 -10] [--share 0.75] [--max-duration 0.5]
--barks: when the dog really barked, detections elsewhere are counted as false.
"""
import argparse
import os
import sys
import wave

import numpy as np
from scipy.signal import stft

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "ph4_bark"))
from bark import BarkAlert, BarkDetector  # noqa: E402

CHUNK = 5  # s, the same as in bark.py
STRIP = 0.05


def seconds(text):
    minutes, _, secs = text.rpartition(":")
    return int(minutes or 0) * 60 + float(secs)


def replay(audio, rate, offset, **limits):
    """offset: where the 5 s chunks start, a bark on the edge of a chunk can be missed or counted twice"""
    detector, alert = BarkDetector(**limits), BarkAlert()
    events, messages = [], []
    for start in range(int(offset * rate), len(audio) - CHUNK * rate + 1, CHUNK * rate):
        chunk = audio[start + int(STRIP * rate) : start + CHUNK * rate]
        frequencies, times, spectrum = stft(chunk, fs=rate, nperseg=1024)
        found = detector.process(frequencies, np.abs(spectrum) ** 2, float(times[1] - times[0]), start / rate)
        events += found
        messages += alert.update(found, start / rate + CHUNK)
    return events, sum(m.log.startswith("Dog is barking") for m in messages)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("recording")
    parser.add_argument("--barks", help="from-to, e.g. 0:43-1:07")
    defaults = BarkDetector()
    parser.add_argument("--min-db", type=float, nargs="+", default=[defaults.min_level])
    parser.add_argument("--share", type=float, default=defaults.share)
    parser.add_argument("--max-duration", type=float, default=defaults.max_duration)
    args = parser.parse_args()

    with wave.open(args.recording) as src:
        rate = src.getframerate()
        audio = np.frombuffer(src.readframes(src.getnframes()), "int16") / 32768
    first, last = (seconds(x) for x in args.barks.split("-")) if args.barks else (0, float("inf"))

    print("min dB | chunk offset | in barking | elsewhere | alerts")
    for level in args.min_db:
        for offset in (0, 1.3, 2.5, 3.7):
            limits = {"min_level": level, "share": args.share, "max_duration": args.max_duration}
            events, alerts = replay(audio, rate, offset, **limits)
            inside = sum(first <= e.time <= last for e in events)
            print(f"{level:6g} | {offset:12g} | {inside:10d} | {len(events) - inside:9d} | {alerts:6d}")


if __name__ == "__main__":
    main()
