"""The host-side watch sends one sign-in link per code and says when FRIDAY is back."""

import pytest
from unittest.mock import AsyncMock

from src import auth_watch
from src.auth_watch import AuthWatch, extract_url, parse_state

URL = "https://view.awsapps.com/start/#/device?user_code=ABCD-EFGH"


def test_parse_state_reads_whoami_output():
    assert parse_state(0, "Logged in with Builder ID\nEmail: x@example.com") == "in"
    assert parse_state(1, "Not logged in") == "out"
    assert parse_state(0, "Not logged in") == "out"
    assert parse_state(1, "Error response from daemon: No such container: kiroclaw-agent") == "unknown"
    assert parse_state(124, "") == "unknown"


def test_extract_url_from_a_login_log():
    log = f"\nConfirm the following code in the browser\nCode: ABCD-EFGH\n\nOpen this URL: {URL}\n\x1b[?25l▰▱ Logging in..."
    assert extract_url(log) == URL
    assert extract_url("Logging in...") is None


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _watch(states, login_url=URL):
    sent = []

    async def send(chat_id, text):
        sent.append((chat_id, text))

    whoami = AsyncMock(side_effect=states)
    login = AsyncMock(return_value=login_url)
    clock = Clock()
    return AuthWatch(send, [72911340], whoami=whoami, login=login, clock=clock), sent, login, clock


@pytest.mark.asyncio
async def test_signed_in_sends_nothing():
    watch, sent, login, _ = _watch(["in", "in"])
    await watch.tick()
    await watch.tick()
    assert sent == []
    login.assert_not_called()


@pytest.mark.asyncio
async def test_unknown_state_does_nothing():
    watch, sent, login, _ = _watch(["unknown"])
    await watch.tick()
    assert sent == []
    login.assert_not_called()


@pytest.mark.asyncio
async def test_signed_out_sends_the_link_once_per_code():
    watch, sent, login, clock = _watch(["out", "out", "out"])
    await watch.tick()
    assert len(sent) == 1 and URL in sent[0][1] and sent[0][0] == 72911340
    clock.now += 300  # still inside the code's lifetime
    await watch.tick()
    assert len(sent) == 1
    clock.now += auth_watch.RESEND_AFTER  # code has lapsed, send a new one
    await watch.tick()
    assert len(sent) == 2
    assert login.await_count == 2


@pytest.mark.asyncio
async def test_says_when_signed_in_again_then_stays_quiet():
    watch, sent, _, _ = _watch(["out", "in", "in"])
    await watch.tick()
    await watch.tick()
    assert "signed in again" in sent[-1][1]
    count = len(sent)
    await watch.tick()
    assert len(sent) == count


@pytest.mark.asyncio
async def test_no_link_still_tells_the_owner_how_to_log_in():
    watch, sent, _, _ = _watch(["out"], login_url=None)
    await watch.tick()
    assert len(sent) == 1
    assert "kiro-cli login" in sent[0][1]


@pytest.mark.asyncio
async def test_loop_stays_off_without_a_private_chat(monkeypatch):
    monkeypatch.setattr(auth_watch, "ALLOWED_CHAT_IDS", {-1001234})
    send = AsyncMock()
    await auth_watch.auth_watch_loop(send)  # returns at once instead of looping
    send.assert_not_called()
