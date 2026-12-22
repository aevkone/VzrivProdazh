"""Сторож + настоящий HTTP-сервер программы, Telegram поддельный."""
import asyncio, os, sys, tempfile, threading, time, secrets, json
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
os.environ['VZRIV_PANEL_PORTS'] = '18797'
sys.path.insert(0, sys.argv[1])
import gateway as gw
import batch_watch as bw
from growth import Ledger
from telethon import types


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        (sys.stdout.flush(), os._exit(1))


class Fake:
    def is_connected(self): return True
    async def get_me(self): return types.User(id=1, username='main_acc', access_hash=1)


def run():
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    async def make():
        g = gw.Gateway(Ledger(str(TMP / 'activity.sqlite3')))
        g.clients = {'main_acc': (1, Fake())}
        return g
    g = asyncio.run_coroutine_threadsafe(make(), loop).result()
    srv = gw.ThreadingHTTPServer(('127.0.0.1', 18797), gw.LocalHandler)
    srv.gateway, srv.loop, srv.token = g, loop, secrets.token_urlsafe(16)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return g


g = run()
bw.BASE = 'http://127.0.0.1:18797'
bw.LOG = None
names = [f'user_{i:04d}' for i in range(3566)]
(TMP / 'contacts-all.txt').write_text(''.join('@' + n + '\n' for n in names))
bw.STATE.write_text(json.dumps({'business': ['biz_one', 'biz_two']}))

bw.main()
ok(len(g.jobs['anton']['authors']) == 3566 and g.jobs['anton']['handle'] == '*', 'общий список 3566 загружен на все аккаунты')
ok(set(g.jobs['business']['authors']) == {'biz_one', 'biz_two'}, '«Предприниматели» возвращены')

# прогресс сохраняется при дополнении
g.jobs['anton']['authors']['user_0001'] = time.time() + 86400
(TMP / 'incoming').mkdir(exist_ok=True)
(TMP / 'incoming' / 'valeria-2026-12-22.txt').write_text('@new_person1\n@user_0005\nмусор\n@new_person2\n')
bw.main()
ok(set(g.jobs['valeria']['authors']) == {'new_person1', 'new_person2'}, 'файл Валерии: новые люди, без дублей с общим списком')
ok((TMP / 'incoming' / 'done' / 'valeria-2026-12-22.txt').exists(), 'обработанный файл перенесён в done/')

(TMP / 'incoming' / 'anton-extra.txt').write_text('@late_friend\n')
bw.main()
ok(len(g.jobs['anton']['authors']) == 3567, 'дополнение общего списка')
ok(not bw.json.loads(bw.STATE.read_text()).get('paused'), 'пауз нет')
before = len(g.jobs['anton']['authors'])
bw.main()
ok(len(g.jobs['anton']['authors']) == before, 'повторный запуск сторожа ничего не дублирует')

# при паузе ничего не меняет
g.paused.add('main_acc')
(TMP / 'incoming' / 'anton-later.txt').write_text('@paused_case\n')
bw.main()
ok((TMP / 'incoming' / 'anton-later.txt').exists(), 'при паузе новые файлы ждут')
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
(sys.stdout.flush(), os._exit(0))
