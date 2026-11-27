"""Initialize the shared database before the web and worker services start."""

import db


if __name__ == "__main__":
    db.init_db()
