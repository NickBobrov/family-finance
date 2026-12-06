import argparse
import os
import secrets
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
RUNTIME = PROJECT / ".local"
POSTGRES_BIN = RUNTIME / "postgresql" / "pgsql" / "bin"
DATABASE_DATA = RUNTIME / "postgresql-data"
DATABASE_PASSWORD = RUNTIME / "postgresql-password"
DATABASE_NAME = "family_finance"
DATABASE_PORT = "55432"


def postgres(command, *args, **kwargs):
    return subprocess.run(
        [str(POSTGRES_BIN / f"{command}.exe"), *map(str, args)],
        cwd=PROJECT,
        creationflags=subprocess.CREATE_NO_WINDOW,
        check=True,
        **kwargs,
    )


def manage(*args, env):
    subprocess.run(
        [sys.executable, "-u", str(PROJECT / "manage.py"), *args],
        cwd=PROJECT,
        env=env,
        check=True,
    )


def database_password():
    if not DATABASE_PASSWORD.exists():
        if (DATABASE_DATA / "PG_VERSION").exists():
            raise SystemExit("Нужен файл пароля существующей базы .local/postgresql-password.")
        DATABASE_PASSWORD.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    return DATABASE_PASSWORD.read_text(encoding="utf-8").strip()


def start_database():
    if not (DATABASE_DATA / "PG_VERSION").exists():
        postgres(
            "initdb",
            "-D", DATABASE_DATA,
            "-U", DATABASE_NAME,
            "--encoding=UTF8",
            "--locale=C",
            "--auth=scram-sha-256",
            f"--pwfile={DATABASE_PASSWORD}",
        )

    try:
        postgres("pg_ctl", "status", "-D", DATABASE_DATA, capture_output=True)
    except subprocess.CalledProcessError:
        postgres(
            "pg_ctl", "start", "-D", DATABASE_DATA,
            "-l", RUNTIME / "postgresql.log",
            "-o", f"-h 127.0.0.1 -p {DATABASE_PORT}",
            "-w",
        )
        return True
    return False


def prepare_database(env):
    exists = postgres(
        "psql",
        "-h", env["POSTGRES_HOST"],
        "-p", DATABASE_PORT,
        "-U", DATABASE_NAME,
        "-d", "postgres",
        "-Atc", "SELECT 1 FROM pg_database WHERE datname = 'family_finance'",
        env=env,
        capture_output=True,
        text=True,
    )
    if exists.stdout.strip() != "1":
        postgres(
            "createdb",
            "-h", env["POSTGRES_HOST"],
            "-p", DATABASE_PORT,
            "-U", DATABASE_NAME,
            DATABASE_NAME,
            env=env,
        )
    manage("migrate", "--noinput", env=env)


def main():
    parser = argparse.ArgumentParser(description="Запуск семейного бюджета на Windows.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--create-first-member", action="store_true", help="Создать первого участника.")
    modes.add_argument("--check", action="store_true", help="Проверить проект и выполнить тесты.")
    options = parser.parse_args()

    if os.name != "nt" or not (POSTGRES_BIN / "pg_ctl.exe").is_file():
        raise SystemExit("Для этого запуска нужны локальные бинарные файлы PostgreSQL в .local/postgresql/pgsql.")

    password = database_password()
    env = os.environ.copy()
    env.update(
        DJANGO_DEBUG="1",
        POSTGRES_HOST="127.0.0.1",
        POSTGRES_PORT=DATABASE_PORT,
        POSTGRES_DB=DATABASE_NAME,
        POSTGRES_USER=DATABASE_NAME,
        POSTGRES_PASSWORD=password,
        PGPASSWORD=password,
    )

    own_database = start_database()
    try:
        prepare_database(env)
        if options.check:
            manage("check", env=env)
            manage("makemigrations", "--check", "--dry-run", env=env)
            manage("collectstatic", "--noinput", "--verbosity", "0", env=env)
            manage("test", env=env)
            return

        if options.create_first_member:
            manage("create_first_member", env=env)
        manage("runserver", "127.0.0.1:8000", "--noreload", env=env)
    except KeyboardInterrupt:
        pass
    finally:
        if own_database:
            postgres("pg_ctl", "stop", "-D", DATABASE_DATA, "-m", "fast", "-w")


if __name__ == "__main__":
    main()
