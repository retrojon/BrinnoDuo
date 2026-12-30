# Copy to app/settings.py. Only this copy is read by the server.
HTTP_IP = "192.168.1.1"       # Router address on the trusted management LAN
UDP_IP = "192.168.20.1"       # Local address used in the four service DNS answers
CAMERA_ID = "02:00:00:00:00:01"  # Replace with the camera MAC before serving

# Pick one: trusted private .0/24 to follow the ID, exact source IP (including
# after NAT), or "" for a one-time MAC lookup in /tmp/dhcp.leases at startup.
CAMERA_IP = "192.168.20.0/24"

# HTTP has no login. This is in addition to the entire management /24.
WEB_PEER = ""                 # Optional exact trusted browser or WireGuard IP

# Optional Telegram. Edit only your private app/settings.py, mode 600.
TG_ENABLED = False
TG_TOKEN = ""                 # Dedicated bot token from BotFather
TG_USER = 0                   # Numeric user AND private chat ID; sh run.sh pair
TG_NAME = "Front door"
TG_COMMANDS = True            # False: send knock photos only
TG_CAMERA_READS = False       # Allow /refresh at most once per minute
TG_LINK = ""                  # Optional trusted dashboard URL shared with Telegram
