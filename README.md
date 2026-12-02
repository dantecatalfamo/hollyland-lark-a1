# lark

Control a Hollyland Lark A1 wireless microphone from your computer, without the phone app.

Plug the USB-C receiver into your computer and change noise cancellation, voice level, mono or stereo output, EQ, reverb, the indicator light, mic recognition, wireless signal mode, auto power-off and transmitter mute from the command line. No drivers needed: the receiver's settings channel is plain USB HID.

## Install

Requires Python 3.10 or later.

```sh
pip install .
```

Or with [pipx](https://pipx.pypa.io/), to keep it in its own environment:

```sh
pipx install .
```

### Linux

Regular users can't open the receiver until you install the udev rule:

```sh
sudo cp 99-hollyland-lark.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
```

Then unplug the receiver and plug it back in.

## Usage

```
$ lark status
receiver   firmware 1.0.3.5, serial XXXXXXXXXXX, mac xx:xx:xx:xx:xx:xx
tx1        online, battery 95%, firmware 1.0.3.5, mac xx:xx:xx:xx:xx:xx
tx2        offline
noise      low
voice      3 (0-5)
mode       mono
eq         balance
reverb     off
light      on
identify   off
signal     normal
shutdown   15m
```

| Command | Values |
|---|---|
| `lark status` | Shows transmitters, battery, firmware and current settings |
| `lark noise <value>` | `off`, `low`, `medium`, `high` |
| `lark voice <value>` | `0` to `5` |
| `lark mode <value>` | `mono` mixes both transmitters into both channels; `stereo` puts TX1 on the left channel and TX2 on the right |
| `lark eq <value>` | `balance`, `low`, `bright` |
| `lark reverb <value>` | `off`, `small`, `medium`, `large` |
| `lark light <value>` | `on`, `off` |
| `lark identify <value>` | `on`, `off`: each transmitter's light changes color to match an LED on the receiver (TX1 purple, TX2 yellow), so you can tell which mic is which. The app calls this "Mic Recognition". Both transmitters must be online, or the receiver rejects it |
| `lark signal <value>` | `normal` for everyday use, `performance` for crowded or interference-heavy environments. The official app hides this setting in some countries, based on your IP address |
| `lark shutdown <value>` | `15m`, `never` |
| `lark mute <tx> <value>` | `tx` is `1` or `2`; `value` is `on` or `off` |

Settings are applied immediately and kept by the receiver and transmitters.

## Web UI

`web/index.html` is a single page with the same controls, plus live battery and connection status. It talks to the receiver through WebHID, so it needs nothing installed, but it only works in Chrome or Edge (Firefox and Safari don't support WebHID).

Open `web/index.html` in Chrome, click **Connect** and pick "Wireless Microphone". If Connect does nothing, serve the page from localhost instead:

```sh
python3 -m http.server -d web 8000
```

Then open <http://localhost:8000>. On Linux, install the udev rule above first.

## Compatibility

Tested with a Lark A1 USB-C receiver (USB ID `3547:0407`, firmware 1.0.3.5) on macOS. It should work on Windows and Linux, but they haven't been tested yet. The web page has been tested in Chrome on macOS. The Lightning receiver can't be plugged into a computer, so it isn't supported.

What's been verified on hardware:

| Command | Verified |
|---|---|
| `noise`, `light`, `mute`, `identify` | Device lights showed the change |
| `mode` | Listened: stereo puts TX2 (yellow) on the right channel, so TX1 is on the left |
| `eq` | Receiver acknowledged and read back the change |
| `voice`, `reverb` | Not yet tested: the change is only audible, and nobody has listened for it |
| `shutdown` | Not yet tested: confirming it means waiting 15 minutes for the transmitters to power off |
| `signal` | Not yet tested: a radio setting with no visible or audible effect; only a range or dropout test would show it |

## Protocol

The receiver exposes four USB interfaces: a HID interface, two USB audio interfaces, and an Apple iAP2 interface for the iPhone app. Settings go over the HID interface as **feature report 5** (64 bytes). Each command is a SET_REPORT followed by a GET_REPORT to read the reply.

Request:

```
05 03 AA DD <cmd> <len hi> <len lo> <payload...> EF   (zero-padded to 64 bytes)
```

Response:

```
05 03 BB DD <cmd> <len hi> <len lo> <payload...> <checksum>
```

Set commands reply with a one-byte payload, `00` on success.

| Cmd | Name | Payload |
|---|---|---|
| 1 | Set voice mode | `[mode]`: 0 mono, 1 stereo |
| 2 | Get voice mode | none |
| 3 | Set voice level | `[level]`: 0 to 5 |
| 4 | Get voice level | none |
| 5 | Set reverb | `[on, level]`: level 0 small, 1 medium, 2 large |
| 6 | Get reverb | none |
| 7 | Set EQ | `[preset]`: 1 low, 2 bright, 3 balance |
| 8 | Get EQ | none |
| 13 | Get firmware version | `[device]`: 0 receiver, 1 TX1, 2 TX2 |
| 18 | Get serial number | `[device]` |
| 19 | Set noise cancellation | `[on, level]`: level 0 low, 1 medium, 2 high |
| 20 | Get noise cancellation | none |
| 22 | Set transmitter mute | `[tx index, muted]`: tx index 0 or 1 |
| 31 | Get status | none |
| 33 | Set indicator light | `[value]`: 0 on, 1 off |
| 35 | Set mic recognition | `[value]`: 1 on, 0 off |
| 39 | Set auto power-off | `[value]`: 0 15 minutes, 1 never |
| 48 | Get receiver MAC | none; returns 6 bytes |
| 49 | Get transmitter MAC | `[tx index]`: 0 or 1; returns the index then 6 bytes |
| 63 | Set signal mode | `[value]`: 0 normal, 1 performance |
| 64 | Get signal mode | none |

The status response (cmd 31) payload:

| Byte | Meaning |
|---|---|
| 0, 1 | TX1, TX2 online |
| 2, 3 | TX1, TX2 battery percentage |
| 4, 5 | TX1, TX2 muted |
| 6, 7 | Noise cancellation on, level |
| 8 | Voice level |
| 9 | Voice mode |
| 10 | Auto power-off |
| 11 | Indicator light (0 is on) |
| 12 | EQ preset |
| 13, 14 | Reverb on, level |
| 15 | Mic recognition |
| 16 | Signal mode |

The receiver also has commands for pairing, reboot and firmware updates, and command 69, which the app sets from a per-country server setting called `EnhancedModeSwitch` and never shows to the user. `lark` deliberately leaves those out.

The last byte of each response isn't a checksum of the payload: it depends only on the command and the length. `lark` doesn't check it, and neither does the official app.

## Disclaimer

This is an independent project and isn't affiliated with or endorsed by Hollyland. The protocol was worked out for interoperability. Use it at your own risk.
