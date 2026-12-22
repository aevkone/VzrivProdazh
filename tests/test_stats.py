"""Модельная проверка статистики: журнал реакций, подписчики, ключ доступа, дни и лимиты поиска."""
import json, os, sqlite3, sys, tempfile, threading, time, urllib.request, urllib.error
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
os.environ['VZRIV_STATS_PORT'] = '18797'
sys.path.insert(0, sys.argv[1])
import stats


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


now = int(time.time())
db = sqlite3.connect(TMP / 'activity.sqlite3')
db.executescript("""
CREATE TABLE reactions(id INTEGER PRIMARY KEY, ts INTEGER, handle TEXT, author TEXT, peer INTEGER, story INTEGER, emoji TEXT, status TEXT, detail TEXT, origin TEXT);
CREATE TABLE accounts(handle TEXT PRIMARY KEY, added INTEGER);
CREATE TABLE account_pauses(handle TEXT PRIMARY KEY, reason TEXT, at INTEGER);
CREATE TABLE assignments(author TEXT PRIMARY KEY, handle TEXT NOT NULL, at INTEGER);
CREATE TABLE user_peers(author TEXT, owner INTEGER, id INTEGER, hash INTEGER, PRIMARY KEY(author,owner));
CREATE TABLE resolve_budget(uid INTEGER PRIMARY KEY, day TEXT, n INTEGER, blocked INTEGER, cap INTEGER, last_flood INTEGER, last_at INTEGER);
CREATE TABLE candidates(author TEXT PRIMARY KEY, source TEXT, detail TEXT, added INTEGER, status TEXT, decided INTEGER);
""")
db.execute("INSERT INTO accounts VALUES('main_acc', 0)")
db.execute("INSERT INTO accounts VALUES('young_acc', ?)", (now - 86400,))
for i, (who, st) in enumerate([('secret_person', 'sent'), ('secret_person', 'sent'), ('other_person', 'sent'), ('other_person', 'failed')]):
    db.execute("INSERT INTO reactions(ts,handle,author,peer,story,status) VALUES(?,?,?,?,?,?)", (now - 60 * i, 'main_acc', who, hash(who) % 1000, i, st))
db.execute("INSERT INTO reactions(ts,handle,author,peer,story,status) VALUES(?,?,?,?,?,?)", (now - 3 * 86400, 'main_acc', 'old_person', 5, 1, 'sent'))
db.execute("INSERT INTO assignments VALUES('secret_person','main_acc',?)", (now,))
db.execute("INSERT INTO user_peers VALUES('secret_person',1,10,7)")
db.execute("INSERT INTO resolve_budget VALUES(1,?,12,0,48,0,?)", (time.strftime('%Y-%m-%d'), now))
db.execute("INSERT INTO account_pauses VALUES('young_acc','Ограничение для @secret_person',?)", (now,))
db.execute("INSERT INTO candidates VALUES('cand_person','group','', ?, 'new', NULL)", (now,))
db.execute('CREATE TABLE subscriber_counts(ts INTEGER, channel TEXT, total INTEGER)')
db.execute("INSERT INTO subscriber_counts VALUES(?,?,?)", (now - 86400 - 3600, 'kontentkotoriiprodaet', 100))
db.execute("INSERT INTO subscriber_counts VALUES(?,?,?)", (now - 60, 'kontentkotoriiprodaet', 130))
db.commit()
db.close()

live = dict(handles=['main_acc', 'young_acc'], paused=['young_acc'], uids={'main_acc': 1, 'young_acc': 2},
            pace={'main_acc': 60, 'young_acc': 120}, links={}, startup='',
            warm=dict(inSchedule=3),
            jobs={'anton': dict(handle='*', total=500, status='@secret_person · ждём новую историю', next=0,
                                selected=['secret_person', 'other_person'])})
stats.live = lambda: (live, '')

d = stats.collect()
text = json.dumps(d, ensure_ascii=False)
ok('cand_person' not in text, 'кандидаты на одобрение не раскрываются')
ok([r['person'] for r in d['recent']][:3] == ['secret_person', 'secret_person', 'other_person'], 'журнал реакций с именами, новые сверху')
ok({p['person']: p['reactions'] for p in d['peopleToday']} == {'secret_person': 2, 'other_person': 1}, 'кому сегодня ставили реакции')
s = d['subscribers']
ok(s['total'] == 130 and s['change24h'] == 30 and s['change7d'] is None and len(s['daily']) == 2, f'подписчики: {s and {k: s[k] for k in ("total", "change24h", "change7d")}}')
a = {x['handle']: x for x in d['accounts']}
ok(a['main_acc']['today'] == dict(reactions=3, people=2, failed=1), f"сегодня у аккаунта: {a['main_acc']['today']}")
ok(a['main_acc']['search']['done'] == 12 and a['main_acc']['search']['cap'] == 48, 'поиск: сделано и лимит')
ok(a['main_acc']['search']['nextAt'] == now + 12 * 3600 // 48, 'время следующего поиска')
ok(a['young_acc']['state'] == 'Пауза' and a['young_acc']['warmup'] and a['young_acc']['pauseReason'], 'пауза и прогрев второго аккаунта')
ok(a['main_acc']['state'] == 'Работает' and not a['main_acc']['warmup'], 'первый аккаунт работает')
t = d['totals']
ok((t['reactionsToday'], t['reactionsAll'], t['inLists'], t['warm'], t['candidatesNew']) == (3, 4, 500, 3, 1), f'итоги: {t}')
ok(len(d['daily']) == 4 and d['daily'][-1]['reactions'] == 3 and d['daily'][0]['reactions'] == 1, f"по дням: {d['daily']}")
ok('selected' not in d['jobs'][0] and len(text) < 20000, 'полные списки людей не выгружаются')

(TMP / 'stats.token').write_text('right-key')
server = stats.ThreadingHTTPServer(('127.0.0.1', 18797), stats.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()


def get(key):
    req = urllib.request.Request('http://127.0.0.1:18797/stats', headers={'Authorization': 'Bearer ' + key})
    try:
        r = urllib.request.urlopen(req, timeout=10)
        return r.status, r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers


code, _ = get('wrong')
ok(code == 401, 'неверный ключ — отказ')
code, headers = get('right-key')
ok(code == 200 and headers['Access-Control-Allow-Origin'] == 'https://aevkone.github.io', 'верный ключ — данные, доступ только со страницы GitHub Pages')
server.shutdown()
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
