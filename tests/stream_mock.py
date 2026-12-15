"""Fake streaming chat completion for RAG tests (service.py reads with stream=True)."""
from types import SimpleNamespace as NS


class FakeStream:
    def __init__(self, text=None, finish_reason='stop'):
        events = []
        if text:
            events.append(NS(choices=[NS(delta=NS(content=text, refusal=None), finish_reason=None)]))
        events.append(NS(choices=[NS(delta=NS(content=None, refusal=None), finish_reason=finish_reason)]))
        self.events = events

    def __enter__(self):
        return iter(self.events)

    def __exit__(self, *exc):
        return False


def stream(text):
    return FakeStream(text)


def empty():
    """Stream that ends without content or a stop reason."""
    return FakeStream(None, finish_reason=None)
