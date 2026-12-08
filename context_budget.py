"""Bound the repository agent's prompt and preserve recent task context."""

from langchain_core.messages import HumanMessage


def compact_history(messages, *, budget=24_000, force=False):
    if not messages:
        return []
    def size(message):
        return len(str(message.content)) + 32

    if not force and sum(map(size, messages)) <= budget:
        return list(messages)
    limit = budget - 2000
    recent = []
    for message in reversed(messages):
        if limit < 256 or (force and len(recent) >= 8):
            break
        cost = size(message)
        if cost > limit:
            # Keep action or result provenance ahead of its truncated content.
            content = str(message.content)
            recent.append(message.model_copy(update={"content": content[:limit - 80] + "\n[truncated]"}))
            break
        recent.append(message)
        limit -= cost
    old = messages[:len(messages) - len(recent)]
    if not old:
        return list(reversed(recent))
    earlier = []
    for message in old:
        if isinstance(message, HumanMessage):
            text = str(message.content)
            if not text.startswith("Tool result ("):
                earlier.append(text.removeprefix("Earlier session context:\n")[:400])
    summary = "\n".join(earlier[-4:])
    return [
        HumanMessage(content=f"Earlier session context:\n{summary}\n"
                     "Inspect the current draft and rerun tests when in doubt."),
        *reversed(recent),
    ]
