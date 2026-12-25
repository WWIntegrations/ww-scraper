"""An MCP client for the tests: it speaks to a server in this process, line by line, and checks
every answer against the rules of the protocol and the output schema of the tool."""
import itertools
import json
import queue
import threading

TASKS = "io.modelcontextprotocol/tasks"
KEY = "io.modelcontextprotocol/"
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def wrong(value, schema, at="$") -> list:
    """What in value does not follow a JSON schema (the part of the language our schemas use)."""
    out = []
    kinds = schema.get("type")
    if kinds is not None:
        kinds = kinds if isinstance(kinds, list) else [kinds]
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        fits = [k for k in kinds if (number if k == "number" else number and value == int(value) if k == "integer"
                                     else isinstance(value, TYPES[k]))]
        if not fits:
            return [f"{at}: {type(value).__name__} is not {kinds}"]
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{at}: {value!r} is not in {schema['enum']}")
    if "minimum" in schema and isinstance(value, (int, float)) and value < schema["minimum"]:
        out.append(f"{at}: {value} < {schema['minimum']}")
    if isinstance(value, dict):
        out += [f"{at}: no {k}" for k in schema.get("required", []) if k not in value]
        props = schema.get("properties", {})
        for k, v in value.items():
            if k in props:
                out += wrong(v, props[k], f"{at}.{k}")
            elif props:                             # nothing may come back that is not described
                out.append(f"{at}.{k}: not in the schema")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            out += wrong(v, schema["items"], f"{at}[{i}]")
    return out


class Client:
    """with Client(server) as c: c.call("list_actors")"""

    def __init__(self, server, modern=True, tasks=False, grace=60):
        self.server, self.modern, self.tasks = server, modern, tasks
        server.out, server.GRACE = self, grace
        self.messages, self._more, self._ids = [], threading.Condition(), itertools.count(1)
        self._lines: queue.Queue = queue.Queue()
        self._schemas = {t["name"]: t["outputSchema"] for t in server.tools()}
        self._asked: dict = {}
        self._thread = threading.Thread(target=server.serve, args=(iter(self._lines.get, None),), daemon=True)
        self._thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self, timeout=90) -> list:
        """End the input, wait for the server, return every message it has sent."""
        self._lines.put(None)
        self._thread.join(timeout)
        assert not self._thread.is_alive(), "the server did not end"
        return self.messages

    # the server writes here
    def write(self, line):
        assert line.endswith("\n") and line.count("\n") == 1 and line.isascii(), line[:200]
        message = json.loads(line)
        with self._more:
            self.messages.append(message)
            self._more.notify_all()

    def flush(self):
        pass

    def line(self, text: str) -> None:
        self._lines.put(text + "\n")

    def tell(self, method, params=None) -> None:
        self.line(json.dumps({"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}))

    def meta(self) -> dict:
        able = {"extensions": {TASKS: {}}} if self.tasks else {}
        return {KEY + "protocolVersion": "2026-07-28", KEY + "clientInfo": {"name": "test", "version": "1"},
                KEY + "clientCapabilities": able} if self.modern else {}

    def ask(self, method, params=None, rid=None, meta=None):
        """Send a request; returns its id."""
        rid = next(self._ids) if rid is None else rid
        params = {**(params or {}), "_meta": {**self.meta(), **(meta or {})}}
        self._asked[rid] = (method, params)
        self.line(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
        return rid

    def wait_for(self, wanted, timeout=60):
        """The first message for which wanted(message) is true."""
        with self._more:
            assert self._more.wait_for(lambda: any(wanted(m) for m in self.messages), timeout), "no such message"
            return next(m for m in self.messages if wanted(m))

    def reply(self, rid, timeout=60) -> dict:
        """The whole answer to a request."""
        message = self.wait_for(lambda m: "id" in m and m["id"] == rid, timeout)
        assert message["jsonrpc"] == "2.0" and ("result" in message) != ("error" in message)
        method, params = self._asked[rid]
        if "result" in message:
            self.check(method, params, message["result"])
        return message

    def check(self, method, params, result) -> None:
        if self.modern:
            assert result["resultType"] in ("complete", "task")
            assert result["_meta"][KEY + "serverInfo"]["name"] == "ww-scraper"
        else:
            assert not {"resultType", "ttlMs", "cacheScope", "_meta"} & set(result)
        if method == "tools/call" and result.get("resultType") != "task":
            self.check_tool(params["name"], result)

    def check_tool(self, name, result) -> None:
        assert result["content"][0]["type"] == "text"
        if "structuredContent" in result:
            assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
            bad = wrong(result["structuredContent"], self._schemas[name])
            assert not bad, bad
        else:
            assert result["isError"] is True and result["content"][0]["text"]

    def result(self, method, params=None, **how) -> dict:
        message = self.reply(self.ask(method, params, **how))
        assert "result" in message, message
        return message["result"]

    def error(self, method, params=None, **how) -> dict:
        message = self.reply(self.ask(method, params, **how))
        assert "error" in message, message
        return message["error"]

    def tool(self, tool, /, **args) -> dict:
        """The result of tools/call."""
        return self.result("tools/call", {"name": tool, "arguments": args})

    def call(self, tool, /, **args) -> dict:
        """What a tool gives back, when it worked."""
        result = self.tool(tool, **args)
        assert result["isError"] is False, result["content"][0]["text"]
        return result["structuredContent"]

    def refusal(self, tool, /, **args) -> str:
        """Why a tool did not work."""
        result = self.tool(tool, **args)
        assert result["isError"] is True and "structuredContent" not in result, result
        return result["content"][0]["text"]
