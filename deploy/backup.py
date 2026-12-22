"""Копия только рабочей базы. Данные входа в Telegram сюда не попадают."""
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def snapshot(root, day):
    db = root / 'data' / 'activity.sqlite3'
    dest = root / 'backup'
    filename = dest / f'activity-{day.isoformat()}.sqlite3'
    if db.is_symlink() or not db.is_file() or db.stat().st_size == 0:
        raise ValueError('Ожидалась непустая рабочая база')
    with tempfile.TemporaryDirectory(dir=dest) as folder:
        tmp = Path(folder) / 'copy'
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as src, \
             closing(sqlite3.connect(tmp)) as out:
            src.execute('SELECT 1 FROM reactions LIMIT 1')
            src.backup(out, pages=128)
            if out.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError('Проверка целостности копии не пройдена')
        tmp.chmod(0o600)
        os.replace(tmp, filename)
    copies = sorted(p for p in dest.iterdir() if p.is_file() and not p.is_symlink()
                    and re.fullmatch(r'activity-\d{4}-\d{2}-\d{2}\.sqlite3', p.name))
    for old in copies[:-14]:
        old.unlink()
    return filename


if __name__ == '__main__':
    os.umask(0o077)
    print(snapshot(Path('/opt/vzriv'), datetime.now(ZoneInfo('Europe/Moscow')).date()))
