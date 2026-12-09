"""Run trace: every node, query, tool call and verdict, written as JSON."""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone


class Trace:
    def __init__(self, file_path: str):
        self.t0 = time.perf_counter()
        self.started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.file_path = file_path
        self.events: list[dict] = []

    def log(self, event: dict) -> None:
        self.events.append({"t_s": round(time.perf_counter() - self.t0, 2), **event})

    def node(self, name: str, **detail) -> None:
        self.log({"kind": "node", "node": name, **detail})

    def to_dict(self, result: dict) -> dict:
        return {
            "file": self.file_path,
            "started_utc": self.started,
            "duration_s": round(time.perf_counter() - self.t0, 2),
            "result": result,
            "events": self.events,
        }

    def write(self, path: str, result: dict) -> None:
        with open(path, "w") as f:
            json.dump(self.to_dict(result), f, indent=2, default=str)
