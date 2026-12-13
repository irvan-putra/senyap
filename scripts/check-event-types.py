#!/usr/bin/env python3
"""Check that the Python client's EventType keeps up with the server's event types.

The JSON-RPC server serializes every event with a `kind` field taken from the
`EventType` enum in `deltachat-jsonrpc/src/api/types/events.rs`. The Python
client turns that string into a `deltachat_rpc_client.const.EventType` member,
so an event type the enum does not know raises `ValueError` when it arrives.
That is how `PinnedMessagesChanged` was lost before it was added here: the
server sent it, the client crashed on it.

This gate reads the server enum and the client enum and fails when they
disagree in either direction:

* an event the server can send that the client does not know (the dangerous
  one: a merge brings in a new upstream event and the client starts raising);
* an event the client lists that the server no longer defines (a removed or
  renamed event, left behind in the client).

Run it with `python3 scripts/check-event-types.py` from anywhere in the repo.
It needs nothing but the source tree, so it is safe to run in CI on every push.
"""

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
RUST_EVENTS = REPO / "deltachat-jsonrpc/src/api/types/events.rs"
PYTHON_CONST = REPO / "deltachat-rpc-client/src/deltachat_rpc_client/const.py"


def rust_variants(text: str) -> list[str]:
    """Variant names of `pub enum EventType` in the JSON-RPC types."""
    start = text.index("pub enum EventType {")
    body_start = text.index("{", start)
    depth = 0
    for i in range(body_start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                body = text[body_start + 1 : i]
                break
    else:
        raise SystemExit(f"unbalanced braces in {RUST_EVENTS}")

    # Drop comments and attributes, then split the body on top-level commas so a
    # variant with a multi-line payload stays one entry.
    cleaned = [
        line for line in body.splitlines() if not line.strip().startswith(("//", "#["))
    ]
    joined = "\n".join(cleaned)

    variants, depth, chunk = [], 0, []
    for char in joined:
        if char in "{([<":
            depth += 1
        elif char in "})]>":
            depth -= 1
        if char == "," and depth == 0:
            variants.append("".join(chunk))
            chunk = []
        else:
            chunk.append(char)
    variants.append("".join(chunk))

    names = []
    for chunk in variants:
        match = re.match(r"\s*([A-Z][A-Za-z0-9_]*)", chunk)
        if match:
            names.append(match.group(1))
    if not names:
        raise SystemExit(f"no variants found in {RUST_EVENTS}")
    return names


def python_values(text: str) -> list[tuple[str, str]]:
    """(member, value) pairs of `class EventType(str, Enum)`."""
    match = re.search(
        r"^class EventType\(str, Enum\):\n(.*?)(?=\nclass |\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    if not match:
        raise SystemExit(f"no EventType enum found in {PYTHON_CONST}")
    return re.findall(
        r'^    ([A-Za-z_][A-Za-z0-9_]*) = "([^"]*)"', match.group(1), re.MULTILINE
    )


def main() -> int:
    server = rust_variants(RUST_EVENTS.read_text())
    members = python_values(PYTHON_CONST.read_text())
    client = [value for _, value in members]

    problems = []

    duplicates = sorted({v for v in client if client.count(v) > 1})
    if duplicates:
        problems.append(
            "the client lists the same event value more than once: "
            + ", ".join(duplicates)
        )

    missing = sorted(set(server) - set(client))
    if missing:
        problems.append(
            "the server can send these events and the client cannot parse them "
            "(add a member to EventType in "
            f"{PYTHON_CONST.relative_to(REPO)}): " + ", ".join(missing)
        )

    stale = sorted(set(client) - set(server))
    if stale:
        problems.append(
            "the client lists events the server no longer defines "
            f"(remove them from {PYTHON_CONST.relative_to(REPO)}): " + ", ".join(stale)
        )

    if problems:
        print(
            "EventType mismatch between the JSON-RPC server and the Python client:",
            file=sys.stderr,
        )
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        print(
            f"\nserver: {len(set(server))} event types, client: {len(set(client))}",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK: {len(set(server))} event types match in {RUST_EVENTS.relative_to(REPO)} "
        f"and {PYTHON_CONST.relative_to(REPO)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
