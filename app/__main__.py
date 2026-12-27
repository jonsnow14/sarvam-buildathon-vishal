"""Start the app on the loopback address from settings."""

import uvicorn

from app.main import create_app
from app.settings import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
