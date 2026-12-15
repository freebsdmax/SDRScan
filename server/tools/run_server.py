"""Launcher used by the PyInstaller build of the Windows server."""
from __future__ import annotations

from app import config
from app.main import app

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.HOST, port=config.PORT, log_level="warning")
