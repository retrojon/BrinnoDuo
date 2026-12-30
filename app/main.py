"""OpenWrt launcher. Run via run.sh so disconnected clients cannot raise SIGPIPE."""
import gc
import os
import sys
import time
import config
import settings
import brinno_battery as base
import brinno_files as sd
import brinno_live as live
from dashboard import PAGES


def preflight(camera):
    print("MicroPython:", sys.implementation)
    print("HTTP: http://%s:%d/" % (config.HTTP_IP, config.HTTP_PORT))
    print("UDP:", config.UDP_IP or "unset", config.PORTS)
    print("Camera:", config.CAM.decode(), camera or "no matching lease / IP")
    if config.CAM == b"020000000001":
        print("Example CAMERA_ID: replace it in app/settings.py before serving.")
    for module, names in (
        (os, ("ilistdir", "statvfs", "rename")),
        (time, ("ticks_ms", "ticks_diff", "ticks_add", "gmtime")),
        (base.select, ("poll", "POLLIN", "POLLOUT")),
        (base.struct, ("unpack_from",)),
        (gc, ("mem_free", "mem_alloc")),
    ):
        for name in names:
            if not hasattr(module, name):
                raise RuntimeError("Missing module feature: " + name)
    for _, filename in PAGES.values():
        os.stat("ui/" + filename)
    s = os.statvfs(".")
    print("Install volume free MiB:", s[1] * s[4] // 1048576)
    gc.collect()
    buffers = [bytearray(config.FRAME_BYTES) for _ in range(2)]
    print("Live buffers:", len(buffers) * config.FRAME_BYTES,
          "bytes; heap remaining:", gc.mem_free())
    if gc.mem_free() < 256 * 1024:
        raise RuntimeError("Too little GC heap after frame allocation")
    print("Module and buffer checks passed. No sockets opened.")


def main(mode):
    camera = config.CAMERA_IP or config.lease()
    if config.WEB_PEER and not config.unicast(config.WEB_PEER):
        raise ValueError("WEB_PEER must be blank or one exact IPv4 address")
    if mode == "check":
        preflight(camera)
        if getattr(settings, "TG_ENABLED", False) is True:
            import bot
            bot.validate(settings)
            bot.tg.API(settings.TG_TOKEN)
            print("Telegram settings and native library OK. No requests sent.")
        return
    if mode not in ("serve", "preview"):
        raise ValueError("Expected check, preview or serve")
    if not config.valid_ip(config.HTTP_IP):
        raise ValueError("Set HTTP_IP to an assigned private management address")
    if mode == "preview":
        base.OBSERVE = True
        base.CAMERAS = ()
        base.PORTS = ()
    else:
        if not config.valid_ip(config.UDP_IP):
            raise ValueError("Set UDP_IP in app/settings.py to the router's local receiving address")
        if config.FOLLOW:
            if not config.valid_ip(config.FOLLOW + "1"):
                raise ValueError("Use a private IPv4 network such as 192.168.20.0/24")
            print("Following camera ID on", camera)
        elif not config.unicast(camera) or camera in (config.UDP_IP, config.HTTP_IP):
            raise ValueError("Set CAMERA_IP or provide the camera's DHCP lease")
        if (len(config.CAM) != 12 or config.CAM == b"020000000001" or
                any(c not in b"0123456789ABCDEF" for c in config.CAM)):
            raise ValueError("Set CAMERA_ID in app/settings.py to the camera MAC")
        base.CAMERAS = () if config.FOLLOW else (camera,)
    for path in (sd.ROOT, sd.ARCHIVE, sd.CACHE, base.OUT):
        config.mkdir(path)
    if hasattr(gc, "threshold"):
        gc.threshold(128 * 1024)
    gc.collect()
    live.run()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) == 2 else "check")
