from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "MashCut"
APP_VERSION = "1.0.0"
DEFAULT_PORT = 8765


class Paths:
    """All mutable state lives under one data directory."""

    def __init__(self, root: Path, data_dir: str | os.PathLike[str] | None = None):
        self.root = Path(root).resolve()
        self.data = Path(data_dir).expanduser().resolve() if data_dir else self.root / "data"
        self.library = self.data / "library"
        self.outputs = self.data / "outputs"
        self.thumbs = self.data / "thumbs"
        self.audio = self.data / "audio"
        self.tmp = self.data / "tmp"
        self.logs = self.data / "logs"
        self.db = self.data / "mashcut.db"
        self.demo_clips = self.root / "demo" / "clips"
        self.assets_audio = self.root / "assets" / "audio_library"
        self.static = Path(__file__).resolve().parent / "static"

    def ensure(self) -> None:
        for directory in (self.data, self.library, self.outputs, self.thumbs, self.audio, self.tmp, self.logs):
            directory.mkdir(parents=True, exist_ok=True)

    def abs(self, relative: str | None) -> Path:
        if not relative:
            return self.data
        return self.data / Path(relative)

    def rel(self, path: Path) -> str:
        return Path(path).resolve().relative_to(self.data.resolve()).as_posix()
