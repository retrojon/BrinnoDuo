# Run Brinno as an OpenWrt service

[Setup](SETUP.md) · [Init script](openwrt/brinno.init) · [Daily commands](#daily-commands) · [Troubleshooting](#troubleshooting)

OpenWrt's `procd` runs `sh run.sh serve` in the background. The dashboard,
camera listener and optional Telegram bot share one process. You can close
SSH and leave `screen` behind. The service uses the same `app/settings.py`
and `app/data/` as your foreground session.

**Already installed?** Skip to [Check the service](#check-the-service).

## Install the init script

First [test the camera in the foreground](SETUP.md#quick-start). As root,
open a second SSH session and go to the directory containing `run.sh`.
For the default layout, use `cd /opt/brinno-openwrt`. For an existing
installation, use its actual directory. Keep `openwrt/brinno.init` with it.

Use a trusted, persistent directory that only administrators can modify.
The service runs as root. Check `df -h .` and make sure the app and its
data are on the expected storage. USB storage must be ready before startup.

This block checks the installation and writes `/etc/init.d/brinno` with
the current directory in place of the template path. It refuses to replace
an existing service. Starting it and enabling it at boot are separate steps.

```sh
(
    set -eC
    svc=/etc/init.d/brinno
    if [ -e "$svc" ] || [ -L "$svc" ]; then
        echo "$svc already exists. Check the installed service first."
        exit 1
    fi
    dir=$(pwd -P)
    case "$dir" in
        /|*[!a-zA-Z0-9_./-]*)
            echo "Use a directory with only letters, digits, / . _ or - in its path."
            exit 1 ;;
    esac
    sh run.sh check
    init=$(sed "s|/opt/brinno-openwrt|$dir|g" openwrt/brinno.init)
    printf '%s\n' "$init" | grep -Fqx "    local root=$dir"
    printf '%s\n' "$init" | sh -n
    printf '%s\n' "$init" > "$svc"
    chmod 755 "$svc"
    echo "Installed $svc for $dir"
)
```

## Switch from screen to procd

1. Close live view and let SD transfers finish.
2. Return to the terminal running Brinno. If detached, use `screen -ls`
   and `screen -r NAME` with the correct session name. Press **Ctrl+C** in
   the foreground server and wait for the prompt. Detaching leaves it running.
3. Stop any preview or standalone bot using this installation or bot token.
4. Start the service once:

```sh
/etc/init.d/brinno start
```

## Check the service

Allow a few seconds for startup. Run these commands on the router:

```sh
/etc/init.d/brinno status
ubus call service list '{"name":"brinno"}'
logread | tail -n 60
```

Look for `running`, a stable PID and the correct path to `run.sh` in the
`ubus` output. The startup log should include `Brinno UDP` and `Dashboard`.
Keep logs private: they can contain addresses, camera IDs and filenames.

From a trusted browser, replace `HTTP_IP` with your management address:

| Check | Expected result |
| --- | --- |
| `http://HTTP_IP:8765/health` | `Brinno dashboard OK` confirms HTTP is responding. |
| `http://HTTP_IP:8765/traffic` | **Received** increases after a camera check-in. Counters start at zero on every launch. |
| `http://HTTP_IP:8765/` | Recent camera contact, expected storage and gallery, and Telegram connected if configured for commands. |

A camera may resume sending status packets directly to UDP 39511. A new
discovery on UDP 2660 is optional in that case. An empty `Camera addresses: ()`
at startup is normal when following an ID on a subnet.

## Start at boot

Once the checks pass, enable the service and confirm the boot setting:

```sh
/etc/init.d/brinno enable
if /etc/init.d/brinno enabled; then
    echo "Start at boot: enabled"
else
    echo "Start at boot: disabled"
fi
```

`enable` is normally silent. It creates the `S96brinno` and `K10brinno`
links under `/etc/rc.d/`. You can also manage the service in LuCI under
**System → Startup**. At the next planned reboot, repeat the
[service checks](#check-the-service) and verify the storage mount.

## Daily commands

| Action | Command |
| --- | --- |
| Start now | `/etc/init.d/brinno start` |
| Stop now | `/etc/init.d/brinno stop` |
| Apply settings changes | `/etc/init.d/brinno restart` |
| Check the running process | `/etc/init.d/brinno status` |
| Follow the system log until Ctrl+C | `logread -f` |
| Disable future boot starts | `/etc/init.d/brinno disable` |

To return to foreground operation, stop the service, disable boot startup,
then run `sh run.sh serve` in the app directory. If an upgrade moves the
app, update the `local root=` line in `/etc/init.d/brinno` while stopped.
Check it with `sh -n /etc/init.d/brinno` and confirm the new path via `ubus`
after starting. Keep the [settings and archive together](SETUP.md#upgrade-and-rollback).

## Troubleshooting

- **`not running` or a changing PID:** Check the latest full traceback.
  `logread | grep -i brinno` can hide the final `OSError`. For a log entry
  tagged `sh[1234]`, use `logread | grep -F 'sh[1234]'` with the actual PID.
  The template waits 15 seconds before respawning a failed process and limits
  repeated short runs (`respawn 3600 15 4`). Fix the cause before restarting.
- **Address already in use:** Check `ps w | grep '[m]icropython'` and
  `netstat -lnt | grep ':8765 '`. A detached server can still answer
  `/health` while the new service fails to bind. Check the five
  [UDP ports](SETUP.md#camera-dns) too. Stop only the conflicting instance.
- **Address unavailable:** Use `ip -4 addr` to check that `HTTP_IP` and
  `UDP_IP` are assigned to the router. A late interface can delay startup.
- **Works manually but fails at boot:** Check the `local root=` path,
  mount and settings. If `run.sh` or `app/settings.py` is missing, the init
  script exits before registering an instance. Start it after the files are
  available. If leases arrive late, choose a trusted subnet or fixed source
  in [camera settings](SETUP.md#one-settings-file).
