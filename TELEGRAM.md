# Optional Telegram notifications and commands

[Overview](README.md) · [Pair a bot](#connect-a-private-chat) · [Commands](#command-reference) · [Troubleshooting](#troubleshooting) · [Native build](#native-build)

Use a dedicated bot. When enabled, Telegram receives your commands, knock
reports and up to three automatically saved photos per burst. Bot chats
are **not end-to-end encrypted**. Keep your token private,
including in logs, backups and shell history. Never put it in the template,
a URL in the browser or a chat with anyone else.

The included `app/telegram.so` targets OpenWrt 25.12.2 ramips/mt76x8,
little-endian MIPS 24Kc/24KEc, musl soft-float, 4 KiB pages, MicroPython Unix
1.23 with `ffi`. Telegram needs IPv4 DNS, outbound TCP 443, a correct router
clock and `/etc/ssl/certs/ca-certificates.crt`. No port forwards, firewall
edits, Python packages, `curl` or Python SSL module are needed.

## First test, with no credentials

Use a fresh private directory on USB storage. Run from the directory
containing `run.sh`, for example `/opt/brinno-openwrt`:

```sh
umask 077
test -f app/settings.py || cp settings.example.py app/settings.py
sh run.sh test
/usr/bin/time -v sh run.sh telegram-test
```

Both tests use synthetic camera packets, dummy chat IDs, a temporary directory
and mocked notification delivery. `telegram-test` additionally makes three
verified HTTPS `GET /` requests to `api.telegram.org` during 64 simulated 96 KiB
frames. No credentials or images go out. HTTP 302 is expected. Compare the
larger of the reported RSS peaks with **2560 KiB**. This measures a test
process; verify the actual service again under normal load. No memory cap is
enforced. The tests need 76 MiB of free disk space.

## Connect a private chat

1. In Telegram open the official verified **@BotFather**, use `/newbot`
   and follow its prompts. Disable adding the bot to groups. Use a fresh bot
   without a webhook or other pollers. Open its private chat and tap Start.
2. Run `chmod 600 app/settings.py` and `vi app/settings.py` on the router.
   Set `TG_TOKEN` to the quoted token. Keep `TG_ENABLED = False` for now.
3. Run `sh run.sh pair`. In the bot's **private chat** send the exact
   `/pair ...` line printed by the router. Check that the ID belongs to you.
   Set `TG_USER` to the printed number **without quotes**. Pairing never edits
   settings and never automatically authorizes a sender. This consumes pending
   updates on this dedicated bot. If the code expires, repeat the command.
4. With `TG_COMMANDS = True`, run `sh run.sh bot`. Send `/commands` and
   `/status`. This explicit test mode runs even with `TG_ENABLED = False`.
   It opens no camera or dashboard sockets and never requests SD reads.
   It can send photos from **this R5 directory** on request. A fresh copy
   correctly reports no contact and no photos. Stop it with Ctrl+C.
5. Configure the camera in the same private settings file using the
   [camera setup](SETUP.md#one-settings-file). Set `TG_ENABLED = True`.
   Run `sh run.sh check`. Stop any previous camera service before starting
   `sh run.sh serve`. Only one process may listen for the camera or poll a
   given bot. Do not point two servers at the same data directory.
6. Verify the dashboard shows Telegram connected. Refresh the SD index once
   if the directory is new. Knock and look for `[TG] knock alert delivered`.
   Each saved photo should then log `[SD] saved JPEG` followed by
   `[TG] knock delivered`. Compare the last picture with `/latest`.
   A fresh R5 directory has its own archive. If upgrading, follow the
   [migration instructions](SETUP.md#upgrade-and-rollback) before starting R5.

`test`, `telegram-test`, `pair` and `bot` can run alongside an older
camera-only server. `serve` and `preview` need the dashboard port free.
To disable Telegram set `TG_ENABLED = False` and restart the service.
To revoke a leaked token use BotFather and update only the private file.

## Private settings

Edit only `app/settings.py` and restart the service after changes. The
[template](settings.example.py) is safe to share; your edited file is private.

| Setting | Default | What to change |
| --- | --- | --- |
| `TG_ENABLED` | `False` | Set `True` to enable Telegram in `serve`. Explicit `pair` and `bot` modes work while this is off. |
| `TG_TOKEN` | `""` | Paste the dedicated bot token between the quotes on the router. |
| `TG_USER` | `0` | Replace zero with the **unquoted integer** from `sh run.sh pair`. |
| `TG_NAME` | `"Front door"` | Short label for status messages and photo captions. |
| `TG_COMMANDS` | `True` | Set `False` for outgoing knock notifications only. |
| `TG_CAMERA_READS` | `False` | Set `True` only if you want `/refresh` to request a new index from the camera. |
| `TG_LINK` | `""` | Optional trusted dashboard URL, e.g. `http://192.168.1.1:8765/`. Telegram will see this address. The phone still needs LAN or VPN access. |

Every command must come from a non-bot sender whose user ID **and** private
chat ID match `TG_USER`. The bot ignores group chats, forwarded messages and
commands more than three minutes old. It accepts no shell commands.

## Command reference

The examples use the [sample dashboard](README.md) on May 17, 2026.
Multi-line replies are shortened in the table. Only `/refresh` can initiate
a camera read directly from chat.

| Send | Example response | Source or limit |
| --- | --- | --- |
| `/help`, `/commands`, `/start` | `/status  Camera and battery` … | Lists the available commands. |
| `/status` | Front door · Battery: 78% · Last contact: 1s ago · 8 knock photos · 0 queued | Last report and local queue. |
| `/latest` or `/photo` | JPEG · `Camera time: 2026-05-17 16:24:18 H` | Most recently archived knock by save order. |
| `/photo 20260517-162418B` | JPEG · `Camera time: 2026-05-17 16:24:18 B` | Exact local archive or SD cache ID. |
| `/knocks` | `8 archived knock photos` · `20260517-162418H` · `20260517-143709H` · `20260517-085621H` | Up to three IDs in save order. |
| `/today` | `20260517 UTC (camera filenames): 3 knock photos` … | Up to five latest filenames matching today’s UTC date. |
| `/sd` | `Cached SD: 512 photos, 8 dates` · `Newest by camera time: 20260517-162418H` | Last saved index, even if the camera is asleep. |
| `/storage` | `2840 MiB free on router storage` | Free space on the router volume containing `app/data/`. |
| `/live` | `Open the dashboard and tap Start live view:` followed by the configured URL | With an empty `TG_LINK` the reply is `Dashboard link disabled.` |
| `/refresh` | `Remote SD reads disabled.` or `SD refresh queued. Waiting for the camera.` | Optional; at most once per minute. A second reply reports completion or timeout. |

### Request a specific frame

Use `YYYYMMDD-HHMMSS` followed by a single uppercase letter **A–H**.
For example, `20260517-162418B` means **17 May 2026, 16:24:18, frame B**.
Use the camera timestamp, even if it differs from the dashboard clock.

1. Send `/knocks` and copy a returned ID. Send `/photo 20260517-162418H`
   using your actual ID, without a `.jpg` suffix.
2. To select a different frame, open **SD card**, choose the date and search
   for `16:24:18`. In the [example burst](docs/sd-card.jpg), B, C and H are
   already saved. Select a missing letter to fetch that frame and wait for
   the image to open.
3. Send `/photo 20260517-162418B` using the new letter. A reply of
   `Photo unavailable. Download it on the SD page first.` means the router
   has no local copy. Refreshing the index alone does not download photos.

### Example notification

The router queues a short text as soon as it detects a possible knock:

```text
KNOCK · Front door
2026-05-17 16:24:20 UTC
Report #12 · 0 bytes reported
Battery: 78%
```

The byte count comes from the camera report. It can be zero before any
photos arrive. After the SD scan, each saved JPEG gets a separate caption
using the camera clock. `TG_LINK`, if set, appears on both text and photos.

```text
Front door · Knock
Camera time: 2026-05-17 16:24:18 A
Battery: 78%
http://192.168.1.1:8765/
```

A manually requested image uses `Front door · Photo` and omits the battery
line. It does not add a knock to the archive.

## Delivery and limitations

Text alerts take priority over waiting photos and command replies. A
transfer already in progress, a retry delay or a rate limit can delay the
alert. The SD scan can take over a minute on a large card. A report can
produce a text alone if the router finds no new photos or cannot save them.
Manual SD downloads stay local until requested.

`app/data/telegram-<ID>.json` holds up to eight pending text alerts, 16
pending photo references, 32 recently delivered photo IDs and a command
offset. Older state files load with an empty text queue. Each full queue
preserves its head and drops the oldest other waiting item. No
archive file is deleted. Reused camera filenames can suppress a photo upload
or replace a queued image. State is replaced by rename. A crash or lost
reply after an upload can cause a duplicate. A storage failure can lose a
pending alert. Changing bot or owner requires moving the old state file aside
while stopped; old queued images are never automatically reassigned.

One native worker handles DNS, TLS and 2 KiB upload blocks within the same
process. It cancels an idle 45-second long poll when a knock is queued.
The API reads one update at a time, caps responses at 24 KiB and skips
oversized updates when their ID is available. Retries back off from 5 to
640 seconds and honor Telegram rate limits. A missing file, invalid photo
or oversized upload skips that delivery. A persistent failure can delay
commands and later alerts. The camera service continues independently.
The dashboard shows Telegram state and queue length, without credentials.

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `Set TG_USER to your numeric private Telegram ID` | Pairing only prints the ID. Replace `TG_USER = 0` with that integer, save and restart. Leave out quotes. |
| Unknown battery, no contact or empty gallery | `sh run.sh bot` runs without camera UDP. Use `serve` with the correct archive to see live camera state. |
| No response in the private chat | Check `TG_COMMANDS`, `TG_USER`, the router clock, and that only one process polls the bot. |
| HTTP 401 or 403 | Verify the token with BotFather and check that the user has started and unblocked the bot. |
| HTTP 409 | Stop a competing poller or use a dedicated bot without a webhook. |
| HTTP 429 | The API has rate-limited requests. Let the retry timer expire. Simulated 429 messages during `test` are expected. |
| Certificate verification error | Check the UTC clock and CA bundle. Run `sh run.sh telegram-test` on the supported target. |

The client requires TLS 1.3, X25519, AES-GCM, SHA-256, RSA
certificates, SNI and `api.telegram.org` hostname verification. It trusts
only Go Daddy Root Certificate Authority - G2 from the system bundle. A
server certificate chain change may require a new build. There is no
fallback to unverified TLS.

## Native build

`native/telegram.c` embeds Mbed TLS 3.6.8 under the Apache-2.0 option
([upstream terms](native/MBEDTLS-LICENSE.txt)). Rebuild it for security
updates; installing router TLS updates alone does not update this copy.
Use the OpenWrt 25.12.2 ramips/mt76x8 GCC 14.3 toolchain on Linux, its
`bin` in PATH, `STAGING_DIR` set, and a disposable Mbed TLS tree:

```sh
curl -fLO https://sources.openwrt.org/mbedtls-3.6.8.tar.bz2
echo 'bc54b818e87f49c0b3281dd85d24adaede0e63b4e822e3fbd49c005a38b9595b  mbedtls-3.6.8.tar.bz2' | sha256sum -c -
tar -xjf mbedtls-3.6.8.tar.bz2
MBED_SRC="$PWD/mbedtls-3.6.8" sh native/compact.sh
```

The build script replaces that source tree's configuration with
`native/compact.h`, cleans its library objects and creates `app/telegram.so`.
