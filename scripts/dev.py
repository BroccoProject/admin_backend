"""Runs the admin panel on this computer, against local databases only.

    uv run scripts/dev.py            start the databases, the server and the worker
    uv run scripts/dev.py db         only start and update the databases
    uv run scripts/dev.py test       run the tests on separate test databases
    uv run scripts/dev.py backup     save both databases to a file
    uv run scripts/dev.py stop       stop the databases

Nothing here reads .env, so the live database cannot be reached.
"""
import datetime
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.getenv("BROCCO_HOME") or Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local/share") / "brocco")
PORT = os.getenv("BROCCO_DB_PORT", "5434")
# 7e3e6f42e1c5 is the last migration that ran on the live database before this script existed.
BASELINE = "7e3e6f42e1c5"
LOGIN = ("admin@brocco.local", "brocco-local")


def pg(tool: str) -> str:
    """Path of a Postgres program: from PATH, or the newest one installed on Windows."""
    if found := shutil.which(tool):
        return found
    installed = Path("C:/Program Files/PostgreSQL").glob(f"*/bin/{tool}.exe")
    newest = sorted(installed, key=lambda p: float(p.parts[-3]))
    if not newest:
        sys.exit("Postgres is not installed. Get it from https://www.postgresql.org/download/")
    return str(newest[-1])


def run(*args, env=None, quiet=False, check=True) -> str:
    out = subprocess.run(args, cwd=ROOT, env=env, text=True, stdin=subprocess.DEVNULL, encoding="utf-8",
                         stdout=subprocess.PIPE if quiet else None, stderr=subprocess.STDOUT if quiet else None)
    if check and out.returncode:
        sys.exit(f"Failed: {' '.join(map(str, args[:4]))}\n{out.stdout or ''}")
    return out.stdout or ""


def sql(statement: str, database: str = "postgres") -> str:
    return run(pg("psql"), "-h", "127.0.0.1", "-p", PORT, "-U", "brocco", "-d", database,
               "-v", "ON_ERROR_STOP=1", "-qtAc", statement, quiet=True).strip()


def environment(suffix: str = "") -> dict:
    url = f"postgresql+asyncpg://brocco@127.0.0.1:{PORT}/"
    return {
        **os.environ,
        "BROCCO_ENV": "local",
        "BROCCO_HOME": str(HOME),
        "DATABASE_URL": f"{url}brocco{suffix}",
        "DATABASE_URL_ADMIN": f"{url}brocco_admin{suffix}",
        "FRONTEND_URL": "http://localhost:4200",
        "BACKEND_URL": "http://localhost:8000",
        "JWT_SECRET_KEY": "local-only-key-that-protects-nothing-important",
        # A local session can stay open for a week, there is nobody else on this computer's address.
        "JWT_EXPIRE_MINUTES": "10080",
        "PYTHONUTF8": "1",
        "PYTHONPATH": str(ROOT / "src"),
    }


def start_postgres() -> None:
    data = HOME / "postgres"
    if not (data / "PG_VERSION").exists():
        print(f"Creating a local database in {data}")
        data.parent.mkdir(parents=True, exist_ok=True)
        run(pg("initdb"), "-D", str(data), "-U", "brocco", "-A", "trust", "-E", "UTF8", "--locale=C", quiet=True)
    if subprocess.run([pg("pg_ctl"), "-D", str(data), "status"], capture_output=True).returncode:
        # Only reachable from this computer. Output goes to a file, or pg_ctl would keep our pipe open.
        with open(HOME / "postgres-start.log", "w") as log:
            subprocess.run([pg("pg_ctl"), "-D", str(data), "-l", str(HOME / "postgres.log"), "-w", "-o",
                            f"-p {PORT} -c listen_addresses=127.0.0.1", "start"],
                           stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=True)


def migrate(suffix: str = "") -> None:
    env = environment(suffix)
    for name in (f"brocco{suffix}", f"brocco_admin{suffix}"):
        if not sql(f"SELECT 1 FROM pg_database WHERE datname = '{name}'"):
            sql(f'CREATE DATABASE "{name}"')
    alembic = [sys.executable, "-m", "alembic"]
    if not sql("SELECT to_regclass('public.recipes')", f"brocco{suffix}"):
        run(pg("psql"), "-h", "127.0.0.1", "-p", PORT, "-U", "brocco", "-d", f"brocco{suffix}", "-q",
            "-v", "ON_ERROR_STOP=1", "-1", "-f", str(ROOT / "alembic/local_baseline.sql"), quiet=True)
        run(*alembic, "stamp", BASELINE, env=env, quiet=True)
    both = [subprocess.Popen([*alembic, *extra, "upgrade", "head"], cwd=ROOT, env=env, text=True, encoding="utf-8",
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for extra in ((), ("-c", "alembic_admin.ini"))]
    for process, output in [(p, p.communicate()[0]) for p in both]:
        if process.returncode:
            sys.exit(f"The database update failed:\n{output}")


def prepare_test_databases() -> None:
    """Built from scratch whenever a migration changed. The tests empty the tables themselves."""
    files = sorted([*ROOT.glob("alembic*/versions/*.py"), ROOT / "alembic/local_baseline.sql"])
    version = hashlib.md5(b"".join(f.read_bytes() for f in files)).hexdigest()
    if sql("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = 'brocco_test'") == version:
        return
    for name in ("brocco_test", "brocco_admin_test"):
        sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    migrate("_test")
    sql(f"COMMENT ON DATABASE brocco_test IS '{version}'")


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if command == "stop":
        run(pg("pg_ctl"), "-D", str(HOME / "postgres"), "-m", "fast", "stop")
        return
    start_postgres()
    if command == "test":
        prepare_test_databases()
        sys.exit(subprocess.run([sys.executable, "-m", "pytest", *sys.argv[2:]], cwd=ROOT,
                                env=environment("_test")).returncode)
    if command == "backup":
        folder = HOME / "backups"
        folder.mkdir(exist_ok=True)
        stamp = re.sub(r"\D", "", datetime.datetime.now().isoformat())[:14]
        for name in ("brocco", "brocco_admin"):
            run(pg("pg_dump"), "-h", "127.0.0.1", "-p", PORT, "-U", "brocco", "-Fc", "-f",
                str(folder / f"{stamp}-{name}.dump"), name)
        print(f"Saved to {folder}")
        return
    migrate()
    env = environment()
    if sql("SELECT count(*) FROM admin_profiles", "brocco_admin") == "0":
        run(sys.executable, "scripts/create_admin.py", "--email", LOGIN[0], "--password", LOGIN[1], env=env, quiet=True)
    # Also when a list has grown. The mark on the table says which lists were added last.
    version = hashlib.md5(b"".join(f.read_bytes() for f in sorted((ROOT / "src/data").iterdir()))).hexdigest()
    if sql("SELECT obj_description('ingredients'::regclass)", "brocco") != version:
        run(sys.executable, "scripts/add_starting_lists.py", env=env, quiet=True)
        sql(f"COMMENT ON TABLE ingredients IS '{version}'", "brocco")
    print(f"Local databases are ready on port {PORT}. Panel login: {LOGIN[0]} / {LOGIN[1]}")
    if command == "serve":
        # The worker adds recipes in the background. It is a second program, so a slow AI answer never blocks the panel.
        worker = subprocess.Popen([sys.executable, "src/worker.py"], cwd=ROOT, env=env, stdin=subprocess.DEVNULL)
        try:
            subprocess.run([sys.executable, "-m", "uvicorn", "main:app", "--app-dir", "src", "--host", "127.0.0.1",
                            "--port", "8000", *sys.argv[2:]], cwd=ROOT, env=env)
        except KeyboardInterrupt:
            pass
        finally:
            worker.terminate()
    elif command != "db":
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
