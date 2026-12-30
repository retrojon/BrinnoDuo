"""Private bot setup and command testing, with no camera or HTTP sockets."""
import gc
import sys
import time
import settings
import tg_api


def console():
    import config
    import brinno_battery as b
    import brinno_files as sd
    import brinno_live as live
    import bot
    if not settings.TG_COMMANDS:
        raise ValueError("Enable TG_COMMANDS for this test")
    # This mode never imports or drains the automatic notification queue.
    settings.TG_CAMERA_READS = False
    b.OBSERVE = True
    for folder in (config.ROOT, sd.ARCHIVE, sd.CACHE):
        config.mkdir(folder)
    state = live.Live()
    gc.threshold(128 * 1024)
    state.bot = bot.Bot(settings, console=True)
    print("Telegram only. Send /help in your private chat. Ctrl+C to finish.")
    try:
        while True:
            state.bot.tick(state, b.ticks())
            time.sleep_ms(200)
    finally:
        state.bot.close()


try:
    if sys.argv[1] == "pair":
        tg_api.pair(settings.TG_TOKEN)
    else:
        console()
except KeyboardInterrupt:
    print("Stopped.")
