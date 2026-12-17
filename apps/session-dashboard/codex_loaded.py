"""Read loaded Codex sessions that may be missing from ordinary history."""
import base64
from contextlib import closing
import hashlib
from http.client import HTTPException, parse_headers
import json
import os
from pathlib import Path
import socket
import sqlite3
import struct
import time


def deletion_locks():
    """Read Linux writer locks without taking a lock that could block Codex."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    locked = set()
    try:
        writers = set()
        for line in Path("/proc/locks").read_text().splitlines():
            fields = line.split()
            if len(fields) >= 6 and fields[1] == "FLOCK" and fields[3] == "WRITE":
                major, minor, inode = fields[5].split(":")
                writers.add((os.makedev(int(major, 16), int(minor, 16)), int(inode)))
        for path in (home / "thread-writer-locks").glob("*.lock"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if (stat.st_dev, stat.st_ino) in writers:
                locked.add(path.stem)
        if not locked:
            return locked

        # Deleting a parent also deletes its descendants.
        versions = {int(p.stem[6:]): p for p in home.glob("state_*.sqlite") if p.stem[6:].isdigit()}
        if versions:
            uri = versions[max(versions)].as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as conn:
                parents = dict(conn.execute("SELECT child_thread_id, parent_thread_id FROM thread_spawn_edges"))
            for child in list(locked):
                while child in parents and parents[child] not in locked:
                    child = parents[child]
                    locked.add(child)
    except (OSError, ValueError, sqlite3.Error):
        # Older Codex versions may lack the index. thread/delete remains authoritative.
        pass
    return locked


class RpcError(RuntimeError):
    def __init__(self, error):
        self.code = error["code"]
        self.message = error["message"]
        detail = f"JSON-RPC {self.code}: {self.message}"
        if "data" in error:
            detail += "\n" + json.dumps(error["data"], ensure_ascii=False, indent=2)
        super().__init__(detail)


class LocalAppServer:
    def __init__(self, connection, stream):
        self.connection = connection
        self.stream = stream
        self.deadline = time.monotonic() + 5
        self.request_id = 0
        nonce = base64.b64encode(os.urandom(16))
        connection.sendall(
            b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
            b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " + nonce + b"\r\n\r\n"
        )
        status = stream.readline(8192).decode("ascii").strip()
        if not status:
            raise ConnectionResetError("Codex App Server closed during the WebSocket upgrade")
        try:
            headers = parse_headers(stream)
        except HTTPException as error:
            raise RuntimeError(f"Codex App Server WebSocket upgrade failed: {error}") from error
        accept = base64.b64encode(hashlib.sha1(nonce + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
        if status.split()[1:2] != ["101"] or headers.get("Sec-WebSocket-Accept") != accept.decode("ascii"):
            raise RuntimeError(f"Codex App Server WebSocket upgrade failed: {status}")
        self.call("initialize", {"clientInfo": {"name": "local-session-dashboard", "version": "1.0"}})
        self.send(1, b'{"method":"initialized"}')

    def send(self, opcode, payload):
        mask = os.urandom(4)
        size = len(payload)
        length = bytes([0x80 | size]) if size < 126 else b"\xfe" + struct.pack("!H", size)
        masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        self.connection.sendall(bytes([0x80 | opcode]) + length + mask + masked)

    def read(self, size):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Codex App Server socket timed out")
        self.connection.settimeout(remaining)
        data = self.stream.read(size)
        if len(data) != size:
            raise ConnectionResetError("Codex App Server socket closed")
        return data

    def receive(self):
        message = bytearray()
        while True:
            flags, size = self.read(2)
            if size & 0x80:
                raise ValueError("Codex App Server sent a masked WebSocket frame")
            if size == 126:
                size = struct.unpack("!H", self.read(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self.read(8))[0]
            if len(message) + size > 16 * 1024 * 1024:
                raise ValueError("Codex App Server WebSocket message is too large")
            payload = self.read(size)
            opcode = flags & 0x0F
            if opcode == 8:
                raise ConnectionResetError("Codex App Server closed the WebSocket")
            if opcode == 9:
                self.send(10, payload)
            elif opcode in {0, 1}:
                message.extend(payload)
                if flags & 0x80:
                    return json.loads(message)

    def call(self, method, params):
        self.request_id += 1
        self.send(1, json.dumps({"id": self.request_id, "method": method, "params": params}).encode())
        while True:
            reply = self.receive()
            if reply.get("id") != self.request_id or "method" in reply:
                continue
            if "error" in reply:
                raise RpcError(reply["error"])
            return reply["result"]


def loaded_threads():
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    socket_path = codex_home / "app-server-control" / "app-server-control.sock"
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(2)
            connection.connect(str(socket_path))
            with connection.makefile("rb") as stream:
                return read_loaded_threads(LocalAppServer(connection, stream))
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError):
        # The interactive App Server is optional and may stop during a sync.
        return []


def thread_disappeared(error):
    message = error.message.lower()
    return error.code == -32600 and (
        message.startswith(("thread not loaded", "no rollout found"))
        or (message.startswith("thread ") and "not found" in message)
    )


def is_idle_without_conversation(client, thread):
    if (thread.get("status") or {}).get("type") != "idle" or thread.get("preview") or thread.get("forkedFromId"):
        return False
    try:
        page = client.call("thread/turns/list", {"threadId": thread["id"], "limit": 1, "itemsView": "notLoaded"})
    except RpcError as error:
        if thread_disappeared(error):
            raise
        if error.code in {-32600, -32601}:
            # Codex 0.172 rejects this read for a thread before its first user message.
            return (error.code == -32600 and "not materialized yet" in error.message
                    and "before first user message" in error.message)
        raise
    return not page["data"] and not page.get("nextCursor")


def read_loaded_threads(client):
    try:
        ids = client.call("thread/loaded/list", {})["data"]
    except RpcError as error:
        if error.code == -32601:
            return []
        raise
    rows = []
    for thread_id in ids:
        try:
            thread = client.call("thread/read", {"threadId": thread_id, "includeTurns": False})["thread"]
            if thread.get("ephemeral") or thread.get("parentThreadId") or thread.get("attachedToThreadId"):
                continue
            empty = is_idle_without_conversation(client, thread)
            # Naming an empty thread can create a rollout containing only session metadata.
            path = thread.get("path")
            if not empty and path and (Path(path).is_file() or Path(path + ".zst").is_file()):
                continue
            fields = ("id", "name", "preview", "cwd", "gitInfo", "createdAt", "updatedAt", "status")
            row = {key: thread.get(key) for key in fields}
            row["conversationEmpty"] = empty
        except RpcError as error:
            if thread_disappeared(error):
                continue  # The thread unloaded after thread/loaded/list.
            raise
        rows.append(row)
    return rows
