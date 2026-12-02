#!/usr/bin/env python3
"""Control a Hollyland Lark A1 USB-C receiver over HID.

The receiver speaks Hollyland's "V2" protocol over HID feature report 5:
  request:  05 03 AA DD <cmd> <len:2 BE> <payload> EF   (zero-padded to 64 bytes)
  response: 05 03 BB DD <cmd> <len:2 BE> <payload> <trailer>

The trailer byte depends only on the command and the length, not the payload, and matches no common
XOR or sum. The official app never validates it, so neither do we.

Command meanings and values come from the official Android app (HollyAudio 3.1.0), where this receiver
is product 1031 / "6108". Verified on hardware (firmware 1.0.3.5):
  noise, light, mute (both TXs), identify  device lights showed the change
  mode                                     listened: stereo puts each TX on its own channel
  eq                                       receiver acknowledged and read back the change only

Not verified on hardware:
  voice, reverb  audible only; nobody has listened for them yet
  shutdown       confirming it means waiting 15 minutes for the transmitters to power off
  signal         a radio setting with no visible or audible effect; only a range or dropout test would show it

Deliberately not implemented:
  12        reboot
  60, 61    refresh receiver and pairing, used by the app's re-pairing and 4-mic flows
  26-30, 44, 45, 62
            firmware updates, including the "4 Mic & 1 RX" switch, which flashes different firmware
  37        Phone Speaker; the app hides this control for the A1
  69        the app silently sets this from a per-country Hollyland server setting ("EnhancedModeSwitch")
            and never shows it to the user. Its effect is undocumented, so we don't touch it.
"""

import argparse
import sys
import time

import hid

VID, PID = 0x3547, 0x0407
REPORT_ID = 0x05
REPORT_SIZE = 64

CMD_SET_VOICE_MODE = 1
CMD_SET_VOICE_LEVEL = 3
CMD_SET_REVERB = 5
CMD_SET_EQ = 7
CMD_GET_VERSION = 13
CMD_GET_SN = 18
CMD_SET_NOISE = 19
CMD_SET_TX_MUTE = 22
CMD_GET_HEART_INFO = 31
CMD_SET_LIGHT = 33
CMD_SET_TX_IDENTIFY = 35
CMD_SET_SHUTDOWN_TIME = 39
CMD_GET_MAC_RX = 48
CMD_GET_MAC_TX = 49
CMD_SET_SIGNAL_MODE = 63

DEVICE_RX, DEVICE_TX1, DEVICE_TX2 = 0, 1, 2

NOISE_LEVELS = {"low": 0, "medium": 1, "high": 2}
VOICE_MODES = {"mono": 0, "stereo": 1}
SHUTDOWN_TIMES = {"15m": 0, "never": 1}
REVERB_LEVELS = {"small": 0, "medium": 1, "large": 2}
# The app labels 1 "Performance mode". It hides the whole setting when Hollyland's server says
# so ("ModeSwitch"), keyed by a country looked up from the phone's public IP via ip-api.com.
# The receiver has no idea of country, so the gating is app-side only.
SIGNAL_MODES = {"normal": 0, "performance": 1}
# The app shows 3 as "Equalization"; "balance" is its internal name.
EQ_PRESETS = {"balance": 3, "low": 1, "bright": 2}
VOICE_LEVEL_MAX = 5


class LarkError(Exception):
    pass


class Lark:
    def __init__(self):
        self.dev = hid.device()
        try:
            self.dev.open(VID, PID)
        except OSError as e:
            raise LarkError(f"receiver not found (VID {VID:04x}, PID {PID:04x}): {e}") from e

    def close(self):
        self.dev.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def transact(self, cmd: int, payload: bytes = b"") -> bytes:
        pkt = bytearray(REPORT_SIZE)
        pkt[0:5] = bytes([REPORT_ID, 0x03, 0xAA, 0xDD, cmd])
        if payload:
            pkt[5:7] = len(payload).to_bytes(2, "big")
            pkt[7 : 7 + len(payload)] = payload
        pkt[7 + len(payload)] = 0xEF
        self.dev.send_feature_report(bytes(pkt))
        time.sleep(0.05)
        resp = bytes(self.dev.get_feature_report(REPORT_ID, REPORT_SIZE))
        if resp[1:4] != b"\x03\xbb\xdd" or resp[4] != cmd:
            raise LarkError(f"unexpected response to cmd {cmd}: {resp[:16].hex(' ')}")
        length = int.from_bytes(resp[5:7], "big")
        return resp[7 : 7 + length]

    def set(self, cmd: int, payload: bytes):
        ack = self.transact(cmd, payload)
        if not ack or ack[0] != 0:
            raise LarkError(f"receiver rejected cmd {cmd} payload {payload.hex(' ')}: {ack.hex(' ')}")

    def version(self, device: int) -> str | None:
        data = self.transact(CMD_GET_VERSION, bytes([device]))
        if len(data) < 2:
            return None
        return ".".join(str(b) for b in data[1:])

    def serial(self) -> str:
        data = self.transact(CMD_GET_SN, bytes([DEVICE_RX]))
        return data[1:].decode("ascii", "replace")

    def mac(self, device: int) -> str | None:
        if device == DEVICE_RX:
            data = self.transact(CMD_GET_MAC_RX)
        else:
            # TX responses are prefixed with the transmitter index.
            data = self.transact(CMD_GET_MAC_TX, bytes([device - 1]))[1:]
        if not any(data):
            return None
        return ":".join(f"{b:02x}" for b in data)

    def heart_info(self) -> dict:
        d = self.transact(CMD_GET_HEART_INFO)
        if len(d) < 17:
            raise LarkError(f"short status response: {d.hex(' ')}")
        return {
            "tx": [
                {"online": d[0] == 1, "battery": d[2], "muted": d[4] == 1},
                {"online": d[1] == 1, "battery": d[3], "muted": d[5] == 1},
            ],
            "noise_on": d[6] == 1,
            "noise_level": d[7],
            "voice_level": d[8],
            "voice_mode": d[9],
            "shutdown": d[10],
            "light_on": d[11] == 0,
            "reverb_on": d[13] == 1,
            "reverb_level": d[14],
            "eq": d[12],
            "identify_on": d[15] == 1,
            "signal_mode": d[16],
        }


def name_of(mapping: dict, value: int) -> str:
    return next((k for k, v in mapping.items() if v == value), f"unknown ({value})")


def cmd_status(lark: Lark, _args):
    info = lark.heart_info()
    print(f"receiver   firmware {lark.version(DEVICE_RX)}, serial {lark.serial()}, mac {lark.mac(DEVICE_RX)}")
    for index, tx in enumerate(info["tx"], start=1):
        if tx["online"]:
            device = DEVICE_TX1 if index == 1 else DEVICE_TX2
            muted = ", MUTED" if tx["muted"] else ""
            print(
                f"tx{index}        online, battery {tx['battery']}%{muted}, "
                f"firmware {lark.version(device)}, mac {lark.mac(device)}"
            )
        else:
            print(f"tx{index}        offline")
    noise = name_of(NOISE_LEVELS, info["noise_level"]) if info["noise_on"] else "off"
    reverb = name_of(REVERB_LEVELS, info["reverb_level"]) if info["reverb_on"] else "off"
    print(f"noise      {noise}")
    print(f"voice      {info['voice_level']} (0-{VOICE_LEVEL_MAX})")
    stereo = info["voice_mode"] == VOICE_MODES["stereo"]
    print(f"mode       {name_of(VOICE_MODES, info['voice_mode'])}{' (tx1 left, tx2 right)' if stereo else ''}")
    print(f"eq         {name_of(EQ_PRESETS, info['eq'])}")
    print(f"reverb     {reverb}")
    print(f"light      {'on' if info['light_on'] else 'off'}")
    print(f"identify   {'on (tx1 purple, tx2 yellow)' if info['identify_on'] else 'off'}")
    print(f"signal     {name_of(SIGNAL_MODES, info['signal_mode'])}")
    print(f"shutdown   {name_of(SHUTDOWN_TIMES, info['shutdown'])}")


def cmd_noise(lark: Lark, args):
    if args.value == "off":
        level = lark.heart_info()["noise_level"]
        lark.set(CMD_SET_NOISE, bytes([0, level]))
    else:
        lark.set(CMD_SET_NOISE, bytes([1, NOISE_LEVELS[args.value]]))


def cmd_voice(lark: Lark, args):
    lark.set(CMD_SET_VOICE_LEVEL, bytes([args.value]))


def cmd_mode(lark: Lark, args):
    lark.set(CMD_SET_VOICE_MODE, bytes([VOICE_MODES[args.value]]))


def cmd_reverb(lark: Lark, args):
    if args.value == "off":
        level = lark.heart_info()["reverb_level"]
        lark.set(CMD_SET_REVERB, bytes([0, level]))
    else:
        lark.set(CMD_SET_REVERB, bytes([1, REVERB_LEVELS[args.value]]))


def cmd_eq(lark: Lark, args):
    lark.set(CMD_SET_EQ, bytes([EQ_PRESETS[args.value]]))


def cmd_light(lark: Lark, args):
    # Inverted: 0 turns the light on, matching status byte 11.
    lark.set(CMD_SET_LIGHT, bytes([0 if args.value == "on" else 1]))


def cmd_identify(lark: Lark, args):
    # The receiver replies ff (rejected) unless both transmitters are online.
    lark.set(CMD_SET_TX_IDENTIFY, bytes([1 if args.value == "on" else 0]))


def cmd_signal(lark: Lark, args):
    lark.set(CMD_SET_SIGNAL_MODE, bytes([SIGNAL_MODES[args.value]]))


def cmd_shutdown(lark: Lark, args):
    lark.set(CMD_SET_SHUTDOWN_TIME, bytes([SHUTDOWN_TIMES[args.value]]))


def cmd_mute(lark: Lark, args):
    lark.set(CMD_SET_TX_MUTE, bytes([args.tx - 1, 1 if args.value == "on" else 0]))


def voice_level(text: str) -> int:
    value = int(text)
    if not 0 <= value <= VOICE_LEVEL_MAX:
        raise argparse.ArgumentTypeError(f"must be 0-{VOICE_LEVEL_MAX}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lark", description="Control a Hollyland Lark A1 receiver.")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="show transmitters, battery and current settings").set_defaults(func=cmd_status)

    p = sub.add_parser("noise", help="noise cancellation")
    p.add_argument("value", choices=["off", *NOISE_LEVELS])
    p.set_defaults(func=cmd_noise)

    p = sub.add_parser("voice", help="voice level")
    p.add_argument("value", type=voice_level, metavar=f"0-{VOICE_LEVEL_MAX}")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("mode", help="mono, or stereo with tx1 on the left channel and tx2 on the right")
    p.add_argument("value", choices=list(VOICE_MODES))
    p.set_defaults(func=cmd_mode)

    p = sub.add_parser("reverb", help="reverb")
    p.add_argument("value", choices=["off", *REVERB_LEVELS])
    p.set_defaults(func=cmd_reverb)

    p = sub.add_parser("eq", help="EQ preset")
    p.add_argument("value", choices=list(EQ_PRESETS))
    p.set_defaults(func=cmd_eq)

    p = sub.add_parser("light", help="indicator light")
    p.add_argument("value", choices=["on", "off"])
    p.set_defaults(func=cmd_light)

    p = sub.add_parser("identify", help="color-match each transmitter's light to the receiver (tx1 purple, tx2 yellow); needs both transmitters online",
    )
    p.add_argument("value", choices=["on", "off"])
    p.set_defaults(func=cmd_identify)

    p = sub.add_parser("signal", help="wireless signal mode")
    p.add_argument("value", choices=list(SIGNAL_MODES))
    p.set_defaults(func=cmd_signal)

    p = sub.add_parser("shutdown", help="auto power-off")
    p.add_argument("value", choices=list(SHUTDOWN_TIMES))
    p.set_defaults(func=cmd_shutdown)

    p = sub.add_parser("mute", help="mute a transmitter")
    p.add_argument("tx", type=int, choices=[1, 2])
    p.add_argument("value", choices=["on", "off"])
    p.set_defaults(func=cmd_mute)

    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        with Lark() as lark:
            args.func(lark, args)
    except LarkError as e:
        print(f"lark: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
