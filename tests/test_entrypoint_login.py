"""The container must start a device login when kiro-cli says it is signed out.

kiro-cli 3.x prints a different message from 1.x. The old check missed it, so no
sign-in link was ever sent (FRIDAY was signed out from 12 to 19 Dec 2026).
"""

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

_spec = importlib.util.spec_from_file_location(
    "entrypoint", Path(__file__).parent.parent / "container" / "entrypoint.py")
entrypoint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(entrypoint)

KIRO_3_SIGNED_OUT = "Not logged in. Set the KIRO_API_KEY environment variable or run `kiro-cli login` first."


def test_kiro_3_signed_out_message_is_detected():
    assert entrypoint._needs_login(KIRO_3_SIGNED_OUT)


def test_kiro_1_messages_are_still_detected():
    assert entrypoint._needs_login("error: Failed to open browser")
    assert entrypoint._needs_login("try kiro-cli login --use-device-flow")


def test_ordinary_replies_do_not_start_a_login():
    assert not entrypoint._needs_login("Nothing sent to Boss for the 19:40 driveway movement.")
    assert not entrypoint._needs_login("The housekeeper is not logged in to the app.")
    assert not entrypoint._needs_login("You can run kiro-cli login on the Mac if you like.")


def test_device_login_passes_a_license_and_sends_the_link(monkeypatch):
    proc = MagicMock()
    proc.stdout = iter([
        "Confirm the following code in the browser\n",
        "Open this URL: https://view.awsapps.com/start/#/device?user_code=ABCD-EFGH\n",
    ])
    proc.wait.return_value = 0
    proc.returncode = 0
    sent = []
    monkeypatch.delenv("KIRO_LICENSE", raising=False)
    with patch.object(entrypoint.subprocess, "Popen", return_value=proc) as popen, \
         patch.object(entrypoint, "_send_auth_ipc", side_effect=sent.append):
        entrypoint._do_device_flow_login()
    cmd = popen.call_args.args[0]
    assert cmd[:2] == ["kiro-cli", "login"]
    assert cmd[cmd.index("--license") + 1] == "free"
    assert "--use-device-flow" in cmd
    assert any("user_code=ABCD-EFGH" in text for text in sent)
