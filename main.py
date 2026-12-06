"""Uvicorn entrypoint for WebPilot AI."""

import uvicorn

from webpilot.config import settings


def main() -> None:
    uvicorn.run(
        "webpilot.server:app",
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    main()
