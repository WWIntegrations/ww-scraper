"""Loaded by Python at start (PYTHONPATH=bench/compare/probe): records every outgoing socket
connect of the process through the interpreter's audit hook, so whether a tool tried to reach
an address comes from the interpreter, not from the tool's own log."""
import os
import sys

_LOG = os.environ.get("BENCH_CONNECT_LOG")
if _LOG:
    def _hook(event, args):
        if event == "socket.connect":
            addr = args[1]
            if isinstance(addr, tuple) and addr:
                with open(_LOG, "a") as f:
                    f.write(f"{addr[0]} {addr[1] if len(addr) > 1 else ''}\n")
    sys.addaudithook(_hook)
