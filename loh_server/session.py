"""Per-session ticket bookkeeping + token generation. Ports cannae core/session.ts.

The wire protocol carries a rotating `ticket` on every Request and the server
answers each MultipleResponse with the `nextTicketNo` the client must echo on
its following packet. cannae only *logs* mismatches (never rejects), so the
bookkeeping here is advisory — replicated 1:1 for parity.
"""
import base64
import os
import random
import struct
import time
import uuid

_sessions: dict[str, int] = {}
INITIAL_TICKET = 1


def get_expected_ticket(session_id: str) -> int:
    return _sessions.get(session_id, INITIAL_TICKET)


def validate_and_rotate(session_id: str, incoming_ticket) -> bool:
    expected = get_expected_ticket(session_id)
    if incoming_ticket != expected:
        print(f"[{session_id}] Bad ticket: got {incoming_ticket}, expected {expected}")
        return False
    return True


def next_ticket(session_id: str) -> int:
    n = random.randint(0, 0xFFFFFFFF)
    _sessions[session_id] = n
    return n


def generate_access_token() -> str:
    """4-byte header (0x00000098) + 4-byte unix ts + 156 random bytes,
    url-safe base64 (padding stripped) with a ".S" suffix — matches the sample
    Gamebase token shape cannae reverse-engineered."""
    header = struct.pack(">I", 0x00000098)
    ts = struct.pack(">I", int(time.time()))
    rnd = os.urandom(156)
    full = header + ts + rnd
    b64 = base64.b64encode(full).decode("ascii")
    b64 = b64.replace("+", "-").replace("/", "_").rstrip("=")
    return b64 + ".S"


def generate_account_token() -> str:
    """uuid1 with the node bytes 02:42:c0:a8:00:02 taken from the logged
    genuine response, random clock_seq."""
    node = 0x0242C0A80002
    return str(uuid.uuid1(node=node, clock_seq=random.randint(0, 0x3FFF)))
