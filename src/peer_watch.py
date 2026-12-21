"""Host-side watch on JARVIS, FRIDAY's peer on the Mac.

FRIDAY cannot repair JARVIS and should not be given a way into the Mac. What it can do is notice
that JARVIS has gone quiet and tell the owner. The Mac's watchdog writes a heartbeat file here
(data/peers/jarvis.json: {"ts": <epoch>, "signed_in": true|false|null}) every 15 minutes. This
loop, plain code with no model, reads it and sends a Telegram message when:

- the heartbeat is older than PEER_STALE_AFTER (default 6 hours): the Mac is asleep, offline, or
  JARVIS's gateway is down. Nothing is sent between 23:00 and 07:00 Johannesburg time.
- the heartbeat says JARVIS has been signed out of Kiro for over 45 minutes. The Mac sends its own
  sign-in link first, so this is the backup for when that message did not arrive.

It stays quiet until it has seen a heartbeat once, says when JARVIS is back, and sends one message
per outage.
"""

import asyncio
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import ALLOWED_CHAT_IDS

log = logging.getLogger(__name__)

HEARTBEAT_FILE = Path(os.getenv(
    "PEER_HEARTBEAT_FILE", str(Path(__file__).resolve().parent.parent / "data" / "peers" / "jarvis.json")))
CHECK_INTERVAL = int(os.getenv("PEER_CHECK_INTERVAL", "1800"))
STALE_AFTER = int(os.getenv("PEER_STALE_AFTER", str(6 * 3600)))
SIGNED_OUT_AFTER = int(os.getenv("PEER_SIGNED_OUT_AFTER", str(45 * 60)))
QUIET_FROM, QUIET_TO = 23, 7
TZ = ZoneInfo("Africa/Johannesburg")


def read_heartbeat(path: Path = HEARTBEAT_FILE) -> dict | None:
    """The heartbeat dict, or None when the file is missing or unreadable."""
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data.get("ts"), (int, float)) else None
    except (OSError, ValueError, AttributeError):
        return None


def is_quiet(epoch: float) -> bool:
    hour = datetime.fromtimestamp(epoch, TZ).hour
    return hour >= QUIET_FROM or hour < QUIET_TO


def _hours(seconds: float) -> str:
    return f"{seconds / 3600:.1f}".rstrip("0").rstrip(".")


class PeerWatch:
    def __init__(self, send_fn, owner_chats, read=read_heartbeat, clock=time.time):
        self._send = send_fn
        self._owners = list(owner_chats)
        self._read = read
        self._clock = clock
        self._seen = False          # has a heartbeat ever been read
        self._stale_alerted = False
        self._signed_out_alerted = False
        self._signed_out_since: float | None = None

    async def _tell(self, text: str):
        for chat_id in self._owners:
            await self._send(chat_id, text)

    async def tick(self):
        beat = self._read()
        if beat is None:
            return  # no heartbeat file yet: the Mac has not started writing one
        self._seen = True
        now = self._clock()
        age = now - beat["ts"]
        quiet = is_quiet(now)

        if age > STALE_AFTER:
            if not self._stale_alerted and not quiet:
                self._stale_alerted = True
                await self._tell(
                    f"⚠️ No heartbeat from JARVIS for {_hours(age)} hours. The Mac may be asleep or offline. "
                    "If it should be awake, check Kiro Crew on the Mac. I can't reach it from here "
                    "and I wasn't given a way to."
                )
            return

        if self._stale_alerted:
            self._stale_alerted = False
            await self._tell("✅ JARVIS is sending heartbeats again.")

        if beat.get("signed_in") is False:
            if self._signed_out_since is None:
                self._signed_out_since = now
            if (now - self._signed_out_since > SIGNED_OUT_AFTER
                    and not self._signed_out_alerted and not quiet):
                self._signed_out_alerted = True
                await self._tell(
                    "🔑 JARVIS has been signed out of Kiro for a while. The Mac should have sent you a "
                    "sign-in link. If you did not get one, on the Mac run: "
                    "kiro-cli login --license free --use-device-flow"
                )
        else:
            self._signed_out_since = None
            if self._signed_out_alerted:
                self._signed_out_alerted = False
                await self._tell("✅ JARVIS is signed in to Kiro again.")

    async def run(self):
        await asyncio.sleep(120)
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("peer watch check failed")
            await asyncio.sleep(CHECK_INTERVAL)


async def peer_watch_loop(send_fn):
    owners = sorted(c for c in ALLOWED_CHAT_IDS if c > 0)  # private chats only, not groups
    if not owners:
        log.warning("peer watch off: no private chat in ALLOWED_CHAT_IDS to send alerts to")
        return
    await PeerWatch(send_fn, owners).run()
