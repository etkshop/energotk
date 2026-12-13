import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection
from django.utils import timezone


def roots():
    return {
        "media": Path(settings.MEDIA_ROOT),
        "outgoing": Path(settings.EMAIL_FILE_PATH),
    }


def postgres(*args, **kwargs):
    db = connection.settings_dict
    env = dict(
        os.environ,
        PGDATABASE=db["NAME"],
        PGUSER=db["USER"],
        PGPASSWORD=db["PASSWORD"],
        PGHOST=db["HOST"],
        PGPORT=str(db["PORT"]),
    )
    subprocess.run(args, env=env, check=True, **kwargs)


class Command(BaseCommand):
    def handle(self, **options):
        folder = Path("backups")
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / timezone.now().strftime("%Y%m%d-%H%M%S-%f.zip")
        with TemporaryDirectory(dir=folder) as temp:
            dump = Path(temp) / "database.sql"
            archive = Path(temp) / "backup.zip"
            postgres(
                "pg_dump",
                "--clean",
                "--if-exists",
                "--no-owner",
                "--no-acl",
                "-f",
                str(dump),
            )
            with ZipFile(archive, "w", ZIP_DEFLATED) as z:
                z.write(dump, dump.name)
                for name, root in roots().items():
                    z.writestr(name + "/", b"")
                    for path in root.rglob("*"):
                        if path.is_file() and not path.is_symlink():
                            z.write(
                                path, name + "/" + path.relative_to(root).as_posix()
                            )
            archive.chmod(0o600)
            archive.replace(target)
        self.stdout.write(str(target))
