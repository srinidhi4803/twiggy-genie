from dataclasses import dataclass, field
from typing import Protocol

from backend.genie.schemas import UsageMetrics


class ModelError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ModelToolCall:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ModelToolResult:
    id: str
    name: str
    data: dict


@dataclass(frozen=True)
class ModelReply:
    text: str | None = None
    calls: tuple[ModelToolCall, ...] = field(default_factory=tuple)


class ModelSession(Protocol):
    async def next_reply(self) -> ModelReply: ...

    def submit_results(
        self,
        results: list[ModelToolResult],
    ) -> None: ...

    def usage(self) -> UsageMetrics: ...
