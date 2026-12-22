"""Статистика для просмотра с любого устройства. Только чтение: управление программой отсюда невозможно.

Работает рядом с gateway.py: живое состояние аккаунтов берёт из локальной панели (127.0.0.1:18764),
остальное — из базы в режиме только чтения. Слушает 127.0.0.1:18766; наружу — через Caddy (HTTPS).
Доступ по ключу из файла $VZRIV_DATA/stats.token (заголовок Authorization: Bearer <ключ>).
"""
import hmac
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DATA = Path(os.environ.get('VZRIV_DATA') or Path.home() / '.tsm-telegram-growth')
DB = DATA / 'activity.sqlite3'
TOKEN = DATA / 'stats.token'
PANEL = 'http://127.0.0.1:18764'
PORT = int(os.environ.get('VZRIV_STATS_PORT') or 18766)
ORIGIN = 'https://aevkone.github.io'
DAYS = 30
RECENT = 300      # последних реакций в журнале
CHANNEL = 'kontentkotoriiprodaet'
LIVE_TTL = 10      # живое состояние программы — не чаще раза в 10 секунд
START_CAP = 40     # как PEOPLE_PER_DAY в gateway.py, если лимит ещё не записан


def day_start(ts=None):
    t = time.localtime(ts if ts is not None else time.time())
    return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))


_live = {'at': 0, 'data': None, 'error': ''}


def live():
    """Состояние программы из её панели (с кэшем). Возвращает (данные или None, ошибка)."""
    now = time.time()
    if now - _live['at'] < LIVE_TTL:
        return _live['data'], _live['error']
    data, error = None, ''
    try:
        page = urllib.request.urlopen(PANEL + '/', timeout=5).read().decode()
        m = re.search(r"secret\s*=\s*'([^']+)'", page)
        if not m:
            raise RuntimeError('нет ключа панели')
        req = urllib.request.Request(PANEL + '/accounts', data=b'{}', method='POST',
                                     headers={'Origin': PANEL, 'X-TSM': m.group(1),
                                              'Content-Type': 'application/json'})
        data = json.loads(urllib.request.urlopen(req, timeout=20).read())
    except (OSError, ValueError, RuntimeError, urllib.error.URLError) as e:
        error = f'Программа не отвечает ({type(e).__name__})'
    _live.update(at=now, data=data, error=error)
    return data, error


def scrub(text):
    return str(text or '')


def table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def collect():
    now = int(time.time())
    today = day_start()
    acc, error = live()
    db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True, timeout=10)
    try:
        q = lambda sql, *a: db.execute(sql, a).fetchall()
        one = lambda sql, *a: db.execute(sql, a).fetchone()

        handles = set(r[0] for r in q('SELECT handle FROM accounts')) if table(db, 'accounts') else set()
        if acc:
            handles |= set(acc.get('handles', []))
        uids = (acc or {}).get('uids', {})
        added = dict(q('SELECT handle, added FROM accounts')) if table(db, 'accounts') else {}
        pauses = {h: (r, at) for h, r, at in q('SELECT handle, reason, at FROM account_pauses')} \
            if table(db, 'account_pauses') else {}
        assigned = dict(q('SELECT handle, COUNT(*) FROM assignments GROUP BY handle')) \
            if table(db, 'assignments') else {}
        budget = {}
        if table(db, 'resolve_budget'):
            cols = {r[1] for r in q('PRAGMA table_info(resolve_budget)')}
            sel = 'uid, day, n, blocked' + (', cap, last_at' if 'cap' in cols else ', NULL, NULL')
            for uid, d, n, blocked, cap, last in q(f'SELECT {sel} FROM resolve_budget'):
                cap = cap or START_CAP
                done = (n or 0) if d == time.strftime('%Y-%m-%d') else 0
                budget[uid] = dict(done=done, cap=cap, blockedUntil=(blocked or 0) if (blocked or 0) > now else 0,
                                   nextAt=int((last or 0) + 12 * 3600 / max(cap, 1)) if last else 0)
        found_by_owner = dict(q('SELECT owner, COUNT(*) FROM user_peers GROUP BY owner')) \
            if table(db, 'user_peers') else {}

        def react(h, since, until=None):
            sql = "SELECT COUNT(*), COUNT(DISTINCT peer) FROM reactions WHERE status='sent' AND handle=? AND ts>=?"
            args = [h, since]
            if until:
                sql += ' AND ts<?'
                args.append(until)
            return one(sql, *args)

        accounts = []
        paused_live = set((acc or {}).get('paused', []))
        connected = set((acc or {}).get('handles', []))
        for h in sorted(handles):
            uid = uids.get(h)
            t_sent, t_people = react(h, today)
            h_sent, _ = react(h, now - 3600)
            last = one("SELECT MAX(ts) FROM reactions WHERE status='sent' AND handle=?", h)[0]
            failed = one("SELECT COUNT(*) FROM reactions WHERE status!='sent' AND handle=? AND ts>=?", h, today)[0]
            pace = (acc or {}).get('pace', {}).get(h)
            state = ('Пауза' if h in paused_live or h in pauses else
                     'Работает' if h in connected else 'Не подключён')
            accounts.append(dict(
                handle=h, state=state,
                pauseReason=scrub((pauses.get(h) or ('',))[0]),
                link=scrub((acc or {}).get('links', {}).get(h, '')),
                warmup=bool((pace and pace > 60) or (added.get(h) and now - added[h] < 7 * 86400)),
                assigned=assigned.get(h, 0),
                found=found_by_owner.get(uid, 0) if uid else 0,
                search=budget.get(uid) if uid else None,
                today=dict(reactions=t_sent, people=t_people, failed=failed),
                lastHour=h_sent, lastReaction=last or 0,
            ))

        jobs = []
        for name, j in sorted(((acc or {}).get('jobs') or {}).items()):
            jobs.append(dict(name=name, handle=j.get('handle'), total=j.get('total', 0),
                             status=scrub(j.get('status', '')), next=j.get('next', 0)))

        daily = []
        for i in range(DAYS - 1, -1, -1):
            start = day_start(today - i * 86400 + 3600)
            end = day_start(start + 30 * 3600)
            sent, people = one("SELECT COUNT(*), COUNT(DISTINCT peer) FROM reactions "
                               "WHERE status='sent' AND ts>=? AND ts<?", start, end)
            new = one('SELECT COUNT(*) FROM assignments WHERE at>=? AND at<?', start, end)[0] \
                if table(db, 'assignments') else 0
            if sent or new or daily:
                daily.append(dict(day=time.strftime('%Y-%m-%d', time.localtime(start)),
                                  reactions=sent, people=people, newPeople=new))

        recent = [dict(ts=ts, handle=h, person=a, emoji=e or '', status=s or '', origin=o or '')
                  for ts, h, a, e, s, o in q('SELECT ts, handle, author, emoji, status, origin FROM reactions '
                                             'ORDER BY ts DESC LIMIT ?', RECENT)]
        people_today = [dict(person=a, handle=h, reactions=n, last=last)
                        for a, h, n, last in q("SELECT author, handle, COUNT(*), MAX(ts) FROM reactions "
                                               "WHERE status='sent' AND ts>=? GROUP BY author, handle "
                                               "ORDER BY MAX(ts) DESC", today)]
        subs = None
        if table(db, 'subscriber_counts'):
            rows = q('SELECT ts, total FROM subscriber_counts WHERE channel=? ORDER BY ts', CHANNEL)
            if rows:
                def at(ago):
                    best = None
                    for ts, n in rows:
                        if ts <= now - ago:
                            best = n
                    return best
                by_day = {}
                for ts, n in rows:
                    by_day[time.strftime('%Y-%m-%d', time.localtime(ts))] = n
                cur_ts, cur = rows[-1]
                d1, d7 = at(86400), at(7 * 86400)
                subs = dict(channel=CHANNEL, total=cur, at=cur_ts,
                            change24h=None if d1 is None else cur - d1,
                            change7d=None if d7 is None else cur - d7,
                            first=dict(ts=rows[0][0], total=rows[0][1]),
                            daily=[dict(day=d, total=n) for d, n in sorted(by_day.items())][-DAYS:],
                            hourly=[dict(ts=ts, total=n) for ts, n in rows if ts >= now - 48 * 3600])
        all_sent, all_people = one("SELECT COUNT(*), COUNT(DISTINCT peer) FROM reactions WHERE status='sent'")
        t_sent, t_people = one("SELECT COUNT(*), COUNT(DISTINCT peer) FROM reactions WHERE status='sent' AND ts>=?", today)
        warm = (acc or {}).get('warm') or {}
        cand = dict(q('SELECT status, COUNT(*) FROM candidates GROUP BY status')) if table(db, 'candidates') else {}
        totals = dict(
            reactionsToday=t_sent, peopleToday=t_people,
            reactionsAll=all_sent, peopleAll=all_people,
            found=one('SELECT COUNT(DISTINCT author) FROM user_peers')[0] if table(db, 'user_peers') else 0,
            assigned=sum(assigned.values()),
            inLists=max([j['total'] for j in jobs] + [0]),
            warm=warm.get('inSchedule', 0),
            candidatesNew=cand.get('new', 0),
        )
        return dict(generated=now, program=dict(ok=acc is not None, error=error,
                                                blocked=scrub((acc or {}).get('startup') or '')),
                    accounts=accounts, jobs=jobs, totals=totals, daily=daily,
                    subscribers=subs, recent=recent, peopleToday=people_today)
    finally:
        db.close()


def token():
    try:
        return TOKEN.read_text('utf-8').strip()
    except OSError:
        return ''


class Handler(BaseHTTPRequestHandler):
    server_version = 'vzriv-stats'
    sys_version = ''

    def log_message(self, *a):
        pass

    def head(self, code, length=0, kind='application/json; charset=utf-8'):
        self.send_response(code)
        self.send_header('Access-Control-Allow-Origin', ORIGIN)
        self.send_header('Access-Control-Allow-Headers', 'Authorization')
        self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
        self.send_header('Access-Control-Max-Age', '600')
        self.send_header('Vary', 'Origin')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(length))
        self.end_headers()

    def do_OPTIONS(self):
        self.head(204)

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.head(code, len(body))
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split('?')[0] != '/stats':
            return self.send_json(404, dict(error='Нет такой страницы'))
        key = token()
        got = self.headers.get('Authorization', '')
        if not key or not hmac.compare_digest(got.encode(), f'Bearer {key}'.encode()):
            time.sleep(1)
            return self.send_json(401, dict(error='Неверный ключ доступа'))
        try:
            self.send_json(200, collect())
        except sqlite3.Error as e:
            self.send_json(503, dict(error=f'База недоступна ({type(e).__name__})'))


def main():
    with ThreadingHTTPServer(('127.0.0.1', PORT), Handler) as server:
        print(f'Статистика на 127.0.0.1:{PORT}', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
