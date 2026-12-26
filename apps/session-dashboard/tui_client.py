"""The running dashboard's API, as the terminal UI uses it."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class ApiError(RuntimeError):
    pass


class Client:
    def __init__(self, port=None, timeout=30):
        port = port or os.environ.get("SESSION_DASHBOARD_PORT", "42673")
        self.origin = f"http://127.0.0.1:{port}"
        self.timeout = timeout

    def request(self, path, payload=None):
        headers, data = {}, None
        if payload is not None:
            # The server accepts a change only from its own origin, with a JSON body.
            headers = {"Origin": self.origin, "Content-Type": "application/json"}
            data = json.dumps(payload).encode()
        url = f"{self.origin}/session-dashboard/api/{path}"
        try:
            with urlopen(Request(url, data=data, headers=headers), timeout=self.timeout) as response:
                return json.loads(response.read())
        except HTTPError as error:
            body = error.read().decode(errors="replace")
            try:
                body = json.loads(body)["error"]
            except (ValueError, KeyError, TypeError):
                pass
            raise ApiError(f"HTTP {error.code} {error.reason}\n{body}") from None
        except (URLError, OSError, ValueError) as error:
            raise ApiError(f"{type(error).__name__}: {error}") from None

    def sessions(self, force=False):
        return self.request("sessions" + ("?refresh=1" if force else ""))


    def preview(self, row):
        query = urlencode({"provider": row["provider"], "id": row["id"], "preview": "1"})
        return self.request("user-message?" + query)["text"]

    def recent_messages(self, row):
        query = urlencode({"provider": row["provider"], "id": row["id"], "full": "1"})
        return [message["text"] for message in self.request("user-messages?" + query)["messages"]]

    def delete_preview(self, row):
        query = urlencode({"id": row["id"]})
        return self.request("delete-preview?" + query)["savedSideChats"]

    def act(self, action, rows, value=None):
        """Rename, label or delete; returns one {"provider", "id", "ok", "error"} for each row."""
        items = []
        for row in rows:
            item = {key: row.get(key) for key in ("provider", "id", "updated", "replyId")}
            if "savedSideChats" in row:
                item["savedSideChats"] = row["savedSideChats"]
            items.append(item)
        payload = {"action": action, "items": items}
        if action == "delete" and self.timeout is not None:
            payload["deleteBefore"] = time.time() + self.timeout
        if value is not None:
            payload["value"] = value
        return self.request("actions", payload)["results"]
