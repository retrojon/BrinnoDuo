import os
from settings import HTTP_IP, UDP_IP, CAMERA_IP, CAMERA_ID, WEB_PEER
CAM = CAMERA_ID.replace(":", "").upper().encode()
FOLLOW = CAMERA_IP[:-4] if CAMERA_IP.endswith(".0/24") else ""
HTTP_PORT = 8765
PORTS = (2049, 2404, 2660, 2669, 39511)
ROOT = "data/"
RESERVE_MB = 64
FRAME_BYTES = 96 * 1024
SESSION_SECONDS = 60
MAX_KNOCKS = 0     # 0 preserves every knock; positive limits stop new saves.
MAX_CACHE = 250    # No automatic deletion. Set 0 to use only the free-space floor.


def unicast(ip):
    fields = ip.split(".")
    if len(fields) != 4 or any(not s.isdigit() or len(s) > 3 or
                               int(s) > 255 or str(int(s)) != s for s in fields):
        return False
    return 0 < int(fields[0]) < 224 and fields[0] != "127"


def valid_ip(ip):
    if not unicast(ip):
        return False
    fields = ip.split(".")
    return (fields[0] == "10" or fields[:2] == ["192", "168"] or
            (fields[0] == "172" and 16 <= int(fields[1]) <= 31))


def lease():
    try:
        os.stat("/tmp/dhcp.leases")
        with open("/tmp/dhcp.leases") as src:
            for line in src:
                f = line.split()
                if len(f) >= 3 and f[1].replace(":", "").upper() == CAM.decode():
                    if valid_ip(f[2]):
                        return f[2]
    except OSError:
        pass
    return ""


def free_mb():
    s = os.statvfs(ROOT)
    return s[1] * s[4] // 1048576


def can_store():
    try:
        return free_mb() >= RESERVE_MB + 12
    except OSError:
        return False


def mkdir(path):
    try:
        os.mkdir(path)
    except OSError:
        if os.stat(path)[0] & 0xf000 != 0x4000:
            raise
