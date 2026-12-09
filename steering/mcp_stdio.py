"""The stdio MCP loop the plugin's frames servers share, Codex's and ZCode's (#12043): one JSON-RPC
message a line in, one answer a line out, notifications never answered. A call may settle something
once its answer is out, a receipt above all: the answer is written and flushed first, so nothing is
receipted ahead of the reply that carries it."""
from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from typing import TextIO

PROTOCOL = "2025-06-18"


class Reply:
    """A call's result, and what to run once it has been written."""

    def __init__(self, result: dict, then: Callable[[], None] | None = None):
        self.result = result
        self.then = then


def initialized(params: dict, version: str) -> dict:
    return {"protocolVersion": params.get("protocolVersion", PROTOCOL),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "2mw2lt", "version": version}}


def serve(handle: Callable[[str, dict], dict | Reply], lines: Iterable[str] = sys.stdin,
          out: TextIO = sys.stdout, busy: AbstractContextManager = nullcontext()) -> None:
    """Answer each request with `handle(method, params)`; a method it does not know raises ValueError.
    `busy` is held from a request's handling until its answer is written."""
    for line in lines:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict) or "method" not in msg or msg.get("id") is None:
            continue   # a notification is never answered
        then = None
        with busy:
            try:
                got = handle(msg["method"], msg.get("params") or {})
                if isinstance(got, Reply):
                    got, then = got.result, got.then
                answer = {"jsonrpc": "2.0", "id": msg["id"], "result": got}
            except ValueError:
                answer = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": f"no method {msg['method']}"}}
            out.write(json.dumps(answer) + "\n")
            out.flush()
        if then is not None:
            try:
                then()
            except Exception as e:   # what settles after an answer never ends the loop that gave it
                print(f"2mw2lt: settling a call after its answer broke: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
