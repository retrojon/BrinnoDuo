# Install Brinno on OpenWrt

[Overview](README.md) · [Settings](#one-settings-file) · [DNS](#camera-dns) · [Telegram](TELEGRAM.md) · [Troubleshooting](#troubleshooting)

Start with one camera already joined to Wi-Fi, access to its DNS resolver,
a trusted management network and persistent storage. Record the original DNS
answers and any existing overrides before changing them. If upgrading, follow
the [migration steps](#upgrade-and-rollback) before starting the new server.

**Use a trusted management network.** HTTP is unencrypted and has no login.
Every permitted client can view photos and control the camera. Keep TCP 8765
and the camera UDP ports off the public internet. A camera ID is easy to copy.

## Quick start

1. Use the **Unix build of MicroPython** with `socket`, `select.poll`, `struct`,
   `binascii`, `json`, `gc`, `time` and filesystem support. The app needs no
   Python packages, video codecs or external web assets. Check the router clock
   before connecting the camera.
2. Extract the ZIP on a computer or clone the repository. Copy the project
   to `/opt/brinno-openwrt` on the router, so `run.sh` is directly inside
   that directory. The runtime needs `app/`, `run.sh` and the settings
   template. The documentation images in `docs/` can stay on your computer.
   Confirm the USB mount with `df -h`; OpenWrt's `/tmp` is RAM-backed.
   Keep the app, settings and photos outside `/www`.
   To verify a complete extraction before copying just the runtime files,
   run `sha256sum -c SHA256SUMS` from the extracted project directory.
3. In a router shell, create the one local settings file. In the editor,
   replace `CAMERA_ID` and the addresses using the [settings table](#one-settings-file).

   ```sh
   cd /opt/brinno-openwrt
   umask 077
   test -f app/settings.py || cp settings.example.py app/settings.py
   chmod 600 app/settings.py
   vi app/settings.py
   ```

   Save the file, close the editor and run:

   ```sh
   sh run.sh check
   sh run.sh test
   sh run.sh preview
   ```

   `check` tests modules, UI files and frame-buffer allocation. `test` uses
   synthetic packets and a temporary directory. Neither opens sockets. The
   test deliberately simulates Telegram rate limiting and a full queue.
   `preview` starts HTTP only. Visit `http://192.168.1.1:8765/` using your
   actual `HTTP_IP`. An empty gallery on a new installation is normal.
   Stop preview with **Ctrl+C**.
4. Set up [camera DNS](#camera-dns) separately. Confirm the camera can reach
   `UDP_IP` and only one server will answer it. Start the foreground service:

   ```sh
   sh run.sh serve
   ```

   Keep the shell open. Wake or restart the camera to trigger discovery.
   Look for `[Reg handshake]` and a power reading. Open **SD card → Refresh
   index** once to establish a baseline, try a knock, then test **Start live
   view → Stop live view**. Close live view before stopping the service.
   Once local capture works, optionally [pair a Telegram bot](TELEGRAM.md).

## One settings file

Edit `app/settings.py`, then restart the service. The [template](settings.example.py)
uses two example networks. Both bind addresses must be private IPv4 addresses
assigned to the router. On a single trusted LAN, `UDP_IP = HTTP_IP` also works.

| Setting | Meaning |
| --- | --- |
| `HTTP_IP` | Management address. The server accepts browser sources in its `/24` (first three octets), regardless of the interface netmask. Use the numeric HTTP URL. |
| `UDP_IP` | Local address receiving camera traffic. The four service names below resolve to this address in the example. |
| `CAMERA_ID` | Camera MAC, 12 hexadecimal digits with optional colons. Replace the placeholder before `serve`. |
| `CAMERA_IP` | Choose one of the three modes below. This describes the **source** seen by the server. |
| `WEB_PEER` | `""` or one additional exact IPv4 address, e.g. a trusted WireGuard client. A shared NAT address grants access to everyone behind it. Forwarding headers are ignored. |
| `TG_*` | Optional [Telegram settings](TELEGRAM.md). Keep `app/settings.py` private and outside any web root. |

| `CAMERA_IP` example | Behavior |
| --- | --- |
| `"192.168.20.0/24"` | Follow the ID on a trusted private `/24`, including after DHCP changes. A matching discovery or registration selects the peer. The server drops the old peer and cancels any active SD transfer. Retry interrupted reads. |
| `"192.168.20.42"` | Accept this exact source and the configured camera ID. With NAT, use the translated address the router sees. |
| `""` | Look up the matching MAC in `/tmp/dhcp.leases` once at startup. Requires a local private lease; restart after a change. |

## Camera DNS

Use the resolver the **camera** receives via DHCP. Scope the overrides to the
camera network where possible. These are IPv4 **A** answers in hosts-file
format; a [copyable example](openwrt/camera.hosts.example) is included for
resolvers such as dnsmasq. Replace `192.168.20.1` with `UDP_IP` in the first
four rows only. The app makes no DNS, firewall, NAT or routing changes.

```text
192.168.20.1  000.wss.my.brinno.com
192.168.20.1  8485.cs.my.brinno.com
192.168.20.1  8485.csp.my.brinno.com
192.168.20.1  phv-wss000.brinno.com
12.133.84.152 phv.dnstest.rumbledev.com
```

**Keep the connectivity test separate.** A local answer of `12.133.84.152`
matched the public answer at the time of testing. Returning a private router
address for that name produced an internet warning. There was no traffic to
the test IP in the successful boot trace. The exact check and operation with
the WAN unplugged remain unverified. [Boot observations](PROTOCOL.md#dns-and-startup)
explain which names appeared.

From a client using the camera's DNS view, check the answers with
`nslookup 8485.csp.my.brinno.com` and `nslookup phv.dnstest.rumbledev.com`.
Discovery uses **UDP 2660** and advertises **UDP 39511**. The server also
binds **UDP 2049, 2404 and 2669**. All five must be free on `UDP_IP`.

## Photos, storage and limits

- **Knocks:** a possible event triggers a directory read after a four-second
  settling period. The server retrieves one newly added frame, even if the
  camera clock moved backwards. Nearby knocks can merge. Without a prior
  index, the first event can select an existing photo.
- **SD card:** browse the saved index without waking the camera. Refresh
  explicitly to see changes. Select a frame to fetch it; the browser can
  reopen saved photos while the camera is offline. Camera filenames retain
  their own times. The dashboard clock uses the browser's time zone.
- **Live:** one viewer, up to 60 seconds. A slow viewer may skip frames.
  Automatic retrieval pauses during live view. Check the SD card afterwards
  for a missed knock. Live frames stay in memory.

All runtime files are under `app/data/`:

| Path | Contents |
| --- | --- |
| `knocks/` | Automatic JPEG archive. The overview shows the last saves; the gallery sorts by camera time. |
| `latest-<ID>.jpg` | Replaceable copy of the most recent automatic save. |
| `sd-<ID>.txt` | Cached index, one path per line. |
| `sd-cache/` | Manual JPEG downloads, separate from knocks. |
| `received/` | Diagnostic ring of up to 12 unsolicited images per source IP. |
| `telegram-<ID>.json`, `console-<ID>.json` | Private bot state including owner, pending notification IDs and command offset. |
| `*.part` | Temporary transfers. |

New reads require **76 MiB** free (64 MiB reserve plus 12 MiB working space).
The manual cache stops at 250 images. Knocks have no count limit. There is
no automatic pruning of either collection; the same camera path reuses the
same filename. Back up important photos. Close viewers and stop the service
before moving files or upgrading. Keep `app/data/` and `app/settings.py`
together for the same camera and out of Git. Use a separate directory for a
different camera.

## Upgrade and rollback

1. Extract R5 into a **new** directory. Leave the working installation intact.
   Create `app/settings.py` from the new template and transfer your settings
   locally. Check the camera ID before copying any photos.
2. Stop live view and the old server. Stop any standalone bot using the same
   token. Copy the old camera's `data/` directory to the new `app/data/`,
   preserving timestamps so that recent photos keep their order. Check the
   result for accidental `app/data/data/` nesting. Avoid merging two archives.
3. Run `sh run.sh check`, then `sh run.sh serve`. Confirm the gallery, SD
   index, camera registration and optional `/status` reply. Existing gallery
   pictures are not queued as new notifications. A migrated Telegram queue
   can still contain unsent items.
4. To roll back, stop R5, retain any new photos and restart the old server
   from its original directory. Revert any DNS or startup changes separately.

## Optional OpenWrt startup

After a successful foreground test, stop it. The [procd example](openwrt/brinno.init)
expects `/opt/brinno-openwrt` on storage mounted **before** service startup.
Use a subnet or fixed camera address if DHCP leases are unavailable at boot.
The script skips startup when the installation or settings are missing.
Nothing installs or enables it automatically.

```sh
(
  set -e
  test ! -e /etc/init.d/brinno
  test ! -L /etc/init.d/brinno
  cp /opt/brinno-openwrt/openwrt/brinno.init /etc/init.d/brinno
  chmod 755 /etc/init.d/brinno
  /etc/init.d/brinno start
)
logread | grep -i brinno
```

Verify `/health`, camera registration and storage before running
`/etc/init.d/brinno enable`. To roll back, run `/etc/init.d/brinno stop`
and `/etc/init.d/brinno disable`. Restore any DNS overrides separately.

## Troubleshooting

| Symptom | First checks |
| --- | --- |
| Browser shows 400 or 403 | Use `http://<HTTP_IP>:8765/`. Check the source logged by the router, especially across a VPN. |
| Dashboard works, camera waits | `/health` tests HTTP only. Check `/traffic`, DNS, `CAMERA_ID`, translated source IP, and the discovery and session ports. |
| Address already in use | Stop preview or the previous instance on this address. Check for another UDP listener, including NFS on 2049. |
| Missing knock photo | Wait for subsequent camera polls. Inspect `[AUTO]` and `[SD]` logs, disk free space and the SD index. Refresh and fetch the frame manually if needed. |
| Live view fails or SD is busy | Close other viewers, wait for pending SD work and retry. A normal live disconnect sends `STOP8`. |

## Measure memory on your router

Run the following from a second shell after testing the dashboard, live view
and Telegram. Select the PID for `main.py serve` if other instances are running.

```sh
for pid in $(pidof micropython); do
    echo "PID $pid"
    grep -E 'VmRSS|VmHWM|RssAnon|RssFile|Threads' /proc/$pid/status
done
```

`VmRSS` is current resident memory. `VmHWM` is the peak since this process
started. Include resident file pages. The virtual size shown by `top` and the
free MicroPython heap on the dashboard measure different things. The launcher
sets a 1,536 KiB GC heap and the server uses two 96 KiB live buffers.
See [router measurements](README.md#tested-on-openwrt) and
[packet replay results](PROTOCOL.md#reproducing-the-checks).
