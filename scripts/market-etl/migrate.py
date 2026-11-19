"""Upgrade the configured local database; never print its connection string."""
import os
from pathlib import Path
import sys

from alembic import command
from alembic.config import Config

repo = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(repo / "backend"))
from app.core.config import Settings  # noqa: E402

os.chdir(repo / "backend")
config = Config("alembic.ini")
config.set_main_option("sqlalchemy.url", Settings().database_url.replace("%", "%%"))
command.upgrade(config, "head")
print("Market schema upgraded to the current Alembic head.")
