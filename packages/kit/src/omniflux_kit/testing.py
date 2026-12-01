# Copyright (c) 2026 Anexa Digital. Proprietary and confidential; see LICENSE.
"""What a test of a system that uses the kit needs: fake HTTP destinations on `httpx2.MockTransport` and the spans
a level keeps. No `respx` nor `pytest-httpx` (they only know httpx)."""

import json as jsonlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

import httpx2
import logfire
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from omniflux_kit import observability
from omniflux_kit.observability import Level, LevelSampler

type Handler = Callable[[httpx2.Request], httpx2.Response]


def respond(
    status: int = 200,
    *,
    json: Any = None,
    text: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> httpx2.Response:
    if json is not None:
        return httpx2.Response(status, text=jsonlib.dumps(json), headers={"Content-Type": "application/json",
                                                                            **(headers or {})})  # fmt: skip
    return httpx2.Response(status, text=text or "", headers=dict(headers or {}))


class RecordingTransport(httpx2.MockTransport):
    """A fake destination that keeps every request it was sent."""

    def __init__(self, handler: Handler) -> None:
        self.requests: list[httpx2.Request] = []

        def recorded(request: httpx2.Request) -> httpx2.Response:
            request.read()
            self.requests.append(request)
            return handler(request)

        super().__init__(recorded)


def failing(error: type[httpx2.RequestError], message: str = "simulated") -> Handler:
    """A handler that raises a network error (`httpx2.ConnectError`: never left; `httpx2.ReadTimeout`: left)."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error(message, request=request)

    return handler


class Captured:
    """The spans a level kept, read when asked (they arrive as they end)."""

    def __init__(self, exporter: InMemorySpanExporter) -> None:
        self._exporter = exporter

    def all(self) -> tuple[ReadableSpan, ...]:
        return tuple(self._exporter.get_finished_spans())

    def names(self) -> list[str]:
        return [span.name for span in self.all()]

    def tiers(self) -> list[str | None]:
        return [str((span.attributes or {}).get(observability.TIER)) if span.attributes and observability.TIER in
                span.attributes else None for span in self.all()]  # fmt: skip

    def __len__(self) -> int:
        return len(self.all())

    def clear(self) -> None:
        self._exporter.clear()


@contextmanager
def spans(level: Level) -> Iterator[Captured]:
    """Configures Logfire for a test with the level sampler at `level` and yields what it keeps. Nothing leaves the
    machine."""
    exporter = InMemorySpanExporter()
    previous = observability.BOOK.base
    observability.BOOK.replace((), base=level)
    logfire.configure(
        send_to_logfire=False,
        console=False,
        additional_span_processors=[SimpleSpanProcessor(exporter)],
        sampling=logfire.SamplingOptions(head=LevelSampler()),
        inspect_arguments=False,
    )
    try:
        yield Captured(exporter)
    finally:
        observability.BOOK.replace((), base=previous)
        exporter.clear()
