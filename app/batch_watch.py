#!/usr/bin/env python3
"""Сторож программы реакций (раз в 30 минут: LaunchAgent на Mac, systemd-таймер на сервере).

- Проверяет, что программа отвечает, и сообщает о паузах аккаунтов.
- Один раз загружает общий список contacts-all.txt (все контакты, на все аккаунты).
- Подхватывает новые файлы из папки incoming/: имя файла <список>-<что угодно>.txt,
  например anton-2027-01.txt или valeria-2026-12-22.txt. Люди добавляются в расписание
  этого списка, прогресс остальных сохраняется. Обработанный файл переезжает в incoming/done/.
- Файлы incoming/candidates-*.txt (строки «@имя — откуда») — не в расписание, а в
  «Кандидаты на одобрение» в панели.
- Ничего не делает, пока аккаунт на паузе или действует ограничение Telegram.
"""
import json, os, re, sqlite3, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

PORT = 18764
BASE = f'http://127.0.0.1:{PORT}'
EMOJI = '🔥'
OWNERS = ('anton', 'valeria', 'business', 'expert', 'specialist')
NAME = re.compile(r'@?([a-z][a-z0-9_]{3,30}[a-z0-9])$')
DATA = Path(os.environ.get('VZRIV_DATA') or Path.home() / '.tsm-telegram-growth')
DB = DATA / 'activity.sqlite3'
STATE = DATA / 'batch-watch.json'
ALL = DATA / 'contacts-all.txt'
INCOMING = DATA / 'incoming'
# На сервере журнал пишет systemd (journalctl -u vzriv-batches), на Mac — файл.
LOG = None if os.environ.get('VZRIV_DATA') else Path.home() / 'Library' / 'Logs' / 'VzrivProdazh-batches.log'


def log(msg):
    line = time.strftime('%d.%m %H:%M:%S ') + msg
    print(line, flush=True)
    if LOG:
        with open(LOG, 'a') as f:
            f.write(line + '\n')


def notify(msg):
    if sys.platform != 'darwin':
        return
    subprocess.run(['osascript', '-e', f'display notification {json.dumps(msg)} with title "Реакции"'],
                   capture_output=True)


def read_names(path):
    out = []
    for line in path.read_text('utf-8').splitlines():
        m = NAME.match(line.strip().lower())
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def token():
    page = urllib.request.urlopen(BASE + '/', timeout=10).read().decode()
    m = re.search(r"secret\s*=\s*'([^']+)'", page)
    if not m:
        raise RuntimeError('нет ключа панели')
    return m.group(1)


def call(tok, action, data=None):
    req = urllib.request.Request(BASE + '/' + action, data=json.dumps(data or {}).encode(), method='POST',
                                 headers={'Origin': BASE, 'X-TSM': tok, 'Content-Type': 'application/json'})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=45).read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b'{}')


MONTH = 30 * 86400


def blocked_names():
    """Кого не добавлять никогда: exclusions.txt и отклонённые кандидаты."""
    out = set()
    path = DATA / 'exclusions.txt'
    if path.exists():
        for line in path.read_text('utf-8').splitlines():
            m = NAME.match(line.strip().split(' ')[0].lower()) if line.strip() else None
            if m:
                out.add(m.group(1))
    try:
        db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
        out.update(r[0] for r in db.execute("SELECT author FROM candidates WHERE status='rejected'"))
    except sqlite3.Error:
        pass
    return out


def put(tok, acc, owner, names):
    """Запустить или дополнить расписание списка на все аккаунты, сохранив прогресс."""
    sender = next(h for h in acc['handles'] if h not in acc.get('paused', []))
    current = acc.get('jobs', {}).get(owner, {}).get('selected', [])
    merged = current + [n for n in names if n not in current]
    if current:
        call(tok, 'stop', {'owner': owner})
    r = call(tok, 'start', dict(handle=sender, owner=owner, names=merged, confirmed=True, fallback=EMOJI, pool=True))
    if not r.get('started') and current:
        # не удалось — возвращаем прежний список как был
        call(tok, 'start', dict(handle=sender, owner=owner, names=current, confirmed=True, fallback=EMOJI, pool=True))
    log(f'список {owner}: было {len(current)}, добавлено {len(merged) - len(current)} → {r}')
    return r.get('started')


def summary():
    try:
        db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    except sqlite3.Error:
        return 'нет данных'
    since = int(time.time()) - 1800
    rows = db.execute("SELECT handle, COUNT(*) FROM reactions WHERE status='sent' AND ts>=? GROUP BY handle", (since,)).fetchall()
    return ', '.join(f'@{h} {n}' for h, n in rows) or 'нет'


def today():
    """Итоги дня с полуночи: реакции, люди с реакциями, всего найденных людей, поиск по @имени (сделано/лимит)."""
    try:
        db = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
        start = int(time.mktime(time.strptime(time.strftime('%Y-%m-%d'), '%Y-%m-%d')))
        sent, people = db.execute("SELECT COUNT(*), COUNT(DISTINCT peer) FROM reactions "
                                  "WHERE status='sent' AND ts>=?", (start,)).fetchone()
        found = db.execute('SELECT COUNT(DISTINCT author) FROM user_peers').fetchone()[0]
        search = {}
        cols = {r[1] for r in db.execute('PRAGMA table_info(resolve_budget)')}
        if 'cap' in cols:
            day = time.strftime('%Y-%m-%d')
            for uid, d, n, cap in db.execute('SELECT uid, day, n, cap FROM resolve_budget'):
                search[str(uid)] = f'{n if d == day else 0}/{cap or 40}'
        return dict(sent=sent, people=people, found=found, search=search)
    except sqlite3.Error:
        return None


def main():
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    try:
        tok = token()
        acc = call(tok, 'accounts')
    except Exception as e:
        log(f'программа не отвечает: {e}')
        notify('Программа реакций не отвечает.')
        return
    if 'handles' not in acc:
        log(f'неожиданный ответ: {acc}')
        return
    paused = set(acc.get('paused', []))
    if paused != set(state.get('paused', [])):
        if paused:
            log('НА ПАУЗЕ: ' + ', '.join('@' + h for h in sorted(paused)) + ' — нужен разбор причины')
            notify('Аккаунт на паузе: ' + ', '.join('@' + h for h in sorted(paused)))
        state['paused'] = sorted(paused)
    working = [h for h in acc['handles'] if h not in paused]
    if not working:
        log('нет работающих аккаунтов — списки не меняю')
        STATE.write_text(json.dumps(state))
        return
    jobs = acc.get('jobs', {})

    # Один раз: общий список всех контактов + «Предприниматели» из прежнего сторожа.
    if not state.get('all_loaded') and ALL.exists():
        skip = blocked_names()
        if put(tok, acc, 'anton', [n for n in read_names(ALL) if n not in skip]):
            state['all_loaded'] = int(time.time())
            acc = call(tok, 'accounts')
    if state.get('business') and 'business' not in acc.get('jobs', {}) and not state.get('business_loaded'):
        if put(tok, acc, 'business', state['business']):
            state['business_loaded'] = int(time.time())
            acc = call(tok, 'accounts')

    # Новые файлы с контактами.
    INCOMING.mkdir(mode=0o700, exist_ok=True)
    for path in sorted(INCOMING.glob('*.txt')):
        owner = path.stem.split('-')[0]
        if owner == 'candidates':
            items = []
            for line in path.read_text('utf-8').splitlines():
                head, _, tail = line.partition('—')
                m = NAME.match(head.strip().lower())
                if m:
                    items.append([m.group(1), tail.strip()])
            r = call(tok, 'candidates-add', {'items': items, 'source': 'ваши группы'})
            log(f'{path.name}: строк {len(items)}, новых кандидатов {r}')
            if 'added' in r:
                (INCOMING / 'done').mkdir(mode=0o700, exist_ok=True)
                path.rename(INCOMING / 'done' / path.name)
            continue
        if owner not in OWNERS:
            log(f'{path.name}: имя файла должно начинаться с одного из {OWNERS}')
            continue
        skip = blocked_names()
        current = set(acc.get('jobs', {}).get(owner, {}).get('selected', []))
        names = [n for n in read_names(path) if n not in skip]
        fresh = [n for n in names if n not in current]
        log(f'{path.name}: в файле {len(names)}, новых для списка {owner}: {len(fresh)}')
        if owner == 'anton':
            state['last_import'] = int(time.time())
        if not fresh:
            (INCOMING / 'done').mkdir(mode=0o700, exist_ok=True)
            path.rename(INCOMING / 'done' / path.name)
            continue
        if put(tok, acc, owner, fresh):
            (INCOMING / 'done').mkdir(mode=0o700, exist_ok=True)
            path.rename(INCOMING / 'done' / path.name)
            acc = call(tok, 'accounts')

    # Раз в месяц — напоминание обновить контакты из личного Telegram.
    last = state.setdefault('last_import', state.get('all_loaded') or int(time.time()))
    if time.time() - last > MONTH and time.time() - state.get('reminded', 0) > 86400:
        log('Прошло больше 30 дней с обновления контактов — пора сделать выгрузку (docs/MONTHLY-CONTACTS.md)')
        notify('Пора обновить контакты из личного Telegram (раз в месяц).')
        state['reminded'] = int(time.time())

    jobs = acc.get('jobs', {})
    left = {k: v['total'] for k, v in jobs.items()}
    log(f'работают: {", ".join("@" + h for h in working)}; в расписаниях: {left}; '
        f'закреплено: {acc.get("assigned", {})}; реакций за 30 мин: {summary()}')
    day = today()
    if day:
        log(f'сегодня: реакций {day["sent"]}, людям {day["people"]}; найдено людей всего {day["found"]}; '
            f'поиск по @имени (сделано/лимит): {day["search"]}')
        history = state.setdefault('daily', {})
        history[time.strftime('%Y-%m-%d')] = day
        for old in sorted(history)[:-60]:
            del history[old]
    STATE.write_text(json.dumps(state))


if __name__ == '__main__':
    main()
