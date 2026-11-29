# SPDX-License-Identifier: GPL-3.0-or-later
#
# Two programs on one screen. Windows lets several programs open the screen at the same time, so nothing stops this
# program, the ops minischerm in the browser and the Arcoloo kassa from writing to it together. That goes wrong as
# soon as one of them puts a theme on it: the screen restarts into its upload mode ("boot" top left, black), and the
# clock and values another program keeps sending every second break that upload -> the screen hangs in "boot".
#
# So this program writes nothing until it knows nobody else is uploading:
# - after a write failed while we were not uploading (the screen went away), and
# - for START_S when it starts (another program may be halfway an upload right now).
# Back and quiet long enough: a cable that was out for a moment, carry on. Gone again after it had been back for
# STAY_S, and back by itself within RESTART_S: it restarted twice, which is what a theme upload does (into its upload
# mode, and back with the new theme) -> another program put its own theme on it. Away longer than RESTART_S is a hand
# on the cable (pull it out, wait, plug it back in), not a restart.

import time

QUIET_S = 45.0    # a theme upload takes about 20 s: back this long without leaving again = nobody is uploading
START_S = 30.0    # at the start: long enough to see the end of an upload that is already under way
STAY_S = 2.0      # back at least this long and then gone again = a second restart, not the same one wobbling
RESTART_S = 5.0   # a restart is back by itself within this; a cable pulled by hand is (usually) out longer
LOOK_S = 0.2      # how often to look whether the screen is plugged in


class ForeignUpload(Exception):
    """The screen restarted twice without us: another program put its own theme on it."""


def wait_after_failure(present, quiet_s=QUIET_S, stay_s=STAY_S, restart_s=RESTART_S, look_s=LOOK_S,
                       sleep=time.sleep, clock=time.monotonic, assume_back=True):
    """Write nothing; look every look_s whether the screen is plugged in (present() -> bool).

    Returns when it has been there for quiet_s without going away. Raises ForeignUpload when it goes away after it
    had been back for stay_s and comes back by itself within restart_s. Windows can still list a screen for a moment
    after it was pulled out, so a screen that is gone again sooner than stay_s counts as the same restart.

    assume_back: a screen that is there at the first look may just have come back (in another program's upload
    mode, when our write failed on the old handle; or when we start halfway another program's upload). False when it
    cannot be a restart: it stayed there and a fresh handle still failed; it then counts as back only after it went
    away and returned."""
    there = present()
    quiet_since = clock() if there else None
    back_at = quiet_since if assume_back else None
    left_at = None  # it went away after being back stay_s: a restart if it is back within restart_s
    while True:
        if there and clock() - quiet_since >= quiet_s:
            return
        sleep(look_s)
        now_there, now = present(), clock()
        if now_there and not there:
            if left_at is not None and now - left_at <= restart_s:
                raise ForeignUpload()
            left_at = None
            back_at = quiet_since = now
        elif there and not now_there:
            left_at = now if back_at is not None and now - back_at >= stay_s else None
            back_at = quiet_since = None
        there = now_there
