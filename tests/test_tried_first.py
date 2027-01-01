"""A watch is tried once before it is kept.

The case: a fan watch was made with ``%26`` where its address needed
``&``. The preview couldn't try it (``web_fetch`` isn't read-only), it was
saved, failed three looks, paused itself, and the fan stayed on for
three weeks. So the bias here is NOTHING SAVED on a failed look -- and
nothing refused for a reason that isn't the recipe's.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from helpers import FakeCaller, make_clock
from prahari import cli, indriyas, mcp, watches
from prahari.http import Api, ApiError
from prahari.looking import Called
from prahari.store import Store, iso, now_utc

CHECK = {"tool": "web_fetch", "args": {"url": "https://x.example/?a=1%26b=2"}}
BROKEN = Called(ok=False, detail="HTTP 400 from https://x.example/?a=1%26b=2")
FAN = {"name": "Fan off", "asked": "turn it off below 45", "check": CHECK,
       "pick": {"number": ""}, "when": {"below": 45}, "every": "1h"}


def on(page: str) -> dict:
    """The same watch on another page: one call twice is a twin."""
    return {**FAN, "check": {"tool": "web_fetch", "args": {"url": f"https://{page}"}}}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "prahari.sqlite3")


def test_a_call_that_fails_makes_no_watch_and_says_why(store):
    caller = FakeCaller(BROKEN)
    with pytest.raises(watches.WatchError, match="not made.*HTTP 400 from .*%26b=2"):
        watches.create(store, caller=caller, **FAN)
    assert store.watches() == []
    # as every look will be: granted, or web_fetch could never be tried
    assert caller.calls == [(CHECK, True)]


def test_one_that_works_is_kept_and_untried_is_the_persons_word(store):
    watches.create(store, caller=FakeCaller("36"), **FAN)
    caller = FakeCaller(BROKEN)
    watches.create(store, caller=caller, untried=True, **on("down.example"))
    assert len(store.watches()) == 2 and caller.calls == []


def test_a_look_that_raises_is_a_failed_look(store):
    class Gone:
        def call(self, watch, *, granted=True):
            raise OSError("no such program")
    with pytest.raises(watches.WatchError, match="OSError: no such program"):
        watches.create(store, caller=Gone(), **FAN)
    assert store.watches() == []


def test_what_isnt_the_recipes_fault_is_not_refused(store):
    # the pick finds nothing YET; the phone is in use; its day hasn't come
    watches.create(store, caller=FakeCaller("no bus yet"), **FAN)
    notes: list[str] = []
    watches.create(store, caller=FakeCaller(Called(ok=False, busy=["the phone"])),
                   notes=notes, **on("phone.example"))
    assert notes == ["Not tried yet: the phone is in use"]
    later = FakeCaller(BROKEN)
    watches.create(store, caller=later, starts=iso(now_utc() + timedelta(days=2)),
                   **on("later.example"))
    assert later.calls == [] and len(store.watches()) == 3


def test_a_watch_that_makes_no_call_is_not_tried(store):
    caller = FakeCaller(BROKEN)
    indriyas.create(store, name="outside", check=CHECK, pick={"number": ""}, every="1h")
    watches.create(store, name="a", sense="outside", when={"below": 45}, caller=caller)
    watches.create(store, name="b", listen="whatsapp", when={"contains": "Mum"},
                   caller=caller)
    assert caller.calls == []


def test_the_agent_the_page_and_the_terminal_all_try_it(tmp_path, capsys, looks):
    store, clock = make_clock(tmp_path, FakeCaller(BROKEN))
    tools = mcp.Tools(store, tmp_path, FakeCaller(BROKEN), person="asha", agent="/a")
    with pytest.raises(mcp.ToolFailed, match="first look failed"):
        tools.call("create_watch", FAN)
    with pytest.raises((ApiError, watches.WatchError), match="first look failed"):
        Api(store, clock, tmp_path)._create(FAN)
    looks.say(BROKEN)
    add = ["--state", str(tmp_path), "add", "Fan off", "--check", "web_fetch", "--args",
           '{"url": "https://x.example"}', "--pick", "number", "--when", "below 45"]
    assert cli.main(add) != 0 and "first look failed" in capsys.readouterr().err
    assert store.watches() == []
    assert cli.main([*add, "--untried"]) == 0
    assert tools.call("create_watch", {**FAN, "untried": True}).startswith("Saved ")
    assert len(store.watches()) == 2
    clock.close()
