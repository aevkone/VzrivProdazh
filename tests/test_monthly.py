"""C7: месячное обновление — только новые, исключения и отклонённые не проходят, напоминание."""
import asyncio, os, sys, tempfile, threading, secrets, json, time
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
os.environ['VZRIV_PANEL_PORTS'] = '18795'
sys.path.insert(0, sys.argv[1])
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
run = lambda c: asyncio.run_coroutine_threadsafe(c, loop).result()


async def make():
    g = gw.Gateway(Ledger(str(TMP / 'activity.sqlite3'))); g.clients = {'main_acc': (1, Fake())}; return g
g = run(make())
srv = gw.ThreadingHTTPServer(('127.0.0.1', 18795), gw.LocalHandler)
srv.gateway, srv.loop, srv.token = g, loop, secrets.token_urlsafe(16)
threading.Thread(target=srv.serve_forever, daemon=True).start()
bw.BASE = 'http://127.0.0.1:18795'; bw.LOG = None
notes = []
bw.notify = notes.append

(TMP / 'exclusions.txt').write_text('@hidden_person\n@Excluded_Two — не трогать\n')
(TMP / 'contacts-all.txt').write_text('@old_one\n@old_two\n@hidden_person\n')
bw.main()
ok(set(g.jobs['anton']['authors']) == {'old_one', 'old_two'}, 'исключения не попадают и в первоначальный список')

async def reject():
    with g.ledger.db:
        g.ledger.db.execute("INSERT INTO candidates VALUES('rejected_guy','площадки','',0,'rejected',0)")
run(reject())
(TMP / 'incoming' / 'anton-2027-01-22.txt').write_text('@old_one\n@new_friend\n@excluded_two\n@rejected_guy\n@another_new\n')
bw.main()
ok(set(g.jobs['anton']['authors']) == {'old_one', 'old_two', 'new_friend', 'another_new'},
   'месячная выгрузка: добавлены только новые, без исключений и отклонённых')
ok((TMP / 'incoming' / 'done' / 'anton-2027-01-22.txt').exists(), 'файл обработан')

(TMP / 'incoming' / 'anton-2027-02-22.txt').write_text('@old_one\n@excluded_two\n')
bw.main()
ok((TMP / 'incoming' / 'done' / 'anton-2027-02-22.txt').exists() and len(g.jobs['anton']['authors']) == 4,
   'файл без новых людей просто закрывается, список не трогается')

st = json.loads(bw.STATE.read_text())
ok(not notes or all('Пора' not in n for n in notes), 'сразу после выгрузки напоминания нет')
st['last_import'] = int(time.time()) - 31 * 86400
bw.STATE.write_text(json.dumps(st))
bw.main()
ok(any('Пора обновить' in n for n in notes), 'через 30 дней — напоминание')
k = len(notes)
bw.main()
ok(len([n for n in notes[k:] if 'Пора' in n]) == 0, 'напоминание не чаще раза в сутки')
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ', flush=True)
os._exit(0)
