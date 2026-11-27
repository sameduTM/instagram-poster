"""Entrypoint for the standalone scheduled-post worker container."""

import logging

import db
from scheduler import run_scheduler


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    db.init_db()
    run_scheduler()
