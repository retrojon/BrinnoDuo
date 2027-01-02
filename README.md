# Brinno on OpenWrt

Run a local photo archive and live viewer for a Brinno door camera on an
OpenWrt router. When the camera reports a possible knock, the router can
send a **KNOCK** message to your private Telegram chat straight away.
It then checks the SD card and archives up to three photos, even with the
browser closed. With Telegram enabled, each saved photo follows in the chat.

**R5** · [Install on OpenWrt](SETUP.md) · [Run as a service](SERVICE.md) · [Set up Telegram](TELEGRAM.md) · [UDP protocol](PROTOCOL.md) · [Test results](#tested-on-openwrt)

![R5 overview showing a saved knock, live-view control, battery, Telegram status, recent photos and SD card totals](docs/overview.jpg)

*The screenshots show the R5 web interface in Chromium with sample data and
original illustrations. They contain no photographs from a real camera.*

## What you can do

| Task | Where to start |
| --- | --- |
| See who knocked | **Overview** shows the most recently saved photo, battery level and last camera contact. |
| Find an earlier visit | **Knock gallery** filters saved photos by camera date. Open a photo to download the JPEG. |
| Pick another frame from a burst | **SD card** groups frames A–H by time. Blue letters mark local copies. Select another letter to fetch that frame from the camera. |
| Watch live | **Start live view** opens an MJPEG stream for one viewer for up to 60 seconds. Automatic retrieval pauses while the viewer is active. |
| Check from your phone | Use the [mobile dashboard](docs/mobile.jpg) over a trusted LAN or VPN, or opt in to Telegram commands. |

| Knock gallery | SD card browser |
| :---: | :---: |
| [![Gallery of eight saved knocks with a date filter](docs/gallery.jpg)](docs/gallery.jpg) | [![Dated SD folders and rows of burst frames A through H](docs/sd-card.jpg)](docs/sd-card.jpg) |

## Before you install

This is an unofficial MicroPython server for **one camera already connected
to Wi-Fi**. It implements the [observed Brinno UDP protocol](PROTOCOL.md).
Check the [DNS names and ports](SETUP.md#camera-dns) against your camera’s
firmware before changing its DNS answers. The server does not provision Wi-Fi.

- **Router:** OpenWrt, MicroPython Unix and persistent storage. New SD reads
  require 76 MiB free. No external web assets or video codecs are needed.
- **Network:** control of the camera’s DNS resolver and a trusted management
  network. The dashboard uses plain HTTP without a login. Anyone on the
  permitted management subnet can see photos and control the camera.
  **Keep port 8765 and the camera UDP ports off the public internet.**
- **Telegram:** disabled by default. The included TLS module targets
  little-endian MIPS OpenWrt with musl soft-float. Check the
  [native requirements](TELEGRAM.md) before enabling it on another router.

## First run

Follow the [installation guide](SETUP.md#quick-start) to copy the project
and create **one private file**, `app/settings.py`, from
[`settings.example.py`](settings.example.py). Set the camera ID and local
addresses there. Run these commands from the directory containing `run.sh`:

```sh
sh run.sh check     # Check configuration, modules and frame buffers
sh run.sh test      # Exercise camera and bot logic with synthetic data
sh run.sh preview   # Open the dashboard with camera UDP disabled
```

Visit `http://<HTTP_IP>:8765/` using the router’s numeric management address.
Stop preview with Ctrl+C. After [configuring camera DNS](SETUP.md#camera-dns),
run `sh run.sh serve`. Wait for camera registration, then select **SD card →
Refresh index** once. This gives the first knock a baseline for detecting
new photos.

Already running an earlier build? See [upgrade and rollback](SETUP.md#upgrade-and-rollback).
To close SSH and start Brinno at boot, [switch to the OpenWrt service](SERVICE.md).

## How a knock becomes a photo

1. The camera contacts the router. In standby the server responds to camera
   traffic without periodically waking the camera to list the SD card.
2. If Telegram is enabled, the first report queues a text alert with the
   router's UTC time, report number, reported bytes and battery reading.
3. The router gives the camera at least four seconds to finish the burst.
   On a subsequent camera poll it requests the SD directory and compares
   it with the saved index. Large cards can take over a minute to scan.
4. For a complete new A–H burst, the router requests **A, C and E** on
   successive camera polls. It validates each JPEG, saves it in
   `app/data/knocks/` and queues it for Telegram if enabled. Manual SD
   downloads go to `app/data/sd-cache/`.

Nearby knocks can merge. Counts refer to saved photos, so one visit can
add three entries. The overview follows **save order**; the gallery
uses **camera time**. The [storage guide](SETUP.md#photos-storage-and-limits)
explains retention, duplicate filenames and backup considerations.

## Telegram examples

The bot accepts commands from one configured user in that user’s private
chat. It uses outbound HTTPS long polling. Bot chats are **not end-to-end
encrypted**. Enabling notifications shares event details and new knock photos with Telegram.

| Send in Telegram | Example reply or action |
| --- | --- |
| `/status` | Front door · Battery: 78% · Last contact: 1s ago · 8 knock photos · 0 queued |
| `/latest` or `/photo` | Sends the latest archived JPEG with its camera timestamp. |
| `/knocks` | 8 archived knock photos, followed by the three latest IDs, including `20260517-162418H`. |
| `/photo 20260517-162418B` | Sends the locally saved **B** frame from the 16:24:18 burst shown above. |
| `/sd` | Cached SD: 512 photos, 8 dates · Newest by camera time: `20260517-162418H` |
| `/live` | Shares the optional dashboard link. Tap **Start live view** in the browser. |

For an uncached frame, open it in **SD card** first. See the
[full command table and photo ID examples](TELEGRAM.md#command-reference)
and [private pairing instructions](TELEGRAM.md#connect-a-private-chat).

## Tested on OpenWrt

Hardware: TP-Link TL-MR3020 v3, OpenWrt 25.12.2, MicroPython Unix 1.23.0
and USB-backed storage. The design target is **2,560 KiB peak process RSS**.

| Router workload | Peak RSS observed |
| --- | ---: |
| Standalone Telegram command session | 1,592 KiB |
| R5 self-test: 64 synthetic 96 KiB frames and three verified HTTPS requests | 1,844 KiB |
| R5 camera service after registration and Telegram command testing | 1,844 KiB |
| Physical knock, SD scan and three Telegram photo uploads | 2,036 KiB |

These are separate process measurements. The service reading is the
high-water mark at the time it was sampled. Memory use can rise under other
workloads. [Measure RSS on your router](SETUP.md#measure-memory-on-your-router).

The router responded to private bot commands and returned a saved photo.
After a manual `procd` start on the router, camera check-ins resumed and
Telegram connected. Boot startup and crash recovery passed in an emulated
OpenWrt 25.12.2 system. A cold boot with USB storage still needs a hardware test.

In one physical test with more than 41,000 photos, Telegram accepted the
alert in the same second as the camera report. The directory scan took
79 seconds. Telegram accepted A, C and E at 89, 98 and 106 seconds after
the report. These are API timings; phone delivery can vary. Peak memory
during simultaneous live streaming and uploads and long-term battery life
remain untested.

For diagnostic counters, open **Diagnostics** in the dashboard. For packet
layouts and replay coverage, see [PROTOCOL.md](PROTOCOL.md).
