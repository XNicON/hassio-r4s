"""Own sequential application exchanges and their pending notifications"""

import asyncio


class ProtocolSession:
    """Keep response correlation inside a single sequential protocol channel"""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.events: dict[tuple[str, str], asyncio.Event] = {}
        self.operations: dict[tuple[str, str], str] = {}
        self.payloads: dict[tuple[str, str], list[str]] = {}

    def end(self) -> None:
        """
        Wake exchanges when the transport generation ends
        """
        for event in self.events.values():
            event.set()
