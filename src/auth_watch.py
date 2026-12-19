"""Host-side watch on FRIDAY's kiro-cli sign-in.

The container can only notice a signed-out kiro-cli when someone sends a message, and
only if it recognises kiro-cli's wording. This loop checks on a timer instead: it asks the
running container whether it is signed in, and when it is not, it starts the device login
and sends the link to the owner, then says so when the sign-in completes.

Output of kiro-cli whoami and the login log is only parsed here; tokens are never read.
"""

import asyncio
import logging
import os
import re
import time

from .config import ALLOWED_CHAT_IDS
from .runner import CONTAINER_NAME

log = logging.getLogger(__name__)

CHECK_INTERVAL = int(os.getenv("AUTH_CHECK_INTERVAL", "1800"))  # seconds between checks
FIRST_CHECK_DELAY = 60
# Device codes last about ten minutes. Send a fresh link only after this long, so a
# signed-out FRIDAY costs one message per code, not one per check.
RESEND_AFTER = int(os.getenv("AUTH_RESEND_AFTER", "540"))
KIRO_LICENSE = os.getenv("KIRO_LICENSE", "free")  # free = Builder ID, pro = Identity Center

_URL_RE = re.compile(r"https?://\S*awsapps\.com\S*")
_LOGIN_LOG = "/tmp/login.log"


async def _docker_exec(*args: str, timeout: int = 30) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "docker", "exec", CONTAINER_NAME, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, ""
    return proc.returncode, out.decode(errors="replace")


def parse_state(returncode: int, output: str) -> str:
    """'in', 'out' or 'unknown' from `kiro-cli whoami`."""
    low = output.lower()
    if "not logged in" in low:
        return "out"
    if returncode == 0 and "logged in" in low:
        return "in"
    return "unknown"  # container not running, docker down, timeout


def extract_url(log_text: str) -> str | None:
    match = _URL_RE.search(log_text.replace("\r", "\n"))
    return match.group(0).rstrip(".,)") if match else None


async def whoami_state() -> str:
    rc, out = await _docker_exec("kiro-cli", "whoami")
    return parse_state(rc, out)


async def start_login() -> str | None:
    """Start a device login inside the container and return its sign-in URL."""
    script = (
        f"rm -f {_LOGIN_LOG}; "
        f"timeout 900 kiro-cli login --license {KIRO_LICENSE} --use-device-flow > {_LOGIN_LOG} 2>&1"
    )
    proc = await asyncio.create_subprocess_exec(
        "docker", "exec", "-d", CONTAINER_NAME, "sh", "-c", script,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    for _ in range(10):
        await asyncio.sleep(2)
        _, text = await _docker_exec("cat", _LOGIN_LOG)
        url = extract_url(text)
        if url:
            return url
    return None


class AuthWatch:
    def __init__(self, send_fn, owner_chats, whoami=whoami_state, login=start_login, clock=time.monotonic):
        self._send = send_fn
        self._owners = list(owner_chats)
        self._whoami = whoami
        self._login = login
        self._clock = clock
        self._was_out = False
        self._last_link_at: float | None = None

    async def _tell(self, text: str):
        for chat_id in self._owners:
            await self._send(chat_id, text)

    async def tick(self):
        state = await self._whoami()
        if state == "unknown":
            return
        if state == "in":
            if self._was_out:
                self._was_out = False
                self._last_link_at = None
                await self._tell("✅ FRIDAY is signed in again.")
            return
        # state == "out"
        now = self._clock()
        self._was_out = True
        if self._last_link_at is not None and now - self._last_link_at < RESEND_AFTER:
            return
        url = await self._login()
        self._last_link_at = now
        if url:
            await self._tell(
                f"🔑 FRIDAY is signed out of Kiro. Open this link and approve it within ten minutes:\n\n{url}"
            )
        else:
            await self._tell(
                "🔑 FRIDAY is signed out of Kiro, and I could not get a sign-in link. "
                "Run on the server: docker exec -it kiroclaw-agent kiro-cli login --license free --use-device-flow"
            )

    async def run(self):
        await asyncio.sleep(FIRST_CHECK_DELAY)
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("auth watch check failed")
            await asyncio.sleep(CHECK_INTERVAL)


async def auth_watch_loop(send_fn):
    owners = sorted(c for c in ALLOWED_CHAT_IDS if c > 0)  # private chats only, not groups
    if not owners:
        log.warning("auth watch off: no private chat in ALLOWED_CHAT_IDS to send sign-in links to")
        return
    await AuthWatch(send_fn, owners).run()
