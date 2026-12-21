"""FRIDAY's side of the peer watch: tell the owner when JARVIS goes quiet, never poke the Mac."""

import json
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from src import peer_watch
from src.peer_watch import PeerWatch, TZ, is_quiet, read_heartbeat


def at(hour, day=21):
    """Epoch for a Johannesburg wall-clock time on 21 Dec 2026."""
    return datetime(2026, 12, day, hour, 0, tzinfo=TZ).timestamp()


class World:
    def __init__(self, now, beat):
        self.now, self.beat, self.sent = now, beat, []

    async def send(self, chat_id, text):
        self.sent.append(text)

    def watch(self):
        return PeerWatch(self.send, [72911340], read=lambda: self.beat, clock=lambda: self.now)


def test_quiet_hours_are_11pm_to_7am_johannesburg():
    assert is_quiet(at(23)) and is_quiet(at(3)) and is_quiet(at(6))
    assert not is_quiet(at(7)) and not is_quiet(at(14)) and not is_quiet(at(22))


def test_read_heartbeat(tmp_path):
    f = tmp_path / "jarvis.json"
    assert read_heartbeat(f) is None
    f.write_text("not json")
    assert read_heartbeat(f) is None
    f.write_text(json.dumps({"signed_in": True}))
    assert read_heartbeat(f) is None
    f.write_text(json.dumps({"ts": 100, "signed_in": True}))
    assert read_heartbeat(f)["ts"] == 100


@pytest.mark.asyncio
async def test_no_heartbeat_file_means_no_alert():
    w = World(at(14), None)
    await w.watch().tick()
    assert w.sent == []


@pytest.mark.asyncio
async def test_fresh_heartbeat_sends_nothing():
    w = World(at(14), {"ts": at(14) - 600, "signed_in": True})
    await w.watch().tick()
    assert w.sent == []


@pytest.mark.asyncio
async def test_stale_heartbeat_alerts_once_then_says_when_back():
    w = World(at(14), {"ts": at(14) - 7 * 3600, "signed_in": True})
    watch = w.watch()
    await watch.tick()
    assert len(w.sent) == 1 and "No heartbeat" in w.sent[0] and "7 hours" in w.sent[0]
    await watch.tick()
    assert len(w.sent) == 1                       # one message per outage
    w.beat = {"ts": w.now - 60, "signed_in": True}
    await watch.tick()
    assert len(w.sent) == 2 and "sending heartbeats again" in w.sent[1]
    await watch.tick()
    assert len(w.sent) == 2


@pytest.mark.asyncio
async def test_stale_heartbeat_waits_for_morning():
    w = World(at(2, day=22), {"ts": at(2, day=22) - 8 * 3600, "signed_in": True})
    watch = w.watch()
    await watch.tick()
    assert w.sent == []                            # 02:00, quiet
    w.now = at(8, day=22)
    w.beat = {"ts": at(8, day=22) - 14 * 3600, "signed_in": True}
    await watch.tick()
    assert len(w.sent) == 1                        # 08:00, still stale


@pytest.mark.asyncio
async def test_signed_out_alerts_only_after_the_mac_had_time_to_send_its_own_link():
    w = World(at(14), {"ts": at(14), "signed_in": False})
    watch = w.watch()
    await watch.tick()
    assert w.sent == []
    w.now += 30 * 60
    w.beat = {"ts": w.now, "signed_in": False}
    await watch.tick()
    assert w.sent == []
    w.now += 20 * 60                               # 50 minutes signed out
    w.beat = {"ts": w.now, "signed_in": False}
    await watch.tick()
    assert len(w.sent) == 1 and "kiro-cli login" in w.sent[0]
    await watch.tick()
    assert len(w.sent) == 1
    w.beat = {"ts": w.now, "signed_in": True}
    await watch.tick()
    assert len(w.sent) == 2 and "signed in to Kiro again" in w.sent[1]


@pytest.mark.asyncio
async def test_unknown_sign_in_state_is_not_an_outage():
    w = World(at(14), {"ts": at(14), "signed_in": None})
    watch = w.watch()
    w.now += 2 * 3600
    w.beat = {"ts": w.now, "signed_in": None}
    await watch.tick()
    assert w.sent == []


@pytest.mark.asyncio
async def test_loop_stays_off_without_a_private_chat(monkeypatch):
    monkeypatch.setattr(peer_watch, "ALLOWED_CHAT_IDS", {-1001234})
    send = AsyncMock()
    await peer_watch.peer_watch_loop(send)
    send.assert_not_called()
