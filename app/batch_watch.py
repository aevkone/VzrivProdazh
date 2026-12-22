#!/usr/bin/env python3
"""Сторож партий реакций.

Раз в полчаса (через LaunchAgent) проверяет программу на 127.0.0.1:18764:
- если аккаунт на паузе или действует ограничение Telegram — ничего не делает;
- если программа перезапускалась и расписания пропали — запускает их заново;
- если каждый человек последней партии уже проверен хотя бы раз —
  добавляет следующую партию из ~/Downloads/reactions-batches в список «expert».
"""
import json, os, re, sqlite3, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

PORT = 18764
BASE = f'http://127.0.0.1:{PORT}'
HANDLE = 'uznaysvoyrod'
EMOJI = '🔥'
DATA = Path(os.environ.get('VZRIV_DATA') or Path.home() / '.tsm-telegram-growth')
BATCHES = DATA / 'batches'
DB = DATA / 'activity.sqlite3'
STATE = DATA / 'batch-watch.json'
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
    subprocess.run(['osascript', '-e', f'display notification {json.dumps(msg)} with title "Реакции по партиям"'],
                   capture_output=True)


def names(i):
    p = BATCHES / f'batch-{i:02d}.txt'
    if not p.exists():
        return None
    return [l.strip().lstrip('@') for l in p.read_text().splitlines() if l.strip()]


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


def start(tok, owner, people):
    r = call(tok, 'start', dict(handle=HANDLE, owner=owner, names=people, confirmed=True, fallback=EMOJI))
    log(f'запуск {owner} ({len(people)} чел.): {r}')
    return r


def main():
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    try:
        tok = token()
        acc = call(tok, 'accounts')
    except Exception as e:
        log(f'программа не отвечает: {e}')
        notify('Программа реакций не отвечает. Проверьте окно Терминала.')
        return
    if 'handles' not in acc:
        log(f'неожиданный ответ: {acc}')
        return
    pol = acc.get('policy') or {}
    if HANDLE not in acc['handles'] or HANDLE in acc.get('paused', []):
        log('аккаунт не подключён или на паузе — партии не добавляю')
        notify('Аккаунт на паузе. Новые партии не добавляются.')
        return
    if (pol.get('until') or 0) > time.time():
        log(f"действует ограничение Telegram {pol.get('code')} до "
            f"{time.strftime('%d.%m %H:%M', time.localtime(pol['until']))} — жду")
        return
    jobs = acc.get('jobs', {})

    # Расписания живут в памяти программы: после перезапуска возвращаем их.
    plan = {'anton': names(0), 'business': state.get('business', []),
            'expert': sum((names(i) or [] for i in range(1, state.get('last', 1) + 1)), [])}
    for owner, people in plan.items():
        if owner not in jobs and people:
            r = start(tok, owner, people)
            if r.get('started'):
                jobs[owner] = {'selected': people}

    if 'expert' not in jobs:
        log('список expert не запущен — партии не добавляю')
        return
    last = state.get('last', 1)
    batch = names(last) or []
    progress = sqlite3.connect(f'file:{DB}?mode=ro', uri=True).execute(
        'SELECT author FROM identities').fetchall()
    seen = {r[0] for r in progress}
    queued = set(jobs.get('expert', {}).get('selected', []))
    pending = [n for n in batch if n not in seen and n in queued]
    log(f'партия {last:02d}: проверено {len(batch) - len(pending)} из {len(batch)}')
    if pending:
        return
    nxt = names(last + 1)
    if nxt is None:
        log('все партии загружены — новых нет')
        return
    everyone = sum((names(i) or [] for i in range(1, last + 2)), [])
    call(tok, 'stop', {'owner': 'expert'})
    r = start(tok, 'expert', everyone)
    if r.get('started'):
        state['last'] = last + 1
        STATE.write_text(json.dumps(state))
        log(f'добавлена партия {last + 1:02d}')
        notify(f'Добавлена партия {last + 1:02d} (50 человек).')
    else:
        log('не удалось перезапустить список expert — повтор через полчаса')


if __name__ == '__main__':
    main()
