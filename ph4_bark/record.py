#!/usr/bin/env python3
"""Records the microphone of ph4bark to a WAV file, to calibrate the bark detection. See README, Calibration.

Usage: record.py [output directory], default /tmp. Ctrl+C ends it, everything recorded until then is saved.
"""
import sys
import time
import wave

import sounddevice as sd

SAMPLING_RATE = 44100  # the same as in bark.py
MAX_SECONDS = 900


def main():
    directory = sys.argv[1] if len(sys.argv) > 1 else "/tmp"
    path = time.strftime(f"{directory}/barktest-%Y%m%d-%H%M%S.wav")
    peak = 0
    with wave.open(path, "wb") as out, sd.InputStream(samplerate=SAMPLING_RATE, channels=1, dtype="int16") as stream:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLING_RATE)
        print("RECORDING, press Ctrl+C when finished", flush=True)
        try:
            for sec in range(1, MAX_SECONDS + 1):
                audio, _ = stream.read(SAMPLING_RATE)
                out.writeframes(audio.tobytes())  # each second, so an early end loses nothing
                level = int(abs(audio.astype("int32")).max())
                peak = max(peak, level)
                print(f"\r{sec // 60}:{sec % 60:02d}  level {level:5d}  max {peak:5d} of 32767 ", end="", flush=True)
        except KeyboardInterrupt:
            pass
    print("\nSAVED", path)


if __name__ == "__main__":
    main()
