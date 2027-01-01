"""No test makes a real look: `prahari add` and `prahari preview` try the
watch's call, and an address in a test is not one to fetch."""

import pytest

from helpers import FakeCaller
from prahari import cli


@pytest.fixture(autouse=True)
def looks(monkeypatch):
    """What the terminal looks with; a test says what it answers."""
    caller = FakeCaller("Last 47")
    monkeypatch.setattr(cli, "_caller", lambda state: caller)
    return caller
