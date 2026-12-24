"""MCP server for a local agent, on stdin and stdout: JSON-RPC 2.0, one message per line.

    {"mcpServers": {"ww-scraper": {"command": "ww-scraper", "args": ["mcp", "--storage", "/path/to/storage"]}}}

What the tools do is in mcp_tools.py. Here is the protocol, in two generations side by side:

    2026-07-28                  every request says in _meta which version it speaks and what the client can do;
                                server/discover in place of a handshake; a run that outlasts its call goes on
                                as a task when the client knows them (extension io.modelcontextprotocol/tasks)
    2025-11-25 to 2024-11-05    initialize first; a batch is taken too

A request with the _meta of the new protocol is answered by the new one, every other by the old one, so
one process serves both and nothing has to be configured.

Calls are answered when they are done, several at once. A cancelled call stops the run it waits for and
gets no answer. When the input ends, calls that go on have GRACE seconds; then everything is stopped, and
what the runs have stored is kept: they can be resumed.
"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback

from . import __version__, ending, jsontext
from .actor import TERMINAL, _now, loads_strict
from .mcp_tools import (CALL, LIMITS, MAX_ITEMS, MAX_RUNS, MAX_UNTRUSTED, Answer, Caller, Cancelled, ToolError, Tools,
                        _untrusted, task_id)
from .storage import valid_id

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
TASKS = "io.modelcontextprotocol/tasks"
SERVER = {"name": "ww-scraper", "version": __version__}
CACHE = {"ttlMs": 300_000, "cacheScope": "private"}
MAX_CALLS = 64                                  # answered at once; the next one is told to come back
_KEY = "io.modelcontextprotocol/"

PARSE_ERROR, INVALID_REQUEST, NO_METHOD, INVALID_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603
MISSING_CAPABILITY, UNSUPPORTED_VERSION = -32021, -32022


class RPCError(Exception):
    def __init__(self, code: int, message: str, data=None):
        super().__init__(message)
        self.code, self.data = code, data

    def reply(self, rid=None) -> dict:
        """The answer to request rid; None when its id could not be read."""
        error = {"code": self.code, "message": str(self), **({"data": self.data} if self.data is not None else {})}
        return {"jsonrpc": "2.0", **({"id": rid} if rid is not None else {}), "error": error}


def _is_id(value) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


class Call(Caller):
    """One request, from its arrival to its answer. Raises RPCError when it cannot be understood."""

    def __init__(self, server: "MCPServer", rid, params):
        super().__init__()
        self.server, self.id = server, rid
        self.open = False                       # a subscription: it stays without an answer
        self.started = self.told = time.monotonic()
        if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
            raise RPCError(INVALID_PARAMS, "params and params._meta must be objects")
        self.params, meta = params, params.get("_meta", {})
        self.token = meta.get("progressToken")
        self.modern = any(_KEY + name in meta for name in ("protocolVersion", "clientCapabilities", "clientInfo"))
        if self.modern:
            version, can = meta.get(_KEY + "protocolVersion"), meta.get(_KEY + "clientCapabilities")
            if not isinstance(version, str) or not isinstance(can, dict):
                raise RPCError(INVALID_PARAMS, f"_meta must have {_KEY}protocolVersion and {_KEY}clientCapabilities")
            if version != MODERN:
                raise RPCError(UNSUPPORTED_VERSION, f"unsupported protocol version: {version[:40]}",
                               {"supported": [MODERN, *LEGACY], "requested": version})
            extensions = can.get("extensions")
            self.tasks = isinstance(extensions, dict) and isinstance(extensions.get(TASKS), dict)

    def progress(self, message: str) -> None:
        """Tell the client how it goes, at most once a second, when it wants to know."""
        now = time.monotonic()
        if _is_id(self.token) and now - self.told >= 1 and not self.cancelled.is_set():
            self.told = now
            self.server.send({"jsonrpc": "2.0", "method": "notifications/progress", "params": {
                "progressToken": self.token, "progress": round(now - self.started, 1), "message": message}})

    def reply(self, result: dict) -> dict:
        if self.modern:
            result = {"resultType": "complete", **result, "_meta": {**result.get("_meta", {}), _KEY + "serverInfo": SERVER}}
        return {"jsonrpc": "2.0", "id": self.id, "result": result}


class MCPServer(Tools):
    """The server of one client."""
    GRACE = 5.0                                 # seconds for the calls that go on when the input ends
    STOP_SECS = 1.0                             # and for the runs that are stopped after that

    def __init__(self, storage, *, read_only=False, lang=None, out=None, allow_hosts=None, max_runs=MAX_RUNS):
        super().__init__(storage, read_only=read_only, lang=lang, allow_hosts=allow_hosts, max_runs=max_runs)
        self.out = out or sys.stdout
        self._writing = threading.Lock()
        self._lock = threading.Lock()           # over the calls and the threads
        self._calls: dict = {}                  # request id -> Call
        self._threads: set = set()
        both = {"tools/list": self._tools_list, "tools/call": self._tools_call}
        self._legacy = {**both, "initialize": self._initialize, "ping": lambda call: {}}
        self._modern = {**both, "server/discover": self._discover, "subscriptions/listen": self._listen}
        if not read_only:
            self._modern.update({"tasks/get": self._tasks_get, "tasks/cancel": self._tasks_cancel,
                                 "tasks/update": self._tasks_update})

    # -- messages -----------------------------------------------------------------------------
    def serve(self, lines=None) -> int:
        """Answer messages until the input ends."""
        for line in sys.stdin if lines is None else lines:
            if line.strip():
                self.receive(line)
        self.finish()
        return 0

    def receive(self, line: str) -> None:
        """Take one message. Work that may last goes on in a thread, so that the next one can be read:
        it may cancel this one."""
        try:
            message = loads_strict(line)
        except (ValueError, RecursionError):
            return self.send(RPCError(PARSE_ERROR, "parse error").reply())
        if isinstance(message, list) and message:
            self._start(self._batch, message)
        else:
            self._take(message, self.send)

    def _batch(self, messages: list) -> None:
        replies: list = []
        for message in messages:
            self._take(message, replies.append, wait=True)
        if replies:
            self.send(replies)

    def _take(self, message, send, wait=False) -> None:
        if not isinstance(message, dict):
            return send(RPCError(INVALID_REQUEST, "invalid request").reply())
        rid, method = message.get("id"), message.get("method")
        if message.get("jsonrpc") != "2.0" or not isinstance(method, str) or "id" in message and not _is_id(rid):
            if method is None and ("result" in message or "error" in message):
                return None                     # an answer, though this server asks nothing
            return send(RPCError(INVALID_REQUEST, "invalid request").reply(rid if _is_id(rid) else None))
        if "id" not in message:
            return self._notified(method, message.get("params"))
        try:
            call = Call(self, rid, message.get("params", {}))
            work = (self._modern if call.modern else self._legacy).get(method)
            if work is None and not call.modern and method in self._modern:
                raise RPCError(INVALID_PARAMS, f"{method} needs _meta with {_KEY}protocolVersion and {_KEY}clientCapabilities")
            if work is None:
                raise RPCError(NO_METHOD, f"method not found: {method[:100]}")
            with self._lock:
                if rid in self._calls:
                    raise RPCError(INVALID_REQUEST, "a request with this id has not been answered yet")
                full = len(self._calls) >= MAX_CALLS
                self._calls[rid] = call
        except RPCError as e:
            return send(e.reply(rid))
        if full and method == "tools/call":
            work = self._busy
        if wait or method not in ("tools/call", "tasks/get"):
            self._answer(call, work, send)
        else:
            self._start(self._answer, call, work, send)

    def _answer(self, call: Call, work, send) -> None:
        try:
            reply = call.reply(work(call))
        except Cancelled:
            reply = None
        except RPCError as e:
            reply = e.reply(call.id)
        except Exception:  # noqa: BLE001 - one broken request must not end the server
            traceback.print_exc(file=sys.stderr)
            reply = RPCError(INTERNAL, "internal error; the log of the server (stderr) says more").reply(call.id)
        with self._lock:
            if call.open or self._calls.get(call.id) is not call:       # it stays open, or was cancelled
                return
            del self._calls[call.id]
        if reply is not None:
            send(reply)

    def _notified(self, method: str, params) -> None:
        if method == "notifications/cancelled" and isinstance(params, dict) and _is_id(params.get("requestId")):
            with self._lock:
                call = self._calls.pop(params["requestId"], None)
            if call is not None:
                call.cancelled.set()

    def _start(self, work, *args) -> None:
        def go():
            try:
                work(*args)
            finally:
                with self._lock:
                    self._threads.discard(threading.current_thread())
        thread = threading.Thread(target=go, daemon=True)
        with self._lock:
            self._threads.add(thread)
        thread.start()

    def send(self, message) -> None:
        line = jsontext.dumps(message, ensure_ascii=True) + "\n"        # any line reader takes it, whatever a page held
        with self._writing:
            try:
                self.out.write(line)
                self.out.flush()
            except (OSError, ValueError):       # the client has closed its end; the input will end too
                pass

    # -- the end ------------------------------------------------------------------------------
    def finish(self) -> None:
        """The input has ended: answer what was asked, within limits, and stop everything."""
        self._join(self.GRACE)
        self.stop(self.STOP_SECS)
        self._join(self.STOP_SECS)              # calls whose run was stopped say what it had stored
        with self._lock:
            streams = [call for call in self._calls.values() if call.open]
            self._calls.clear()
        for call in streams:
            self.send(call.reply({"_meta": {_KEY + "subscriptionId": call.id}}))
            self.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": call.id}})

    def _join(self, secs: float) -> None:
        end = time.monotonic() + secs
        with self._lock:
            threads = list(self._threads)
        for thread in threads:
            thread.join(max(0.0, end - time.monotonic()))

    # -- methods ------------------------------------------------------------------------------
    def _initialize(self, call: Call) -> dict:
        asked = call.params.get("protocolVersion")
        return {"protocolVersion": asked if asked in LEGACY else LEGACY[0], "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER, "instructions": self.instructions}

    def _discover(self, call: Call) -> dict:
        able = {"tools": {}} if self.read_only else {"tools": {}, "extensions": {TASKS: {}}}
        return {"supportedVersions": [MODERN, *LEGACY], "capabilities": able, "instructions": self.instructions, **CACHE}

    def _listen(self, call: Call) -> dict:
        """Nothing here ever changes on its own, so the stream says that it is open, and stays silent."""
        wanted = call.params.get("notifications")
        if not isinstance(wanted, dict):
            raise RPCError(INVALID_PARAMS, "subscriptions/listen needs notifications")
        if "taskIds" in wanted:
            self._need_tasks(call)
        call.open = True
        self.send({"jsonrpc": "2.0", "method": "notifications/subscriptions/acknowledged", "params": {
            "_meta": {_KEY + "subscriptionId": call.id}, "notifications": {}}})
        return {}

    def _tools_list(self, call: Call) -> dict:
        if call.params.get("cursor") is not None:
            raise RPCError(INVALID_PARAMS, "there is one page of tools")
        return {"tools": self.tools(), **(CACHE if call.modern else {})}

    def _tools_call(self, call: Call) -> dict:
        name, args = call.params.get("name"), call.params.get("arguments")
        if not isinstance(name, str) or args is not None and not isinstance(args, dict):
            raise RPCError(INVALID_PARAMS, "tools/call needs a name, and arguments as an object")
        if name not in [t["name"] for t in self.tools()]:
            raise RPCError(INVALID_PARAMS, f"unknown tool: {name[:100]}")
        try:
            answer = self.answer(name, args or {}, call)
        except Cancelled:
            raise                               # no bug, and nobody waits for an answer
        except ToolError as e:
            return self._error(str(e))
        except Exception as e:  # noqa: BLE001 - a bug in a tool is told to whoever called it
            traceback.print_exc(file=sys.stderr)
            return self._error("internal error: " + jsontext.dumps(_untrusted(f"{type(e).__name__}: {e}"[:500])))
        if answer.unfinished and call.tasks:
            return {**self._task(*self._run_of(answer.unfinished)), "resultType": "task"}
        return self._result(answer)

    @staticmethod
    def _error(text: str) -> dict:
        return {"content": [{"type": "text", "text": text}], "isError": True}

    def _busy(self, call: Call) -> dict:
        return self._error(f"busy: {MAX_CALLS} calls are being answered; try again when one of them is done")

    @staticmethod
    def _result(answer: Answer) -> dict:
        return {"content": [{"type": "text", "text": jsontext.dumps(answer.data)}, *answer.blocks],
                "structuredContent": answer.data, "isError": answer.failed}

    # -- runs as tasks ------------------------------------------------------------------------
    @staticmethod
    def _need_tasks(call: Call) -> None:
        if not call.tasks:
            raise RPCError(MISSING_CAPABILITY, f"this needs the extension {TASKS}",
                           {"requiredCapabilities": {"extensions": {TASKS: {}}}})

    def _run_of(self, task) -> tuple:
        """(record of the run, what its caller wanted to see, attempt) of a task id."""
        run_id, _, attempt = task.partition(".") if isinstance(task, str) else ("", "", "")
        rec = self.storage.load_run(run_id) if valid_id(run_id) else None
        shown = self.storage.kv(run_id).get(CALL) if rec is not None else None
        if not isinstance(shown, dict) or attempt and attempt not in map(str, range(2, shown["attempt"] + 1)):
            raise RPCError(INVALID_PARAMS, "there is no such task")
        return rec, shown, int(attempt or 1)

    def _task(self, rec: dict, shown: dict, attempt: int) -> dict:
        run_id, stored = rec["id"], rec.get("itemCount") or 0
        out = {"taskId": task_id(run_id, attempt), "createdAt": rec["createdAt"],
               "lastUpdatedAt": rec.get("finishedAt") or _now(), "ttlMs": None,
               "pollIntervalMs": 2000 if time.time() - shown["at"] < 60 else 10_000}
        if attempt < shown["attempt"]:
            return {**out, "status": "cancelled", "statusMessage": (
                f"the run was resumed and goes on as task {task_id(run_id, shown['attempt'])}")}
        if rec["status"] not in TERMINAL:
            return {**out, "status": "working", "statusMessage": self.activity(rec)}
        if rec["status"] == "ABORTED":
            return {**out, "status": "cancelled", "statusMessage": (
                f'the run was stopped; {stored} items are stored: get_dataset_items with dataset="{run_id}" shows them, '
                f'call_actor with the same name and resume="{run_id}" goes on')}
        return {**out, "status": "completed", "statusMessage": f"{rec['status']}: {stored} items"}

    def _tasks_get(self, call: Call) -> dict:
        self._need_tasks(call)
        rec, shown, attempt = self._run_of(call.params.get("taskId"))
        task = self._task(rec, shown, attempt)
        if task["status"] == "completed":
            task["result"] = {"resultType": "complete", **self._result(self.outcome(rec, shown))}
        return task

    def _tasks_cancel(self, call: Call) -> dict:
        self._need_tasks(call)
        rec, shown, attempt = self._run_of(call.params.get("taskId"))
        if attempt == shown["attempt"]:
            self.launcher.ask_to_stop(rec["id"])
        return {}

    def _tasks_update(self, call: Call) -> dict:
        self._need_tasks(call)
        self._run_of(call.params.get("taskId"))
        return {}                               # no run ever asks for more input


def serve_stdio(server: MCPServer) -> int:
    """Serve the client that has started this process, until it closes our input or tells us to stop.
    The one that waits for a stop waits half a second at most, so nothing here takes longer."""
    channel, sys.stdout = sys.stdout, sys.stderr            # what is printed by accident stays off the channel
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        channel.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    server.out = channel

    asked = ending.signals()

    def listen():
        if asked.get():                         # the first word counts; clients say it more than once
            try:
                ending.end_all()
                server.stop(0.25)
            finally:
                os._exit(0)                     # the main thread waits for a message that does not come
    listener = threading.Thread(target=listen, daemon=True)
    listener.start()
    server.serve()
    asked.put(0)
    listener.join()
    ending.end_all()
    server.stop(0.25)
    sys.stdout = channel
    return ending.leave()


__all__ = ["LIMITS", "MAX_ITEMS", "MAX_UNTRUSTED", "MCPServer", "RPCError", "serve_stdio"]
