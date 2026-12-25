"""Averiguar el chat del usuario a partir de lo que ha escrito a su bot."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class PrivateChat:
    chat_id: str
    name: str


def find_private_chat(updates: Iterable[Mapping[str, Any]]) -> PrivateChat | None:
    """El último chat privado que ha escrito al bot; nunca un grupo."""
    found = None
    for update in updates:
        message = update.get("message")
        chat = message.get("chat") if isinstance(message, dict) else None
        if isinstance(chat, dict) and chat.get("type") == "private" and "id" in chat:
            name = chat.get("first_name") or chat.get("username") or "sin nombre"
            found = PrivateChat(str(chat["id"]), str(name))
    return found
