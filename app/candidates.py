"""Кандидаты на одобрение (источники В и Г).

Незнакомые люди попадают в расписание только после одобрения владельца.
- Г: авторы и контакты, найденные поиском по площадкам (таблица research_posts).
- В: участники ваших групп — файл из tools/export_group_members.py, положенный в
  incoming/candidates-<что угодно>.txt (строки «@имя — откуда»).
Одобренные идут в список «found» («Из поиска») на все аккаунты, отклонённые больше не предлагаются.
"""
import re
import time

from growth import VISITS
from warm import exclusions

OWNER = 'found'
NAME = re.compile(r'[a-z][a-z0-9_]{3,30}[a-z0-9]')
KINDS = ('Автор', 'Контакт', 'Запрос')


class Candidates:
    def __init__(self, gateway):
        self.g = gateway
        self.db = gateway.ledger.db
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS candidates(author TEXT PRIMARY KEY, source TEXT, detail TEXT, '
                            'added INTEGER, status TEXT, decided INTEGER)')

    def known(self):
        """Кого предлагать не нужно: уже в работе, закреплены, исключены, свои аккаунты."""
        g = self.g
        busy = {n for j in g.jobs.values() for n in j['authors']}
        return busy | set(g.assign) | exclusions() | set(g.clients) | {'kontentkotoriiprodaet'}

    def add(self, items, source):
        """items: [(имя, подробности)]. Возвращает число новых кандидатов."""
        skip = self.known()
        now = int(time.time())
        n = 0
        with self.db:
            for name, detail in items:
                name = (name or '').lstrip('@').lower()
                if not NAME.fullmatch(name) or name in skip:
                    continue
                n += self.db.execute('INSERT OR IGNORE INTO candidates VALUES(?,?,?,?,?,NULL)',
                                     (name, source, (detail or '')[:200], now, 'new')).rowcount
        return n

    def refresh(self):
        """Подтянуть новых авторов и контакты с площадок."""
        try:
            rows = self.db.execute(
                "SELECT handle, kind, reason, source FROM research_posts WHERE handle!='' AND kind IN (?,?,?) "
                "ORDER BY published DESC", KINDS).fetchall()
        except Exception:   # поиск по площадкам ещё ни разу не запускался
            return 0
        return self.add([(h, f'{k}: {r} · @{s}') for h, k, r, s in rows], 'площадки')

    def view(self, limit=200):
        self.refresh()
        rows = self.db.execute("SELECT author, source, detail, added FROM candidates WHERE status='new' "
                               "ORDER BY added DESC LIMIT ?", (limit,)).fetchall()
        counts = dict(self.db.execute('SELECT status, COUNT(*) FROM candidates GROUP BY status').fetchall())
        return dict(items=[dict(name=a, source=s, detail=d, added=t) for a, s, d, t in rows], counts=counts)

    def decide(self, names, approve):
        if not isinstance(names, list) or not names or len(names) > 1000:
            raise ValueError('Отметьте кандидатов.')
        g = self.g
        now = int(time.time())
        status = 'approved' if approve else 'rejected'
        with self.db:
            changed = [n for n in names if isinstance(n, str) and self.db.execute(
                "UPDATE candidates SET status=?, decided=? WHERE author=? AND status='new'", (status, now, n)).rowcount]
        added = 0
        if approve and changed:
            progress = g.ledger.progress()
            busy = {n for o, j in g.jobs.items() if o != OWNER for n in j['authors']}
            job = g.jobs.get(OWNER)
            if job is None:
                job = g.jobs[OWNER] = dict(handle='*', authors={}, fallback='🔥', status='Ожидает проверки')
            for n in changed:
                if n not in busy and n not in job['authors'] and progress.get(n, {}).get('visits', 0) < VISITS:
                    job['authors'][n] = max(now, progress.get(n, {}).get('due', 0))
                    added += 1
            if not job['authors']:
                g.jobs.pop(OWNER, None)
            g.persist(OWNER)
        return dict(decided=len(changed), scheduled=added)
