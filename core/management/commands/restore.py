from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.core.management.base import BaseCommand, CommandError

from .backup import postgres, roots


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("archive")

    def handle(self, archive, **options):
        with ZipFile(archive) as z, ExitStack() as stack:
            folders = roots()
            required = {"database.sql", *(name + "/" for name in folders)}
            if not required.issubset(z.namelist()) or z.testzip():
                raise CommandError("Повреждённая или неполная копия")
            sql = Path(stack.enter_context(TemporaryDirectory())) / "database.sql"
            with z.open("database.sql") as source, sql.open("wb") as target:
                # The PG17 client includes a setting absent from the PG16 server.
                for i, line in enumerate(source):
                    if i > 30 or line.rstrip() != b"SET transaction_timeout = 0;":
                        target.write(line)
            # Stage on each target filesystem and undo swaps if psql rolls back.
            with ExitStack() as rollback:
                for name, root in folders.items():
                    root.mkdir(parents=True, exist_ok=True)
                    temp = Path(stack.enter_context(TemporaryDirectory(dir=root)))
                    old = temp / "old"
                    old.mkdir()
                    for member in z.namelist():
                        if member.startswith(name + "/"):
                            if ".." in Path(member).parts:
                                raise CommandError("Недопустимый путь")
                            z.extract(member, temp)
                    for path in list(root.iterdir()):
                        if path != temp:
                            rollback.callback(path.rename(old / path.name).rename, path)
                    for path in list((temp / name).iterdir()):
                        rollback.callback(path.rename(root / path.name).rename, path)
                postgres(
                    "psql", "-X", "-q", "-1", "-v", "ON_ERROR_STOP=1", "-f", str(sql)
                )
                rollback.pop_all()
