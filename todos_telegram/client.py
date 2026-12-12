import json
import os
from pathlib import Path

from telethon import TelegramClient, utils


CONFIG_PATH = Path(os.environ.get(
    "TODOS_TELEGRAM_CONFIG",
    str(Path.home() / ".config/todos-manager/telegram.json"),
))
STATE_DIR = Path(os.environ.get(
    "TODOS_TELEGRAM_STATE",
    str(Path.home() / ".local/state/todos-manager/telegram"),
))


def make_client() -> TelegramClient:
    os.umask(0o077)
    config = json.loads(CONFIG_PATH.read_text())
    STATE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    STATE_DIR.chmod(0o700)
    return TelegramClient(
        str(STATE_DIR / "account"),
        int(config["api_id"]),
        config["api_hash"],
        device_model="Todo Manager",
        app_version="0.1.0",
        connection_retries=2,
        request_retries=2,
        timeout=15,
        flood_sleep_threshold=0,
    )


def peer(value: str):
    if value == "me":
        return "me"
    return int(value) if value.lstrip("-").isdigit() else value


def make_readonly_client() -> TelegramClient:
    """Reuse local authorization in memory without locking the MCP session."""
    import sqlite3
    from telethon.crypto import AuthKey
    from contextlib import closing
    from telethon.sessions import MemorySession

    path = STATE_DIR / "account.session"
    if not path.is_file():
        raise RuntimeError("Telegram: нужен вход через telegram-todos-login")
    session = MemorySession()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT dc_id,server_address,port,auth_key FROM sessions").fetchone()
        # Telethon 1.x MemorySession uses five fields for each cached peer.
        session._entities.update(db.execute("SELECT id, hash, username, phone, name FROM entities"))
    if not row or not row[3]:
        raise RuntimeError("Нет сохранённой Telegram-сессии")
    session.set_dc(row[0], row[1], row[2])
    session.auth_key = AuthKey(row[3])
    config = json.loads(CONFIG_PATH.read_text())
    return TelegramClient(
        session, int(config["api_id"]), config["api_hash"],
        connection_retries=2, request_retries=2, timeout=15, flood_sleep_threshold=0,
    )


def serialize_reaction(reaction) -> dict:
    if hasattr(reaction, "emoticon"):
        return {"type": "emoji", "emoji": reaction.emoticon}
    if hasattr(reaction, "document_id"):
        return {"type": "custom_emoji", "document_id": str(reaction.document_id)}
    return {"type": "paid" if type(reaction).__name__ == "ReactionPaid" else "unknown"}


def serialize_peer_reaction(reaction) -> dict:
    return {
        "actor_id": str(utils.get_peer_id(reaction.peer_id)),
        "reaction": serialize_reaction(reaction.reaction),
        "at": reaction.date.isoformat() if reaction.date else None,
        "own": bool(getattr(reaction, "my", False)),
    }


def serialize_reactions(value) -> dict:
    if value is None:
        return {"counts": [], "recent": [], "recent_complete": True, "partial": False}
    counts = [
        {"reaction": serialize_reaction(r.reaction), "count": r.count,
         "chosen_by_me": r.chosen_order is not None}
        for r in value.results
    ]
    recent = [serialize_peer_reaction(r) for r in (value.recent_reactions or [])]
    # Counts alone never identify the person who reacted. A shortened snapshot
    # must not be treated as the full set of reactions, including removals.
    complete = not value.min and all(
        c["reaction"]["type"] != "paid" and
        sum(r["reaction"] == c["reaction"] for r in recent) == c["count"]
        for c in counts
    )
    return {"counts": counts, "recent": recent, "recent_complete": complete,
            "partial": bool(value.min), "can_see_list": bool(value.can_see_list)}


async def read_message_reactions(connection, chat_id: str, message_id: int) -> dict:
    if message_id <= 0:
        raise ValueError("message_id должен быть положительным")
    input_peer = await connection.get_input_entity(peer(chat_id))
    message = await connection.get_messages(peer(chat_id), ids=message_id)
    if message is None:
        raise ValueError("Сообщение не найдено в указанном чате")
    # Non-channel message IDs may be account-wide. Reject another dialog's
    # message rather than accidentally attaching its reaction as evidence.
    expected_id = (await connection.get_me()).id if chat_id == "me" else utils.get_peer_id(input_peer)
    if message.chat_id != expected_id:
        raise ValueError("Сообщение не принадлежит указанному чату")
    result = serialize_message(message)
    reactions = result["reactions"]
    # The recent actors usually cover private chats. Fetch a bounded actor list
    # only when necessary; never infer identities from aggregate counts.
    if reactions["counts"] and not reactions["recent_complete"]:
        from telethon.tl.functions.messages import GetMessageReactionsListRequest
        try:
            actors = await connection(GetMessageReactionsListRequest(
                peer=input_peer, id=message_id, limit=100,
            ))
            reactions["actors"] = [serialize_peer_reaction(r) for r in actors.reactions]
            reactions["actors_complete"] = (
                not actors.next_offset and len(actors.reactions) >= actors.count
            )
        except Exception as exc:
            reactions["actors_complete"] = False
            reactions["actor_lookup_error"] = type(exc).__name__
    return result


def serialize_message(message) -> dict:
    result = {
        "id": message.id,
        "chat_id": message.chat_id,
        "sender_id": message.sender_id,
        "outgoing": bool(message.out),
        "date": message.date.isoformat() if message.date else None,
        "edited_at": message.edit_date.isoformat() if message.edit_date else None,
        "text": message.raw_text or "",
        "reply_to_message_id": message.reply_to_msg_id,
        "has_media": message.media is not None,
        "reactions": serialize_reactions(getattr(message, "reactions", None)),
    }
    sender = message.sender
    if sender:
        result["sender_name"] = utils.get_display_name(sender)
    return result
