#!/usr/bin/env python3
"""Independent fan safety watchdog for n174u-reactive.

If the daemon heartbeat is stale/missing, restore the configured fan channels
to BIOS auto (via restore_fans.sh). Runs from a systemd timer (15 s).
"""
import os
import subprocess
import sys
import time

HB_PATH = os.environ.get("N174U_HEARTBEAT", "/run/n174u-reactive/heartbeat")
STATE_PATH = "/run/n174u-reactive/watchdog.state"
RESTORE_SH = os.environ.get("N174U_RESTORE", "/opt/n174u-reactive/restore_fans.sh")
STALE_S = 20.0


def check_once(now=None, hb_path=None, state_path=None, restore_sh=None, stale_s=None):
    now = time.time() if now is None else now
    hb_path = hb_path or HB_PATH
    state_path = state_path or STATE_PATH
    restore_sh = restore_sh or RESTORE_SH
    stale_s = STALE_S if stale_s is None else stale_s

    try:
        age = now - os.path.getmtime(hb_path)
    except OSError:
        age = None
    fresh = age is not None and age <= stale_s

    prev = ""
    try:
        with open(state_path) as f:
            prev = f.read().strip()
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
    except OSError:
        pass

    if fresh:
        if prev == "stale":
            print("fan-watchdog: heartbeat recuperado (%.1fs)" % age, flush=True)
        try:
            with open(state_path, "w") as f:
                f.write("ok\n")
        except OSError:
            pass
        return 0

    if prev != "stale":
        print("fan-watchdog: heartbeat %s; restaurando fans a auto BIOS"
              % ("ausente" if age is None else "vencido (%.1fs)" % age), flush=True)
    try:
        r = subprocess.run(["sh", restore_sh], timeout=5, check=False)
        if r.returncode != 0:
            print("fan-watchdog: restore_fans.sh rc=%s" % r.returncode, flush=True)
    except Exception as e:
        print("fan-watchdog: error ejecutando restore: %s" % e, flush=True)
    try:
        with open(state_path, "w") as f:
            f.write("stale\n")
    except OSError:
        pass
    return 0


def main():
    return check_once()


if __name__ == "__main__":
    sys.exit(main())
