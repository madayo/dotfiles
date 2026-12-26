"""Adapters to the products' local session APIs."""
from collections import deque
from datetime import datetime
from hashlib import sha256
from itertools import islice
import json
import logging
import os
from pathlib import Path
import socket
from uuid import UUID

from .state import ROOT

CLAUDE_INTERNAL_PREFIXES = (
    "<local-command-stdout>", "<local-command-stderr>", "<system-reminder>",
    "<task-notification>", "<teammate-message",
)
CLAUDE_LOCAL_COMMAND_PREFIXES = (
    "<command-name>", "<local-command-stdout>", "<local-command-stderr>", "<local-command-caveat>",
)


def bridge(method, *, delete_before=None, **params):
    request = {"method": method, "params": params}
    if delete_before is not None:
        request["deleteBefore"] = delete_before
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(30)
        connection.connect(str(ROOT / "codex.sock"))
        connection.sendall(json.dumps(request).encode() + b"\n")
        with connection.makefile("rb") as stream:
            reply = json.loads(stream.readline())
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply["result"]


def bridge_stream(method, **params):
    """Open a connection to the bridge that keeps carrying bytes after the reply."""
    connection = socket.socket(socket.AF_UNIX)
    try:
        connection.settimeout(30)
        connection.connect(str(ROOT / "codex.sock"))
        connection.sendall(json.dumps({"method": method, "params": params}).encode() + b"\n")
        line = b""
        while not line.endswith(b"\n"):
            chunk = connection.recv(1)
            if not chunk:
                raise RuntimeError("端末に接続できません。")
            line += chunk
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(reply["error"])
        connection.settimeout(None)
        return connection
    except BaseException:
        connection.close()
        raise


def codex_row(thread):
    created_at = thread.get("createdAt")
    return {
        "id": thread["id"], "provider": "codex",
        "title": thread.get("name") or thread.get("preview") or "無題",
        "project": thread.get("cwd") or "",
        "branch": (thread.get("gitInfo") or {}).get("branch"),
        "created": created_at * 1000 if created_at else None,
        "updated": int(thread.get("updatedAt") or 0) * 1000,
        "nativeActive": (thread.get("status") or {}).get("type") == "active",
    }


def codex_threads(**filters):
    for archived in (False, True):
        cursor = None
        seen_cursors = set()
        while True:
            page = bridge("thread/list", limit=100, archived=archived, cursor=cursor, **filters)
            yield from page["data"]
            cursor = page.get("nextCursor")
            if cursor is None:
                break
            if cursor in seen_cursors:
                raise RuntimeError("Codex の一覧で同じページカーソルが返りました。")
            seen_cursors.add(cursor)


# Why the review subagents could not be listed the last time, or None. They are extra, so this is only a notice.
subagent_error = None


def codex_list():
    global subagent_error
    # Threads archived in Codex itself are listed as ordinary sessions.
    listed = set()
    for thread in codex_threads():
        if not thread.get("ephemeral"):
            listed.add(thread["id"])
            yield codex_row(thread)
    # Review subagents are left out of the plain list, so they are asked for by kind. Failing to list them must not
    # hide the ordinary sessions, for example on a Codex that does not know the kind.
    try:
        found = list(codex_threads(sourceKinds=["subAgentReview"]))
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        logging.warning("Codex review subagents: %s", type(error).__name__)
        subagent_error = error_text(error)
        return
    subagent_error = None
    for thread in found:
        # A Codex that does not know the kind may ignore it and return the plain list. Such a thread must not be
        # taken for a subagent, because a subagent can be deleted in bulk.
        if (thread.get("source") == {"subAgent": "review"} and not thread.get("ephemeral")
                and thread["id"] not in listed):
            yield codex_row(thread) | {"subagent": "review"}


def error_text(error):
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


def codex_attached_threads(session_id):
    attached = {}
    for listed in codex_threads(attachedToThreadId=session_id):
        if listed.get("attachedToThreadId") != session_id:
            # Older servers may ignore an unknown filter. The plain delete still checks dependencies.
            return {}
        attached[listed["id"]] = listed
    return attached


def codex_read(session_id):
    return bridge("thread/read", threadId=session_id, includeTurns=False)["thread"]


def codex_saved_side_chats(session_id):
    side_chats = []
    for side_id in codex_attached_threads(session_id):
        thread = codex_read(side_id)
        if (thread["id"] != side_id or side_id == session_id or thread.get("ephemeral")
                or thread.get("attachedToThreadId") != session_id or thread.get("forkedFromId") != session_id
                or thread.get("threadSource") != "tui_side_chat"):
            raise RuntimeError(f"付随するスレッド（{side_id}）を確認してください。"
                               "この画面では親と一緒に削除できません。")
        side_chats.append({
            "id": side_id, "title": thread.get("name") or thread.get("preview") or "無題",
            "updated": thread["updatedAt"],
        })
    return side_chats


def codex_loaded():
    return {
        thread["id"]: {**codex_row(thread), "conversationEmpty": thread.get("conversationEmpty", False)}
        for thread in bridge("local/codex-loaded")
    }


def claude_row(session):
    return {
        "id": session.session_id, "provider": "claude",
        "title": session.custom_title or session.summary or "無題",
        "project": session.cwd or "", "branch": session.git_branch,
        "created": session.created_at, "updated": session.last_modified,
        "nativeActive": False,
        # Only sessions without an ordinary first prompt may contain no conversation.
        "emptyCandidate": session.first_prompt is None or session.first_prompt.startswith("/"),
    }


def list_sessions(provider):
    if provider == "codex":
        return list(codex_list())
    from claude_agent_sdk import list_sessions as sdk_list
    return [claude_row(session) for session in sdk_list()]


def latest_reply(provider, session_id):
    if provider == "codex":
        page = bridge("thread/turns/list", threadId=session_id, limit=12, itemsView="full")
        for turn in page["data"]:
            if turn["status"] != "completed":
                continue
            for item in reversed(turn["items"]):
                if item["type"] == "agentMessage" and item.get("text"):
                    return f"turn:{turn['id']}", (turn.get("completedAt") or 0) * 1000
        return None, None
    from claude_agent_sdk import get_session_messages
    messages = get_session_messages(session_id)
    for item in reversed(messages):
        if item.type != "assistant" or item.parent_tool_use_id:
            continue
        content = item.message.get("content", [])
        if isinstance(content, str) and content:
            return f"message:{item.uuid}", claude_message_time(session_id, item.uuid)
        if isinstance(content, list):
            texts = [block["text"] for block in content if block.get("type") == "text" and block.get("text")]
            if texts:
                return f"message:{item.uuid}", claude_message_time(session_id, item.uuid)
    if messages:
        return claude_compacted_reply(session_id, messages[-1].uuid)
    return None, None


def claude_compacted_reply(session_id, leaf_id):
    """Follow the SDK's conversation across compact boundaries without mixing branches."""
    UUID(session_id)
    for transcript in claude_transcripts(session_id):
        parents = {}
        boundaries = set()
        replies = {}
        with transcript.open("rb") as lines:
            for line in lines:
                try:
                    entry = json.loads(line)
                except ValueError:
                    # A partial line is harmless unless it breaks the parent chain.
                    continue
                if not isinstance(entry, dict) or entry.get("sessionId") != session_id:
                    continue
                uid = entry.get("uuid")
                if not isinstance(uid, str) or not uid or entry.get("isSidechain"):
                    continue
                if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
                    boundaries.add(uid)
                    parents[uid] = entry.get("logicalParentUuid")
                else:
                    parents[uid] = entry.get("parentUuid")
                if (entry.get("type") != "assistant" or entry.get("parent_tool_use_id")
                        or entry.get("isMeta") or entry.get("teamName")):
                    continue
                message = entry.get("message")
                if isinstance(message, dict) and message_text(message.get("content")):
                    replies[uid] = entry.get("timestamp")

        if leaf_id not in parents:
            continue
        uid = leaf_id
        compacted = False
        while isinstance(uid, str) and uid in parents:
            if compacted and uid in replies:
                timestamp = replies[uid]
                milliseconds = None
                if isinstance(timestamp, str):
                    milliseconds = int(datetime.fromisoformat(timestamp).timestamp() * 1000)
                return f"message:{uid}", milliseconds
            compacted = compacted or uid in boundaries
            uid = parents.pop(uid)  # Stop on broken links or cycles.
        break
    return None, None


def claude_transcripts(session_id):
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return (config / "projects").glob(f"*/{session_id}.jsonl")


def claude_conversation_empty(session_id):
    """Return True only when every saved file holds metadata or local commands alone."""
    UUID(session_id)
    transcripts = list(claude_transcripts(session_id))
    # The same ID can exist in several project folders; any conversation in one of them counts.
    return bool(transcripts) and all(claude_transcript_empty(transcript) for transcript in transcripts)


def claude_transcript_empty(transcript):
    with transcript.open("rb") as lines:
        for line in lines:
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                return False  # A partly written entry may be a message.
            if not isinstance(entry, dict):
                continue
            if entry.get("type") == "assistant":
                return False
            if entry.get("type") != "user" or entry.get("isMeta"):
                continue
            message = entry.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                if any(not isinstance(block, dict) or block.get("type") != "text"
                       or not isinstance(block.get("text"), str) for block in content):
                    return False
                content = "".join(block["text"] for block in content)
            if not isinstance(content, str) or not content.lstrip().startswith(CLAUDE_LOCAL_COMMAND_PREFIXES):
                return False
    return True


def claude_message_time(session_id, message_id):
    for transcript in claude_transcripts(session_id):
        with transcript.open("rb") as lines:
            needle = message_id.encode()
            for line in lines:
                if needle not in line:
                    continue
                try:
                    entry = json.loads(line)
                    if entry.get("uuid") == message_id and entry.get("timestamp"):
                        return int(datetime.fromisoformat(entry["timestamp"]).timestamp() * 1000)
                except (TypeError, ValueError):
                    continue
    return None


def message_text(content, internal_prefixes=()):
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
    if not isinstance(blocks, list):
        return None
    parts = [
        block["text"] for block in blocks if isinstance(block, dict)
        and block.get("type") == "text" and isinstance(block.get("text"), str)
        and block["text"].strip()
        and not block["text"].lstrip().startswith(internal_prefixes)
    ]
    return "\n\n".join(parts) or None


def codex_user_messages(session_id, page_size=3):
    cursor = None
    while True:
        page = bridge("thread/turns/list", threadId=session_id, limit=page_size, sortDirection="desc",
                      itemsView="full", cursor=cursor)
        for turn in page["data"]:
            for item in reversed(turn["items"]):
                if item["type"] == "userMessage":
                    text = message_text(item.get("content"))
                    if text is not None:
                        yield item["id"], text
        cursor = page.get("nextCursor")
        if cursor is None:
            return


def claude_user_messages(session_id):
    UUID(session_id)
    for transcript in claude_transcripts(session_id):
        with transcript.open("rb") as lines:
            for index, line in enumerate(lines):
                try:
                    entry = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if (not isinstance(entry, dict) or entry.get("type") != "user"
                        or any(entry.get(flag) for flag in ("isMeta", "isSidechain", "isCompactSummary", "teamName"))):
                    continue
                message = entry.get("message")
                if not isinstance(message, dict):
                    continue
                content = message.get("content")
                if isinstance(content, list) and any(
                    isinstance(block, dict) and block.get("type") == "tool_result" for block in content
                ):
                    continue
                text = message_text(content, CLAUDE_INTERNAL_PREFIXES)
                if text is None:
                    continue
                message_id = entry.get("uuid")
                if not isinstance(message_id, str) or not message_id:
                    message_id = f"line:{index}:{sha256(line).hexdigest()}"
                yield message_id, text
        return


def recent_user_messages(provider, session_id, limit):
    if provider == "codex":
        return list(islice(codex_user_messages(session_id, page_size=limit), limit))
    return list(reversed(deque(claude_user_messages(session_id), maxlen=limit)))


def latest_user_message(provider, session_id):
    messages = recent_user_messages(provider, session_id, limit=1)
    return messages[0][1] if messages else None


def user_message_by_id(provider, session_id, message_id):
    messages = codex_user_messages(session_id) if provider == "codex" else claude_user_messages(session_id)
    return next((text for current_id, text in messages if current_id == message_id), None)


def rename(provider, session_id, title):
    if provider == "codex":
        bridge("thread/name/set", threadId=session_id, name=title)
    else:
        from claude_agent_sdk import rename_session
        rename_session(session_id, title)


def delete(provider, session_id, saved_side_chat_ids=(), *, delete_before=None):
    if provider == "codex":
        params = {"threadId": session_id}
        if saved_side_chat_ids:
            params["savedSideChatIds"] = list(saved_side_chat_ids)
        if delete_before is not None:
            params["delete_before"] = delete_before
        bridge("thread/delete", **params)
    else:
        from claude_agent_sdk import delete_session
        delete_session(session_id)
