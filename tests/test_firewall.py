"""The permission of Windows for the televisions."""

import os
import subprocess
import sys

import pytest

from facefinder import firewall


def test_the_no_that_was_said_goes_before_the_permission():
    order = firewall.write_order(r"C:\Users\Ana María\Facefinder.exe")
    assert order.index("delete rule") < order.index("add rule")
    assert order.count(r'program="C:\Users\Ana María\Facefinder.exe"') == 2
    assert "remoteip=localsubnet" in order


@pytest.mark.skipif(sys.platform == "win32", reason="there it can be given")
def test_only_windows_has_that_permission():
    assert not firewall.may_ask() and not firewall.allow()


@pytest.mark.skipif(
    sys.platform != "win32" or not os.environ.get("CI"), reason="it changes the firewall"
)
def test_windows_gives_the_permission_and_forgets_the_no():
    def rule(*order: str) -> subprocess.CompletedProcess:
        start = ["netsh", "advfirewall", "firewall"]
        return subprocess.run([*start, *order], capture_output=True, text=True, check=False)

    program = f"program={firewall._program()}"
    assert not rule("add", "rule", "name=no", "dir=in", "action=block", program).returncode
    try:
        assert firewall.may_ask()
        assert firewall.allow() and not firewall.may_ask()
        assert rule("show", "rule", "name=no").returncode  # it would win
    finally:
        rule("delete", "rule", "name=all", program)
