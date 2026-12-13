"""Experiment server with the original MCP protocol and one advertised tool."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ardia_mcp


def main():
    ardia_mcp.TOOLS = {"ardia_read_plan": ardia_mcp.TOOLS["ardia_read_plan"]}
    for line in sys.stdin:
        try:
            answer = ardia_mcp.response(json.loads(line))
        except ValueError:
            answer = {"id": None, "error": {"code": -32700, "message": "Parse error"}}
        if answer is not None:
            print(json.dumps({"jsonrpc": "2.0", **answer}, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
