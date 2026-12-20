"""Entry point: python -m lanbot"""

from __future__ import annotations

import logging
import sys

from . import db
from .bot import LanBot
from .config import Config, ConfigError


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = Config.from_env()
    except ConfigError as exc:
        logging.error("Configuration error: %s", exc)
        return 2
    conn = db.connect(config.db_path)
    bot = LanBot(config, conn)
    bot.run(config.token, log_handler=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
