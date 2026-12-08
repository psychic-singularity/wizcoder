"""Estimate repository prompt size with a model-specific input budget."""

import re
from dataclasses import dataclass

from langchain_core.messages import HumanMessage

PARTS = re.compile(r"\w+|[^\w\s]|\s+", re.UNICODE)
SYSTEM_AND_SCHEMA_TOKENS = 512


def estimate_tokens(text):
    return sum((len(part.encode("utf-8")) + 3) // 4 for part in PARTS.findall(str(text)))


def message_tokens(message):
    return 8 + estimate_tokens(message.content)


def prefix_within(text, tokens):
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if estimate_tokens(text[:middle]) <= tokens:
            low = middle
        else:
            high = middle - 1
    return text[:low]


@dataclass(frozen=True)
class ContextBudget:
    history_tokens: int

    @classmethod
    def for_model(cls, model, window=None):
        profile = getattr(model, "profile", None) or {}
        if not isinstance(profile, dict):
            profile = {}
        window = window or getattr(model, "num_ctx", None) or profile.get("max_input_tokens") or 8192
        if not isinstance(window, int) or window < 2048:
            raise ValueError("Context window must be at least 2048 tokens.")
        output = next((value for value in (
            getattr(model, "num_predict", None), getattr(model, "max_tokens", None),
            getattr(model, "max_output_tokens", None),
        ) if isinstance(value, int) and value > 0), 2048)
        reserve = min(output, window // 2)
        return cls(min(window * 85 // 100, window - reserve) - SYSTEM_AND_SCHEMA_TOKENS)

    def compact(self, messages, *, force=False):
        if not messages:
            return []
        if not force and sum(map(message_tokens, messages)) <= self.history_tokens:
            return list(messages)

        summary_tokens = min(480, self.history_tokens // 4)
        remaining = self.history_tokens - summary_tokens
        recent = []
        for message in reversed(messages):
            if remaining < 32 or (force and len(recent) >= 8):
                break
            cost = message_tokens(message)
            if cost > remaining:
                if not recent:
                    text = prefix_within(str(message.content), remaining - 24) + "\n[truncated]"
                    recent.append(message.model_copy(update={"content": text}))
                break
            recent.append(message)
            remaining -= cost

        old = messages[:len(messages) - len(recent)]
        if not old:
            return list(reversed(recent))
        goals = [
            str(message.content).removeprefix("Earlier session context:\n")
            for message in old if isinstance(message, HumanMessage)
            and not str(message.content).startswith("Tool result (")
        ]
        if goals:
            summary = prefix_within("\n".join(goals[-4:]), summary_tokens - 32)
            recent.append(HumanMessage(content=f"Earlier session context:\n{summary}"))
        return list(reversed(recent))
