"""標準ライブラリだけで strait-mcp の子プロセスと通信する試験クライアント。"""

import json
import queue
import subprocess
import threading


PROTOCOL_VERSION = "2025-11-25"
MISSING = object()


def expect(condition, message):
    if not condition:
        raise RuntimeError(message)


class McpClient:
    def __init__(self, command, *, env=None, timeout=15):
        self.command = command
        self.env = env
        self.timeout = timeout
        self.next_id = 0
        self.responses = queue.SimpleQueue()
        self.had_stderr = threading.Event()

    def __enter__(self):
        self.process = subprocess.Popen(
            self.command,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.stdout_reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.stderr_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self.stdout_reader.start()
        self.stderr_reader.start()
        return self

    def __exit__(self, exc_type, _exc_value, _traceback):
        graceful = True
        try:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                graceful = False
                self.process.terminate()
                try:
                    self.process.wait(timeout=self.timeout)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=self.timeout)
        finally:
            self.stdout_reader.join(timeout=self.timeout)
            self.stderr_reader.join(timeout=self.timeout)
            self.process.stdout.close()
            self.process.stderr.close()
        if exc_type is None:
            expect(graceful and self.process.returncode == 0, "MCP server failed to close at EOF")
            expect(not self.had_stderr.is_set(), "Unexpected MCP stderr")
            expect(self._next_output() is None, "Unexpected extra MCP stdout")

    def _read_stdout(self):
        try:
            for line in self.process.stdout:
                self.responses.put(line)
        finally:
            self.responses.put(None)

    def _drain_stderr(self):
        while self.process.stderr.read1(8192):
            self.had_stderr.set()

    def _next_output(self):
        try:
            return self.responses.get(timeout=self.timeout)
        except queue.Empty:
            raise RuntimeError("Timed out waiting for MCP stdout") from None

    def _send(self, message):
        self.process.stdin.write((message + "\n").encode("utf-8"))
        self.process.stdin.flush()

    def exchange_raw(self, message, expected_id):
        self._send(message)
        raw = self._next_output()
        expect(raw is not None and raw.endswith(b"\n"), "Missing complete MCP response")
        try:
            response = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise RuntimeError("Invalid JSON on MCP stdout") from None
        expect(
            isinstance(response, dict)
            and response.get("jsonrpc") == "2.0"
            and (
                ("id" not in response and "error" in response)
                if expected_id is None
                else type(response.get("id")) is type(expected_id) and response["id"] == expected_id
            )
            and (("result" in response) != ("error" in response)),
            "Mismatched MCP response",
        )
        return response

    def request(self, method, params=MISSING):
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not MISSING:
            message["params"] = params
        return self.exchange_raw(json.dumps(message), self.next_id)

    def notify(self, method, params=MISSING):
        message = {"jsonrpc": "2.0", "method": method}
        if params is not MISSING:
            message["params"] = params
        self._send(json.dumps(message))

    def initialize(self):
        reply = self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "strait-stdio-test", "version": "1"},
            },
        )
        result = reply.get("result", {})
        expect(result.get("protocolVersion") == PROTOCOL_VERSION, "MCP protocol mismatch")
        expect(result.get("capabilities") == {"tools": {"listChanged": False}}, "Unexpected capabilities")
        self.notify("notifications/initialized")
        return result

    def list_tools(self):
        reply = self.request("tools/list")
        tools = reply.get("result", {}).get("tools")
        expect(isinstance(tools, list), "MCP tools/list failed")
        return tools

    def read_work(self, scope):
        reply = self.request("tools/call", {"name": "read_work", "arguments": {"scope": scope}})
        return tool_response(reply)


def tool_response(reply):
    result = reply.get("result", {})
    content = result.get("content")
    expect(
        isinstance(content, list)
        and len(content) == 1
        and isinstance(content[0], dict)
        and content[0].get("type") == "text"
        and isinstance(content[0].get("text"), str),
        "Missing MCP tool text content",
    )
    try:
        response = json.loads(content[0]["text"])
    except ValueError:
        raise RuntimeError("Missing Strait result JSON") from None
    expect(isinstance(response, dict), "Invalid Strait result")
    expect(
        response.get("status") in ("ok", "error")
        and result.get("isError") is (response["status"] == "error"),
        "MCP and Strait result status disagree",
    )
    return response
