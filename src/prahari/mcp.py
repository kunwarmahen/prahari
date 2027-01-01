"""The tools an agent uses to offer "I'll tell you when that happens".

    prahari mcp --for mahen [--agent DIR|NAME] [--runner direct|dvara]

An MCP server on stdin/stdout -- newline-delimited JSON-RPC, by hand,
like Samay's -- with fifteen tools, ten for watches and five for
indriyas (shared readings):

    preview_watch     read    try a recipe once; what it sees, in words
    list_watches      read    this person's watches
    watch_looks       read    what one of them saw lately
    inlet_address     read    where this person's phone or webhook sends, and
                              their own key
    create_watch      write   save one
    update_watch      write   mend one: its check, pick, test, how often, then
    pause_watch       write
    resume_watch      write
    allow_for_watch   write   let its then-turn use a tool without asking
    delete_watch      write
    list_indriyas     read    the readings this person may use, with their
                              values and how old each is
    read_indriya      read    one reading now, and its recent history
    create_indriya    write   keep a reading up to date (one call, a pick, how
                              often), for any number of watches to sense
    indriya_templates read    readings ready to install, with blanks (Prahari's
                              own, and a marketplace's)
    install_indriya_template
                      write   one, its blanks filled: the person's own indriya
    update_indriya    write   mend one: its call, pick, how often, who sees it
    delete_indriya    write   (refused while a watch senses it)

A READING BEFORE A CALL. An agent asked "how cold is it outside?" that
finds a fresh indriya answers from it, with no call out at all; and a
watch on the same number as an indriya SENSES it (``sense``) instead of
looking again.

THE AGENT WRITES THE RECIPE; THE PERSON ACCEPTS IT. The reads say
``readOnlyHint: true`` and the rest do not, so a harness that honours the
hint (Yantra does) puts every create and change in front of the person.
``preview_watch`` comes first: it LOOKS ONCE, with a tool that only
reads (nothing is granted before the yes), and answers with the start of
what the tool said, what the pick found in it, and the sentence the
person will be asked to accept. A model whose pick finds nothing sees
why, and writes a better one, before anybody is asked anything.

A BROKEN WATCH IS MENDED, NOT REMADE. When a site moves its price, the
watch pauses and says so; the agent previews a new pick against today's
page and calls ``update_watch``. The watch keeps its id, its history and
its person.

ONE PERSON PER SERVER. ``--for`` is the harness's; every tool sees and
changes only that person's watches, and the model has no argument with
which to name anyone else. ``--agent`` and ``--runner`` are the
harness's too: a watch made while talking to your mail agent looks with,
and wakes, your mail agent. So is ``--zone``, the person's own clock: a
start or end given with no offset is on it, and every day and time the
watch says, now and in the messages it sends later, is said on it.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from prahari import __version__, indriyas, templates, watches
from prahari.status import serving
from prahari.store import Store

VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

_CHECK = {"type": "object", "description": (
    "One call of a tool you have that READS, exactly as you would call it: "
    '{"tool": "mcp__gmail__search_threads", "args": {"account": "personal", '
    '"query": "from:bank@example.com newer_than:1d"}}. Use the exact tool name. '
    "Prahari repeats this call with no model; put everything that narrows it "
    "(the sender, the address) in the args.")}
_PICK = {"type": "object", "description": (
    'What to take out of the tool\'s answer, ONE of: {"number": ""} the first '
    'number, or {"number": "\\\\$([\\\\d.,]+)"} the one a pattern finds (group 1); '
    '{"text": "REGEX"}; {"json": "a.b[0].c"}; {"items": "thread (\\\\w+)"} every '
    'match an item, group 1 its key; {"items_json": "messages[*]", "key": "id"}; '
    '{"see": "Is there a package at the front door? Answer yes or no."} for a check '
    "that answers with a PICTURE (a camera's camera_snapshot): a model that can see is "
    'asked the question and its one-line answer is the value (then a when like '
    '{"contains": "yes"}); '
    "{} the whole answer. Call preview_watch to see the answer you are picking from.")}
_WHEN = {"type": "object", "description": (
    'When it matters, ONE of: {"below": 50} {"above": 50} {"at_most": N} '
    '{"at_least": N} (numbers; fires when it becomes true, once until it is false '
    'again); {"contains": "text"} {"lacks": "text"} {"equals": X} {"matches": '
    '"REGEX"}; {"changed": true}; {"new": true} (items not seen before); {"any": '
    'true}; {"ask": "a yes/no question"} (a model is asked only about what changed '
    "or is new). A number against a line is never an ask: a test needs no model. A "
    "number watched from both sides (heat below 60, cool above 70) is TWO watches on "
    "the same check, one line each, each with its own then.")}
_EVERY = {"type": "string", "description": (
    'How often to look: "30m", "3h", "1d" (5 minutes at the least, 7 days at '
    "most). Match how fast the thing changes: mail 15m-1h, a price 1h-6h, a page "
    "a day.")}
_WAKE = {"type": "string", "description": (
    "For mail pushed to Prahari: the word at the inlet that makes this watch look AT "
    "ONCE, as well as every `every` -- a mailbox's name (the person keeps one with "
    "`prahari mailbox add`), or the word Gmail's push knocks on. Leave out otherwise.")}
_RENEW = {"type": "object", "description": (
    "With wake, for Gmail's push: the call that keeps Gmail knocking, made now and "
    'once a day: {"tool": "mcp__gmail__watch_mailbox", "args": {"account": '
    '"personal", "topic": "projects/<project>/topics/<name>"}}. Only when the person '
    "has set up that topic.")}

_ROUTINE = {"type": "string", "description": (
    "Instead of then: the name of one of the person's routines (Vidhi's "
    "list_routines) to start when it fires, as them, with what it saw as the "
    "routine's input found. The routine tells the person itself.")}
_ROUTINE_INPUTS = {"type": "object", "description": (
    "With routine: this watch's own values for the routine's blanks "
    "({\"city\": \"Cary\"}), over the ones it was installed with -- one routine, "
    "two watches, two cities. found is filled by the watch itself.")}
_STARTS = {"type": "string", "description": (
    "When it starts looking, if not now: ISO 8601 with the person's offset "
    "(\"2026-10-31T07:00-04:00\"). \"Keep an eye on my flight tomorrow\" starts "
    "tomorrow morning.")}
_ENDS = {"type": "string", "description": (
    "When it ends by itself, if the thing has a day after which it no longer "
    "matters: ISO 8601 with the person's offset. A fare for Saturday's flight ends "
    "after Saturday. It stops looking and tells the person; nobody is asked.")}
_STOP = {"type": "object", "description": (
    "Ends it once what it sees passes this test, same form as when: "
    "{\"contains\": \"Landed\"} for a flight's status. Leave out otherwise.")}
_ASKED = {"type": "string", "description": (
    "The person's own message that asked for this watch, COPIED WORD FOR WORD, "
    "never reworded or tidied (\"tell me if it goes under 200 thousand dollars\" "
    "stays exactly that -- not \"notify me when Bitcoin falls below $200,000\"). "
    "The message where they asked, not their yes. Shown first wherever the watch "
    "is, and in every message it sends, as \"You asked: ...\" -- so words they "
    "never said read as a lie.")}
_THING = {"type": "string", "description": (
    "What the pick takes, in a few words: \"the fare\", \"the temperature\", "
    "\"BTC's price\". Messages say \"the fare is now 58\" instead of \"the "
    "number\".")}

_SENSE = {"type": "string", "description": (
    "The name of an indriya (a shared reading, from list_indriyas) to decide on, "
    "INSTEAD of a check: the watch looks at nothing itself and is judged on each of "
    "the indriya's readings. Give no check and no every with it; the pick defaults "
    "to the indriya's own.")}
_INDRIYA_NAME = {"type": "string", "description": (
    "One short lowercase word, letters, digits and dashes: outside-temp, btc-price")}

TOOLS: list[dict] = [
    {"name": "preview_watch",
     "description": (
         "Try a watch ONCE before making it: looks with the check (only a tool that "
         "reads can be tried before the person agrees), applies the pick, and says "
         "what it sees now, with the start of the tool's answer so you can fix the "
         "pick. Call this first, then tell the person the sentence and what it sees; "
         "create the watch only if they say yes. For a watch that listens at the "
         "inlet, give a sample event instead of a check."),
     "inputSchema": {"type": "object", "properties": {
         "check": _CHECK, "pick": _PICK, "when": _WHEN, "every": _EVERY, "thing": _THING,
         "asked": _ASKED, "starts": _STARTS, "ends": _ENDS, "stop": _STOP,
         "listen": {"type": "string", "description": "for an inlet watch instead "
                    "of a check: the one word a sender posts to (whatsapp)"},
         "sense": _SENSE,
         "wake": _WAKE,
         "sample": {"type": "object", "description": "an event like the sender's, "
                    "to try an inlet watch on"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "list_watches",
     "description": "The person's watches: what each looks at, when it tells them, "
                    "and how its last look went.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
    {"name": "inlet_address",
     "description": (
         "Where something that can tell Prahari itself -- the person's Android phone "
         "(MacroDroid, Tasker), Home Assistant, a webhook -- sends, with THIS person's "
         "own key: knocks with it reach only their watches. Give it to the person to "
         "put in that app; the key can only knock, never read."),
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
    {"name": "watch_looks",
     "description": "What one watch saw on its recent looks, newest first.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 50}},
         "required": ["id"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "create_watch",
     "description": (
         "Save a watch, after the person agreed to what preview_watch said. "
         "`then`: what you are asked when it fires, with NOBODY watching -- a complete "
         "instruction to yourself; leave it out to just tell the person what was "
         "seen (no model is used at all then). allow_tools: tools that `then` needs "
         "to run without asking; anything that changes something fixed to its "
         "arguments, as tool(key=value)."),
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string", "description": "a few words the person will "
                  "know it by -- what is watched and the line: \"ALAB under $50\", "
                  "never the tool's name"},
         "asked": _ASKED, "thing": _THING,
         "starts": _STARTS, "ends": _ENDS, "stop": _STOP,
         "check": _CHECK, "pick": _PICK, "when": _WHEN, "every": _EVERY,
         "listen": {"type": "string"}, "sense": _SENSE,
         "look_itself": {"type": "boolean", "description": (
             "true only when the person wants this watch to make its own call even "
             "though an indriya already makes it (by default it senses that one)")},
         "untried": {"type": "boolean", "description": (
             "a watch is made only when its first look works. true only when the "
             "person wants it anyway because the site or phone is down for now; "
             "never to get past a wrong address")},
         "wake": _WAKE, "renew": _RENEW,
         "then": {"type": "string"}, "routine": _ROUTINE,
         "routine_inputs": _ROUTINE_INPUTS,
         "allow_tools": {"type": "array", "items": {"type": "string"}},
         "max_per_day": {"type": "integer", "minimum": 1, "maximum": 200,
                         "description": "the most times it may fire in a day "
                         "(default 10)"}},
         "required": ["name", "asked", "when"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "update_watch",
     "description": (
         "Mend one of the person's watches -- most often after it paused because its "
         "pick found nothing (a site changed): preview a new pick first. Changing the "
         "check, pick, when or every starts its memory over (the next look learns). "
         "When the person says to keep a watch that ended or asked whether it's still "
         "wanted, give keep: true (and a new ends, if they say one). A new line (70 "
         "to 80) goes with its words: give carry_words: true, or the new name, asked "
         "and thing yourself, so the watch never says the old line."),
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string"}, "name": {"type": "string"},
         "asked": _ASKED, "thing": _THING,
         "starts": _STARTS, "ends": _ENDS, "stop": _STOP,
         "keep": {"type": "boolean", "description": (
             "true when the person says to keep it: an ended watch looks again, and "
             "one with no end stops asking whether it's wanted for 30 days")},
         "check": _CHECK, "pick": _PICK, "when": _WHEN, "every": _EVERY,
         "wake": _WAKE, "renew": _RENEW,
         "sense": {"type": "string", "description": (
             "move a watch that makes its own call onto this indriya (its name): it "
             "stops calling and decides on each reading. Give it alone (a new name "
             "may go with it); what it remembered is kept when the indriya makes "
             "the same call")},
         "look_itself": {"type": "boolean", "description": (
             "true to move a watch that senses an indriya back to making that call "
             "itself (only for the person's own indriya; what it remembered is kept, "
             "and the indriya slows back down if this watch was its fastest need). "
             "Give it alone")},
         "carry_words": {"type": "boolean", "description": (
             "with a new when or pick: its new number also goes into the name, asked "
             "and thing wherever they said the old one")},
         "then": {"type": "string"}, "routine": _ROUTINE,
         "routine_inputs": _ROUTINE_INPUTS,
         "max_per_day": {"type": "integer", "minimum": 1, "maximum": 200}},
         "required": ["id"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "pause_watch",
     "description": "Stop a watch looking, keeping it to resume later.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                     "required": ["id"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "resume_watch",
     "description": "Start a paused watch again; it looks soon.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                     "required": ["id"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "allow_for_watch",
     "description": "Let a watch's then-turn use more tools without asking, from its "
                    "next fire -- when one was refused and the person says to allow it.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "string"},
         "allow_tools": {"type": "array", "items": {"type": "string"}}},
         "required": ["id", "allow_tools"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "delete_watch",
     "description": "Remove a watch, its looks and what it remembered, for good.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}},
                     "required": ["id"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": True}},
    {"name": "list_indriyas",
     "description": (
         "The shared readings (indriyas) this person may use -- their own and the "
         "house's -- each with its value now and how old it is. When a fresh one "
         "answers what the person asked (\"how cold is it outside?\"), answer from it "
         "instead of calling the tool again. A watch on the same number senses it."),
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
    {"name": "read_indriya",
     "description": (
         "One indriya's value now, how old it is, and its recent readings. When the "
         "kept value is too old for the question, give max_age: it is read again "
         "first (the call the person already said yes to; not within 5 minutes, or "
         "the site's floor, of the last reading)."),
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string", "description": "its name (or id)"},
         "max_age": {"type": "string", "description": (
             "how old is too old for this question: 5m, 1h, or 0 for as fresh as "
             "allowed")},
         "limit": {"type": "integer", "minimum": 1, "maximum": 50,
                   "description": "how many past readings (default 5)"}},
         "required": ["name"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "create_indriya",
     "description": (
         "Keep a reading up to date: one call of a tool that READS, a pick, how often. "
         "Use it when the same number is wanted by more than one watch, or the person "
         "asks for it often. Try the check and pick with preview_watch first, tell "
         "the person what it sees, and create only if they say yes. Then make watches "
         "with sense: NAME instead of a check. share: house lets everyone in the "
         "house read its value (never call as this person); ask before choosing it."),
     "inputSchema": {"type": "object", "properties": {
         "name": _INDRIYA_NAME, "thing": _THING, "check": _CHECK, "pick": _PICK,
         "every": {"type": "string", "description": "how often it reads: 15m (default), "
                   "1h"},
         "share": {"type": "string", "enum": ["mine", "house"]},
         "from_watch": {"type": "string", "description": (
             "instead of check and pick: a watch's id, whose call, pick and how often "
             "it takes")},
         "move": {"type": "boolean", "description": (
             "with from_watch: move every watch of the person's on that same call onto "
             "it -- only when they said so")},
         "pushed": {"type": "boolean", "description": (
             "true when something sends the value itself (a Home Assistant sensor, a "
             "script): no check; every is how often a value is expected at least. "
             "The answer has the address and key to give the person")}},
         "required": ["name"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "indriya_templates",
     "description": (
         "Readings ready to install, each with blanks to fill (the outside temperature "
         "for a latitude and longitude, a coin's price): the ones that come with "
         "Prahari, and with market: true the reviewed ones the marketplace lists. "
         "Prefer one of these to writing a check by hand."),
     "inputSchema": {"type": "object", "properties": {
         "market": {"type": "boolean"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "install_indriya_template",
     "description": (
         "Make the person an indriya from a template, its blanks filled. Say first, in "
         "words, what it will call and how often (indriya_templates shows it), and "
         "install only on their yes. from_market: fetched from the marketplace, and "
         "refused unless a reviewer the person trusts signed it."),
     "inputSchema": {"type": "object", "properties": {
         "template": {"type": "string"},
         "inputs": {"type": "object", "description": "its blanks: {\"latitude\": 35.79}"},
         "name": _INDRIYA_NAME, "every": {"type": "string"},
         "share": {"type": "string", "enum": ["mine", "house"]},
         "from_market": {"type": "boolean"}},
         "required": ["template"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "update_indriya",
     "description": (
         "Mend one of the person's indriyas -- most often after it paused because its "
         "pick found nothing: preview a new pick first. A new check or pick starts the "
         "watches that sense it over."),
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string"}, "thing": _THING, "check": _CHECK, "pick": _PICK,
         "every": {"type": "string"},
         "share": {"type": "string", "enum": ["mine", "house"]}},
         "required": ["name"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
    {"name": "delete_indriya",
     "description": "Remove an indriya and its readings, for good. Refused while a "
                    "watch senses it: remove those watches first.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}},
                     "required": ["name"]},
     "annotations": {"readOnlyHint": False, "destructiveHint": True}},
]


class ToolFailed(Exception):
    """A call the model can read about and fix."""


class Tools:
    def __init__(self, store: Store, state: Path, caller, *, person: str,
                 agent: str = "", runner: str | None = None, dvara=None,
                 home: set[str] | None = None, zone: str = "") -> None:
        self.store = store
        #: The person's own time zone; "" for this computer's.
        self.zone = zone
        #: The names this computer's own person goes by (their key is the
        #: one kept in the state folder).
        self.home = set(home or {watches.LOCAL_OWNER})
        self.state = state
        self.caller = caller
        self.person = person
        self.agent = agent
        self.dvara = dvara
        if runner is None:
            runner = ("dvara" if dvara is not None and person != watches.LOCAL_OWNER
                      else "direct")
        self.runner = runner

    def call(self, name: str, args: dict) -> str:
        handler: Callable[[dict], str] | None = getattr(self, f"_{name}", None)
        if handler is None or name not in {t["name"] for t in TOOLS}:
            raise ToolFailed(f"no tool {name!r}")
        try:
            return handler(args)
        except watches.WatchError as exc:
            raise ToolFailed(str(exc)) from None

    def _preview_watch(self, args: dict) -> str:
        said = watches.preview(self.caller, check=args.get("check"),
                               listen=str(args.get("listen") or ""),
                               pick=args.get("pick"), when=args.get("when"),
                               every=str(args.get("every") or ""),
                               sample=args.get("sample"), agent=self.agent,
                               runner=self.runner, owner=self.person,
                               wake=str(args.get("wake") or ""), renew=args.get("renew"),
                               thing=str(args.get("thing") or ""),
                               starts=args.get("starts"), ends=args.get("ends"),
                               stop=args.get("stop"), store=self.store, zone=self.zone,
                               sense=str(args.get("sense") or ""), home=self.home)
        lines = [f"The watch, in words: {said['sentence']}.", said.get("said", "")]
        if said.get("reader"):
            # its own line, after what it sees: tell the person both
            lines.append(f"Reading already kept: {said['reader']} (look_itself: true "
                         "makes it call on its own instead.)")
        asked = str(args.get("asked") or "").strip()
        if asked:
            # read back to the person before their yes: a reworded one is
            # caught here, not in the first message the watch sends
            lines.append(f'Its messages will begin: You asked: "{asked}" -- tell the '
                         "person that too; those must be their own words.")
        if said.get("items"):
            lines += ["Items it sees now (first few):", *[f"  {i}" for i in said["items"]]]
        if said.get("result") and not said.get("found", True):
            lines += ["The tool's answer it picked from:", said["result"]]
        return "\n".join(line for line in lines if line)

    def _list_watches(self, args: dict) -> str:
        mine = self.store.watches(owner=self.person)
        if not mine:
            return "No watches yet."
        lines = []
        for watch in mine:
            card = watches.card(watch, self.store)
            last = card["last_look"]
            lines.append(
                f"{watch.id} [{watch.state}] {watch.name}"
                + (f" (asked: \"{watch.asked}\")" if watch.asked else "")
                + f": {card['sentence']}. "
                f"{card['does']}.\n"
                + (f"  paused: {watch.paused_because}\n" if watch.paused_because else "")
                + (f"  last look: {last['outcome']} {last['value']}".rstrip()
                   if last else "  not looked yet"))
        return "\n".join(lines)

    def _addresses(self) -> tuple[str, str, str, dict]:
        """This person's inlet: here, from anywhere (or ""), their key."""
        from prahari.http import inlet_token, public_inlet

        served = serving(self.state) or {}
        url = served.get("url") or "http://<this computer>:8782/"
        public = served.get("inlet_public") or public_inlet()
        key = (inlet_token(self.state) if self.person in self.home
               else self.store.inlet_key(self.person))
        return url, public, key, served

    def _inlet_address(self, args: dict) -> str:
        url, public, key, served = self._addresses()
        lines = [f"POST {url}inlet/WORD?key={key}   (at home, on the house's network)"]
        if public:
            lines.append(f"POST {public}inlet/WORD?key={key}   (from anywhere)")
        lines += ["WORD is one lowercase word the watch listens for (whatsapp); the body "
                  "is a small JSON object, e.g. MacroDroid's {\"title\": "
                  "\"[notification_title]\", \"text\": \"[notification]\"}.",
                  "The key is this person's alone and can only knock: what is sent "
                  "reaches only their watches."]
        if not served:
            lines.append("Prahari is not running on this machine: nothing is heard until "
                         "it is.")
        return "\n".join(lines)

    def _watch_looks(self, args: dict) -> str:
        watch = self._mine(args)
        limit = max(1, min(int(args.get("limit") or 5), 50))
        looks = self.store.looks(watch.id, limit=limit)
        if not looks:
            return f"{watch.id} has not looked yet."
        return "\n".join(
            f"{look.started_at} {look.outcome}"
            + (f" {look.value}" if look.value else "")
            + (f" -- why: {look.why}" if look.why else "")
            + (f" -- {look.detail}" if look.detail and look.detail != look.why else "")
            + (f"\n  found: {'; '.join(look.found[:3])}" if look.found else "")
            for look in looks)

    def _create_watch(self, args: dict) -> str:
        allow = args.get("allow_tools") or []
        if not isinstance(allow, list):
            raise ToolFailed("allow_tools is a list of tool names")
        # A WATCH AN AGENT MAKES SAYS WHAT IT IS FOR. The person was not
        # watching it being written, and later has only these to go by.
        missing = [k for k in ("name", "asked") if not str(args.get(k) or "").strip()]
        if missing:
            raise ToolFailed(
                f"give {' and '.join(missing)}: name is a few words the person will know "
                "it by (\"Phoenix nonstop under $571\"), never the tool's name; asked is "
                "what the person asked for, in their own words")
        made = watches.create(
            self.store, name=str(args.get("name") or ""), check=args.get("check"),
            asked=str(args.get("asked") or ""), thing=str(args.get("thing") or ""),
            starts=args.get("starts"), ends=args.get("ends"), stop=args.get("stop"),
            zone=self.zone, listen=str(args.get("listen") or ""), pick=args.get("pick"),
            sense=str(args.get("sense") or ""), home=self.home,
            when=args.get("when"), every=str(args.get("every") or ""),
            wake=str(args.get("wake") or ""), renew=args.get("renew"),
            then=str(args.get("then") or ""), routine=str(args.get("routine") or ""),
            routine_inputs=args.get("routine_inputs") or None,
            owner=self.person, runner=self.runner,
            agent=self.agent, allow_tools=[str(g) for g in allow],
            max_per_day=int(args.get("max_per_day") or watches.DEFAULT_MAX_PER_DAY),
            created_via="agent", dvara=self.dvara if self.runner == "dvara" else None,
            look_itself=bool(args.get("look_itself")), notes=(notes := []),
            caller=self.caller, untried=args.get("untried") is True)
        said = f"Saved {made.id}: {made.name} -- {watches.sentence(made, self.store)}."
        if notes:
            said += " " + ". ".join(notes) + ". Tell the person."
        if serving(self.state) is None:
            said += (" Note: Prahari is not running on this machine, so it will not "
                     "look until `prahari serve` is started -- tell the person.")
        return said

    def _update_watch(self, args: dict) -> str:
        changes = {k: args[k] for k in ("name", "asked", "thing", "check", "pick", "when",
                                        "every", "then", "max_per_day", "wake", "renew",
                                        "starts", "ends", "stop", "keep", "sense",
                                        "routine", "routine_inputs", "look_itself",
                                        "carry_words")
                   if k in args}
        if changes.get("sense") or changes.get("look_itself"):
            changes["home"] = self.home
        notes: list[str] = []
        watch = watches.update(self.store, self._mine(args).id, owner=self.person,
                               notes=notes, **changes)
        return (f"Updated {watch.id}: {watch.name} -- {watches.sentence(watch, self.store)}."
                + "".join(f" {line}." for line in notes))

    def _pause_watch(self, args: dict) -> str:
        return f"Paused {watches.pause(self.store, self._mine(args).id).id}."

    def _resume_watch(self, args: dict) -> str:
        watch = watches.resume(self.store, self._mine(args).id)
        return f"Resumed {watch.id}: {watches.sentence(watch, self.store)}."

    def _allow_for_watch(self, args: dict) -> str:
        allow = args.get("allow_tools") or []
        if not isinstance(allow, list):
            raise ToolFailed("allow_tools is a list of tool names")
        watch = watches.allow(self.store, self._mine(args).id, [str(g) for g in allow])
        return f"{watch.id} may now use without asking: {', '.join(watch.allow_tools)}."

    def _delete_watch(self, args: dict) -> str:
        notes: list[str] = []
        watch = watches.remove(self.store, self._mine(args).id, notes=notes)
        return f"Deleted {watch.id} ({watch.name})." + "".join(f" {n}." for n in notes)

    # -- indriyas ----------------------------------------------------------

    def _list_indriyas(self, args: dict) -> str:
        found = indriyas.visible(self.store, self.person, self.home)
        if not found:
            return ("No indriyas yet. When a number is wanted by more than one watch, or "
                    "asked for often, offer one (create_indriya).")
        lines = []
        for indriya in found:
            whose = "" if indriya.owner in self._names() else f" ({indriya.owner}'s)"
            lines.append(f"{indriyas.reading_line(indriya)}{whose} -- "
                         f"{indriyas.sentence(indriya)}")
        return "\n".join(lines)

    def _indriya_templates(self, args: dict) -> str:
        lines = []
        for template in templates.bundled():
            card = template.card()
            fill = ", ".join(i["name"] + (f" (default {i['default']})" if "default" in i
                                          else "") for i in card["inputs"])
            lines.append(f"{template.name}: {template.title} -- "
                         f"{'' if template.pushed else 'calls '}{card['calls']}"
                         + (f"; fill: {fill}" if fill else ""))
        if args.get("market"):
            for item in templates.market():
                lines.append(f"{item['name']}: {item['title']} (marketplace, reviewed by "
                             f"{item.get('reviewer')}; from_market: true)")
        return "\n".join(lines) or "No templates."

    def _install_indriya_template(self, args: dict) -> str:
        name = str(args.get("template") or "")
        template = templates.fetch(name) if args.get("from_market") else templates.find(name)
        given = args.get("inputs") or {}
        if not isinstance(given, dict):
            raise ToolFailed("inputs is an object of the template's blanks")
        made = templates.install(
            self.store, template, given, name=str(args.get("name") or ""),
            every=str(args.get("every") or ""), share=str(args.get("share") or ""),
            owner=self.person, runner=self.runner, agent=self.agent,
            dvara=self.dvara if self.runner == "dvara" else None, created_via="agent")
        said = (f"Saved indriya {made.name} from the template {template.name}"
                + (f", signed by {template.signed_by}" if template.signed_by else "")
                + f": {indriyas.sentence(made)}. Watches decide on it with sense: "
                f"\"{made.name}\".")
        if made.pushed:
            url, public, key, _ = self._addresses()
            said += (f" Its sender POSTs {{\"value\": ...}} to {url}inlet/indriya/"
                     f"{made.name}?key={key} (give the person that address).")
        return said

    def _read_indriya(self, args: dict) -> str:
        indriya = self._indriya(args)
        indriya, fresh = indriyas.fresh(self.store, self.caller, indriya,
                                        indriyas.max_age(args.get("max_age")))
        limit = max(1, min(int(args.get("limit") or 5), 50))
        lines = [f"{indriyas.reading_line(indriya)} -- {indriyas.sentence(indriya)}"]
        if fresh:
            lines.append(f"({fresh})")
        # each reading with what this person's watches decided on it: the
        # answer to "why didn't my guestroom watch fire?"
        rows = indriyas.history(self.store, indriya, limit, self._names())
        lines += ["  " + line for line in indriyas.history_lines(rows)]
        return "\n".join(lines)

    def _create_indriya(self, args: dict) -> str:
        if args.get("pushed"):
            made = indriyas.create(
                self.store, name=str(args.get("name") or ""), pushed=True,
                pick=args.get("pick") or None, every=str(args.get("every") or ""),
                thing=str(args.get("thing") or ""),
                share=str(args.get("share") or "mine"), owner=self.person,
                created_via="agent")
            url, public, key, served = self._addresses()
            lines = [f"Saved indriya {made.name}: {indriyas.sentence(made)}.",
                     f"Its sender POSTs {{\"value\": ...}} (or the number alone) to "
                     f"{url}inlet/indriya/{made.name}?key={key}   (at home)"]
            if public:
                lines.append(f"  or {public}inlet/indriya/{made.name}?key={key}   "
                             "(from anywhere)")
            lines.append("Give the person that address. In Home Assistant: a rest_command "
                         "with payload {\"value\": \"{{ states('sensor.NAME') }}\"}, "
                         "called by an automation when the sensor changes. Then watches "
                         f"decide on it with sense: \"{made.name}\".")
            if not served:
                lines.append("Prahari is not running on this machine: nothing is taken in "
                             "until it is -- tell the person.")
            return "\n".join(lines)
        if args.get("from_watch"):
            if args.get("check") or args.get("pick"):
                raise ToolFailed("from_watch takes the call and pick from the watch; "
                                 "leave out check and pick")
            made, moved, could = indriyas.from_watch(
                self.store, self._mine({"id": args["from_watch"]}),
                name=str(args.get("name") or ""), share=str(args.get("share") or "mine"),
                every=str(args.get("every") or ""), move=bool(args.get("move")),
                home=self.home, created_via="agent",
                dvara=self.dvara if self.runner == "dvara" else None,
                thing=str(args.get("thing") or ""))
            said = f"Saved indriya {made.name}: {indriyas.sentence(made)}."
            if moved:
                said += (" Moved onto it, no longer calling themselves: "
                         + ", ".join(f"{w.id} ({w.name})" for w in moved) + ".")
            if could:
                said += (" These watches make the same call and still call themselves: "
                         + ", ".join(f"{w.id} ({w.name})" for w in could)
                         + ". Offer to move them (update_watch with sense).")
            return said
        made = indriyas.create(
            self.store, name=str(args.get("name") or ""), check=args.get("check"),
            pick=args.get("pick"), every=str(args.get("every") or ""),
            thing=str(args.get("thing") or ""), share=str(args.get("share") or "mine"),
            owner=self.person, runner=self.runner, agent=self.agent,
            created_via="agent", dvara=self.dvara if self.runner == "dvara" else None)
        said = (f"Saved indriya {made.name}: {indriyas.sentence(made)}. Watches decide on "
                f"it with sense: \"{made.name}\".")
        if serving(self.state) is None:
            said += (" Note: Prahari is not running on this machine, so it will not "
                     "read until `prahari serve` is started -- tell the person.")
        return said

    def _update_indriya(self, args: dict) -> str:
        indriya = self._indriya(args, own=True)
        changes = {k: args[k] for k in ("check", "pick", "every", "thing", "share")
                   if k in args}
        indriya = indriyas.update(self.store, indriya.id, **changes)
        return f"Updated indriya {indriya.name}: {indriyas.sentence(indriya)}."

    def _delete_indriya(self, args: dict) -> str:
        indriya = indriyas.remove(self.store, self._indriya(args, own=True))
        return f"Deleted indriya {indriya.name}."

    def _indriya(self, args: dict, own: bool = False):
        wanted = str(args.get("name") or args.get("id") or "").strip()
        if not wanted:
            raise ToolFailed("missing: name")
        return indriyas.find(self.store, wanted, self.person, self.home, own_only=own)

    def _names(self) -> set[str]:
        return {self.person} | (self.home if self.person in self.home else set())

    def _mine(self, args: dict):
        wanted = str(args.get("id") or "").strip()
        if not wanted:
            raise ToolFailed("missing: id")
        return watches.find(self.store, wanted, owner=self.person)


def answer(tools: Tools, message: dict) -> dict | None:
    method, ident = message.get("method"), message.get("id")
    if ident is None:
        return None
    if method == "initialize":
        asked = (message.get("params") or {}).get("protocolVersion")
        return _ok(ident, {
            "protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "prahari", "version": __version__},
            "instructions": ("Watches for this person: preview first, say what it "
                             "sees and the sentence, create only after they agree.")})
    if method == "ping":
        return _ok(ident, {})
    if method == "tools/list":
        return _ok(ident, {"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        try:
            text = tools.call(str(params.get("name")), params.get("arguments") or {})
            return _ok(ident, {"content": [{"type": "text", "text": text}],
                               "isError": False})
        except ToolFailed as exc:
            return _ok(ident, {"content": [{"type": "text", "text": str(exc)}],
                               "isError": True})
    return {"jsonrpc": "2.0", "id": ident,
            "error": {"code": -32601, "message": f"no method {method!r}"}}


def _ok(ident: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def serve(tools: Tools, stdin: TextIO = sys.stdin, stdout: TextIO = sys.stdout) -> None:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32700, "message": "not JSON"}}
        else:
            reply = answer(tools, message) if isinstance(message, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
