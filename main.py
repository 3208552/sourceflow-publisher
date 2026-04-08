from __future__ import annotations

import uvicorn

from app.api.main import app
from app.core.settings import get_settings


if __name__ == "__main__":
    settings = get_settings()
    uvicorn.run(app, host=settings.backend_host, port=settings.backend_port)
