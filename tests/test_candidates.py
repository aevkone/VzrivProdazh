"""Модельная проверка C6: кандидаты на одобрение."""
import asyncio, os, sys, tempfile, threading, secrets, json
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
os.environ['VZRIV_PANEL_PORTS'] = '18796'
app, tools = sys.argv[1], sys.argv[2]
sys.path.insert(0, app)
import gateway as gw
import batch_watch as bw
from growth import Ledger
from telethon import types


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m, flush=True)
    if not c:
        os._exit(1)


class Fake:
    def is_connected(self): return True
    async def get_me(self): return types.User(id=1, username='main_acc', access_hash=1)


loop = asyncio.new_event_loop()
threading.Thread(target=loop.run_forever, daemon=True).start()
run = lambda coro: asyncio.run_coroutine_threadsafe(coro, loop).result()


async def make():
    (TMP / 'exclusions.txt').write_text('@excluded_one\n')
    led = Ledger(str(TMP / 'activity.sqlite3'))
    led.db.executescript("""CREATE TABLE research_posts(url TEXT PRIMARY KEY, source TEXT, title TEXT,
      handle TEXT, kind TEXT, reason TEXT, first INTEGER, published INTEGER);""")
    led.db.executemany('INSERT INTO research_posts VALUES(?,?,?,?,?,?,?,?)', [
        ('u1', 'salon_fm', 't', 'author_one', 'Автор', 'Основатель компании', 1, 3),
        ('u2', 'chat_x', 't', 'contact_two', 'Контакт', 'Услуги', 1, 2),
        ('u3', 'chat_x', 't', '', 'Запрос', 'без имени', 1, 1),
        ('u4', 'chat_x', 't', 'excluded_one', 'Автор', 'x', 1, 1),
        ('u5', 'chat_x', 't', 'problem_guy', 'Проблема', 'x', 1, 1),
        ('u6', 'chat_x', 't', 'in_contacts', 'Автор', 'x', 1, 1)])
    led.db.commit()
    g = gw.Gateway(led)
    g.clients = {'main_acc': (1, Fake())}
    await g.run('start', dict(handle='main_acc', owner='anton', names=['in_contacts'], confirmed=True, pool=True, fallback='🔥'))
    return g


g = run(make())
v = run(g.run('candidates', {}))
names = {i['name'] for i in v['items']}
ok(names == {'author_one', 'contact_two'}, f'с площадок: авторы и контакты, без исключённых, без «Проблемы», без уже в работе: {sorted(names)}')
ok(any('Основатель' in i['detail'] for i in v['items']), 'видно, почему человек предложен')

try:
    run(g.run('candidates-approve', {'names': ['author_one']}))
    ok(False, 'без подтверждения нельзя')
except gw.Problem:
    ok(True, 'одобрение требует подтверждения')
r = run(g.run('candidates-approve', {'names': ['author_one'], 'confirmed': True}))
ok(r == {'decided': 1, 'scheduled': 1} and 'author_one' in g.jobs['found']['authors'] and g.jobs['found']['handle'] == '*',
   'одобренный — в списке «Из поиска» на все аккаунты')
r = run(g.run('candidates-reject', {'names': ['contact_two'], 'confirmed': True}))
v = run(g.run('candidates', {}))
ok(r['decided'] == 1 and not v['items'] and v['counts'] == {'approved': 1, 'rejected': 1}, 'отклонённый больше не предлагается')
r = run(g.run('candidates-approve', {'names': ['author_one'], 'confirmed': True}))
ok(r['decided'] == 0, 'повторное решение ничего не меняет')

# сторож: файл из групп → кандидаты
srv = gw.ThreadingHTTPServer(('127.0.0.1', 18796), gw.LocalHandler)
srv.gateway, srv.loop, srv.token = g, loop, secrets.token_urlsafe(16)
threading.Thread(target=srv.serve_forever, daemon=True).start()
bw.BASE = 'http://127.0.0.1:18796'; bw.LOG = None
(TMP / 'incoming').mkdir()
(TMP / 'incoming' / 'candidates-groups-me-2026-12-22.txt').write_text(
    '@group_person — Чат маркетологов\n@In_Contacts — Чат\n@excluded_one — Чат\nмусор\n@contact_two — Чат\n')
bw.STATE.write_text(json.dumps({'all_loaded': 1}))
bw.main()
v = run(g.run('candidates', {}))
ok({i['name'] for i in v['items']} == {'group_person'} and v['items'][0]['source'] == 'ваши группы',
   'файл групп: только новые, без уже в работе, исключённых и отклонённых')
ok('group_person' not in g.jobs.get('anton', {}).get('authors', {}) and 'group_person' not in g.jobs['found']['authors'],
   'кандидаты из групп сами в расписание не попадают')
ok((TMP / 'incoming' / 'done' / 'candidates-groups-me-2026-12-22.txt').exists(), 'файл перенесён в done/')

# расписание «Из поиска» переживает перезапуск
async def again():
    g2 = gw.Gateway(Ledger(str(TMP / 'activity.sqlite3'))); g2.clients = g.clients; g2.restore_jobs(); return g2
ok('found' in run(again()).jobs, '«Из поиска» восстанавливается после перезапуска')

# скрипт выгрузки групп: фильтрация участников
sys.path.insert(0, tools)
import export_group_members as eg
import export_contacts as ec
ok(callable(eg.main) and eg.PER_GROUP == 5000, 'скрипт выгрузки групп загружается')
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ', flush=True)
os._exit(0)
