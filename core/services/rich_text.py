"""Convert Slack rich text into the message format used by the bot."""

from __future__ import annotations

_LIST_BULLET = "•"


def _style_wrap(text: str, style: dict | None) -> str:
    if not text or not style:
        return text
    if style.get("code"):
        text = f"`{text}`"
    if style.get("bold"):
        text = f"*{text}*"
    if style.get("italic"):
        text = f"_{text}_"
    if style.get("strike"):
        text = f"~{text}~"
    return text


def _element_to_text(el: dict) -> str:
    kind = el.get("type")
    if kind == "text":
        return _style_wrap(el.get("text") or "", el.get("style"))
    if kind == "link":
        url = el.get("url") or ""
        label = el.get("text")
        if not url:
            return label or ""
        return f"<{url}|{label}>" if label else f"<{url}>"
    if kind == "emoji":
        name = el.get("name")
        return f":{name}:" if name else ""
    if kind == "user":
        uid = el.get("user_id")
        return f"<@{uid}>" if uid else ""
    if kind == "channel":
        cid = el.get("channel_id")
        return f"<#{cid}>" if cid else ""
    if kind == "usergroup":
        gid = el.get("usergroup_id")
        return f"<!subteam^{gid}>" if gid else ""
    if kind == "broadcast":
        rng = el.get("range")
        return f"<!{rng}>" if rng else ""
    return el.get("text") or ""


def _join_elements(elements: list | None) -> str:
    return "".join(_element_to_text(el) for el in elements or [] if isinstance(el, dict))


def rich_text_to_mrkdwn(doc: dict | None) -> str:
    if not doc or not isinstance(doc, dict):
        return ""

    parts: list[str] = []
    for block in doc.get("elements") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "rich_text_section":
            parts.append(_join_elements(block.get("elements")))
        elif kind == "rich_text_quote":
            body = _join_elements(block.get("elements"))
            parts.append("\n".join(f"> {line}" for line in body.split("\n")) if body else "")
        elif kind == "rich_text_preformatted":
            body = _join_elements(block.get("elements"))
            parts.append(f"```\n{body}\n```" if body else "")
        elif kind == "rich_text_list":
            ordered = block.get("style") == "ordered"
            items: list[str] = []
            for i, item in enumerate(block.get("elements") or [], start=1):
                if not isinstance(item, dict):
                    continue
                body = _join_elements(item.get("elements"))
                marker = f"{i}." if ordered else _LIST_BULLET
                items.append(f"{marker} {body}")
            parts.append("\n".join(items))
        else:
            parts.append(_join_elements(block.get("elements")))

    return "\n".join(p for p in parts if p)
