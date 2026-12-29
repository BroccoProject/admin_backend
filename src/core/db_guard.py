import os

from sqlalchemy.engine import make_url

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
FLAG = "ALLOW_REMOTE_MIGRATION"


def is_local(url: str) -> bool:
    return make_url(url).host in LOCAL_HOSTS


def require_local(url: str) -> None:
    """Stop a migration that would change the live database, unless asked for on purpose."""
    if is_local(url) or os.getenv(FLAG) == "yes":
        return
    raise SystemExit(
        f"Refusing to migrate {make_url(url).host}: it is not a local database.\n"
        f"Use 'uv run scripts/dev.py db' for the local one. "
        f"To change the live database on purpose, set {FLAG}=yes."
    )
