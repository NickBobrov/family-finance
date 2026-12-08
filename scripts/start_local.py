import argparse
import os
import secrets
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from zoneinfo import ZoneInfo

PROJECT = Path(__file__).resolve().parents[1]
RUNTIME = PROJECT / ".local"
POSTGRES_BIN = RUNTIME / "postgresql" / "pgsql" / "bin"
DATABASE_DATA = RUNTIME / "postgresql-data"
DATABASE_PASSWORD = RUNTIME / "postgresql-password"
DATABASE_NAME = "family_finance"
DATABASE_PORT = "55432"
BACKUPS = RUNTIME / "backups"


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


def connection_args(env):
    return "-h", env["POSTGRES_HOST"], "-p", env["POSTGRES_PORT"], "-U", env["POSTGRES_USER"], "-w"


def database_exists(env):
    exists = postgres(
        "psql",
        *connection_args(env),
        "-d", "postgres",
        "-Atc", "SELECT 1 FROM pg_database WHERE datname = 'family_finance'",
        env=env,
        capture_output=True,
        text=True,
    )
    return exists.stdout.strip() == "1"


def backup_database(env, label):
    BACKUPS.mkdir(exist_ok=True)
    destination = BACKUPS / f"{label}-{uuid.uuid4().hex[:12]}.dump"
    temporary = destination.with_suffix(".tmp")
    try:
        postgres("pg_dump", *connection_args(env), "-Fc", "-f", temporary, env["POSTGRES_DB"], env=env, timeout=120)
        postgres("pg_restore", "--list", temporary, capture_output=True, timeout=30)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Резервная копия сохранена в {destination}")
    return destination


def backup_daily(env, stop):
    timezone = ZoneInfo(env.get("FAMILY_TIME_ZONE", "Europe/Moscow"))
    while not stop.is_set():
        label = f"daily-{datetime.now(timezone):%Y-%m-%d}"
        delay = 3600
        try:
            if not any(BACKUPS.glob(f"{label}-*.dump")):
                backup_database(env, label)
        except (OSError, subprocess.SubprocessError):
            print("Не удалось создать ежедневную копию. Следующая попытка через минуту.", file=sys.stderr)
            delay = 60
        stop.wait(delay)


def verify_backup(env, source):
    source = source.resolve(strict=True)
    temporary_db = "verify_family_finance_" + uuid.uuid4().hex[:12]
    args = connection_args(env)
    postgres("createdb", *args, "-T", "template0", temporary_db, env=env)
    try:
        postgres("pg_restore", *args, "--exit-on-error", "--no-owner", "--no-acl", "-d", temporary_db, source, env=env)
        restored = dict(env, POSTGRES_DB=temporary_db)
        manage("migrate", "--noinput", env=restored)
        manage("check", env=restored)
        print("Копия восстановлена и проверена в отдельной базе.")
    finally:
        postgres("dropdb", *args, temporary_db, env=env)


def prepare_database(env):
    if database_exists(env):
        try:
            manage("migrate", "--check", env=env)
        except subprocess.CalledProcessError:
            backup_database(env, "before-migration")
    else:
        postgres("createdb", *connection_args(env), DATABASE_NAME, env=env)
    manage("migrate", "--noinput", env=env)


def check_application(env):
    test_env = dict(env, POSTGRES_DB="postgres", POSTGRES_TEST_DB="test_family_finance_" + uuid.uuid4().hex[:12])
    manage("check", env=test_env)
    manage("makemigrations", "--check", "--dry-run", env=test_env)
    manage("collectstatic", "--noinput", "--verbosity", "0", env=test_env)
    manage("test", "--noinput", env=test_env)


def main():
    parser = argparse.ArgumentParser(description="Запуск семейного бюджета на Windows.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--create-first-member", action="store_true", help="Создать первого участника.")
    modes.add_argument("--check", action="store_true", help="Проверить проект и выполнить тесты.")
    modes.add_argument("--backup", action="store_true", help="Сделать резервную копию сейчас.")
    modes.add_argument("--verify-backup", type=Path, help="Восстановить и проверить копию в отдельной базе.")
    modes.add_argument("--reset-access", metavar="USERNAME", help="Задать новый пароль участнику.")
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
    stop_backup = Event()
    backup_thread = None
    try:
        if options.check:
            check_application(env)
            return
        if options.verify_backup:
            verify_backup(env, options.verify_backup)
            return
        if options.backup:
            backup_database(env, "manual")
            return

        prepare_database(env)
        if options.reset_access:
            manage("reset_family_password", options.reset_access, env=env)
            return
        if options.create_first_member:
            manage("create_first_member", env=env)
        backup_thread = Thread(target=backup_daily, args=(env, stop_backup), daemon=True)
        backup_thread.start()
        manage("runserver", "127.0.0.1:8000", "--noreload", env=env)
    except KeyboardInterrupt:
        pass
    finally:
        stop_backup.set()
        if backup_thread:
            backup_thread.join()
        if own_database:
            postgres("pg_ctl", "stop", "-D", DATABASE_DATA, "-m", "fast", "-w")


if __name__ == "__main__":
    main()
