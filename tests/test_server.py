"""Модельная проверка C1/C2: без настоящего Telegram."""
import asyncio, os, sys, tempfile, time, json, urllib.request, signal
from datetime import datetime, timezone, timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
os.environ['VZRIV_PANEL_PORTS'] = '18799,18798'
sys.path.insert(0, sys.argv[1])
import gateway as gw
gw.RESOLVE_SPREAD = 0   # модель: поиски без пауз между ними
from growth import Ledger
from telethon import types, functions, errors

ME = 1000
ok = lambda c, m: print(('OK   ' if c else 'FAIL ') + m) or (c or sys.exit(1))


def story(i):
    return types.StoryItem(id=i, date=datetime.now(timezone.utc), expire_date=datetime.now(timezone.utc) + timedelta(hours=10),
                           media=types.MessageMediaEmpty(), public=True, caption='')


class Fake:
    def __init__(self):
        self.connected = True
        self.sent = []
        self.fail_send = None
        self.stories = {}

    def is_connected(self):
        return self.connected

    async def get_me(self):
        return types.User(id=ME, username='worker', access_hash=1)

    async def get_entity(self, x):
        name = x.lstrip('@') if isinstance(x, str) else None
        uid = abs(hash(name)) % 10**6 + 10 if name else x.user_id
        if name is None:
            name = self.names[uid]
        self.names = getattr(self, 'names', {})
        self.names[uid] = name
        return types.User(id=uid, username=name, access_hash=7)

    async def __call__(self, req):
        if isinstance(req, functions.stories.GetPeerStoriesRequest):
            return types.stories.PeerStories(stories=types.PeerStories(peer=types.PeerUser(req.peer.id),
                                             stories=self.stories.get(req.peer.id, []), max_read_id=0), chats=[], users=[])
        if isinstance(req, functions.stories.SendReactionRequest):
            if self.fail_send:
                e, self.fail_send = self.fail_send, None
                raise e
            self.sent.append((req.peer.id, req.story_id))
            return types.Updates(updates=[], users=[], chats=[], date=datetime.now(), seq=0)
        raise AssertionError(req)

    async def disconnect(self):
        pass


async def main():
    ok(gw.valid_origin('127.0.0.1:18798', 'http://127.0.0.1:18798') and not gw.valid_origin('127.0.0.1:18764', 'http://127.0.0.1:18764'),
       'панель принимает только разрешённые порты туннеля')
    led = Ledger(str(TMP / 'activity.sqlite3'))
    g = gw.Gateway(led)
    c = Fake()
    g.clients['worker'] = (ME, c)
    r = await g.run('start', dict(handle='worker', owner='anton', names=['alice_one', 'bob_two', 'carl_three'], confirmed=True, fallback='🔥'))
    ok(r == {'started': True}, 'расписание запущено')
    ok(led.db.execute('select count(*) from jobs').fetchone()[0] == 1, 'расписание записано в базу')

    # нет связи -> короткая пауза, без остановки
    c.connected = False
    await g.tick('worker')
    ok('worker' not in g.paused and 'anton' in g.jobs and g.held.get('worker'), 'нет связи: короткая пауза, расписание живо')
    c.connected = True
    g.held.clear()

    # 5 историй -> 2 реакции на самые свежие
    alice = await c.get_entity('@alice_one')
    c.stories[alice.id] = [story(i) for i in (3, 9, 5, 1, 7)]
    for j in g.jobs.values():
        for n in j['authors']:
            j['authors'][n] = time.time() + 999
        j['authors']['alice_one'] = 0
    await g.tick('worker')
    ok(sorted(s for _, s in c.sent) == [7, 9], f'за визит 2 реакции на свежие истории: {c.sent}')

    # обрыв во время отправки -> unknown, без паузы, без повтора
    bob = await c.get_entity('@bob_two')
    c.stories[bob.id] = [story(20)]
    c.fail_send = ConnectionError('net down')
    g.jobs['anton']['authors']['bob_two'] = 0
    await g.tick('worker')
    st = led.db.execute('select status from reactions where peer=? and story=20', (bob.id,)).fetchone()[0]
    ok('worker' not in g.paused and st == 'unknown' and g.held.get('worker'), 'обрыв при отправке: статус unknown, без паузы')
    g.held.clear()
    g.jobs['anton']['authors']['bob_two'] = 0
    before = len(c.sent)
    await g.tick('worker')
    ok(len(c.sent) == before, 'неясная реакция не отправляется повторно')

    # непредвиденная ошибка -> hold, третья за час -> пауза
    async def boom(*a):
        raise RuntimeError('x')
    c.get_me, orig = boom, c.get_me
    for i in range(2):
        g.held.clear(); g.jobs['anton']['authors']['carl_three'] = 0
        await g.tick('worker')
    ok('worker' not in g.paused, 'две непредвиденные ошибки: аккаунт работает')
    g.held.clear(); g.jobs['anton']['authors']['carl_three'] = 0
    await g.tick('worker')
    ok('worker' not in g.paused and g.held.get('worker', 0) > time.monotonic() + gw.ODD_HOLD - 60,
       'третья за час: перерыв 2 ч без остановки')
    c.get_me = orig

    # ограничение Telegram: короткое — перерыв и продолжение, долгое и PeerFlood — пауза
    g.held.clear()
    g.limit('worker', errors.FloodWaitError(request=None, capture=48))
    ok('worker' not in g.paused and g.held.get('worker', 0) > time.monotonic() + gw.SHORT_HOLD - 60,
       'FloodWait 48 с: перерыв 10 мин, продолжение без владельца')
    g.held.clear()
    g.limit('worker', errors.FloodWaitError(request=None, capture=200))
    ok('worker' not in g.paused and g.held.get('worker', 0) > time.monotonic() + 1990, 'FloodWait 200 с: перерыв в 10 раз дольше')
    g.limit('worker', errors.PeerFloodError(request=None))
    ok('worker' in g.paused, 'PeerFlood: пауза до решения владельца')

    # пауза и расписание переживают перезапуск; resume возвращает расписание
    g2 = gw.Gateway(Ledger(str(TMP / 'activity.sqlite3')))
    g2.clients['worker'] = (ME, c)
    g2.restore_jobs()
    ok('worker' in g2.paused and 'anton' not in g2.jobs, 'после перезапуска пауза сохранена, расписание ждёт')
    r = await g2.run('resume', dict(handle='worker', confirmed=True))
    ok(r == {'resumed': True} and 'anton' in g2.jobs and set(g2.jobs['anton']['authors']) == {'alice_one', 'bob_two', 'carl_three'},
       'resume: пауза снята, расписание восстановлено')

    # stop удаляет из базы
    await g2.run('stop', dict(owner='anton'))
    g3 = gw.Gateway(Ledger(str(TMP / 'activity.sqlite3')))
    g3.clients['worker'] = (ME, c)
    g3.restore_jobs()
    ok(not g3.jobs, 'остановленное расписание не возвращается')

    # тайм-аут шага -> hold, не pause
    g3.jobs['x'] = dict(handle='worker', authors={'alice_one': 0}, fallback=None, status='')
    async def slow(h):
        await asyncio.sleep(5)
    g3.tick = slow
    real = asyncio.wait_for
    async def fast_wait(coro, t):
        return await real(coro, 0.1)
    gw.asyncio.wait_for = fast_wait
    sleep = asyncio.sleep
    calls = []
    async def nosleep(t):
        if t == 10:
            calls.append(t)
            if len(calls) > 1:
                raise asyncio.CancelledError
            return
        return await sleep(t)
    gw.asyncio.sleep = nosleep
    try:
        await g3.worker()
    except asyncio.CancelledError:
        pass
    gw.asyncio.wait_for, gw.asyncio.sleep = real, sleep
    ok('worker' not in g3.paused and g3.held.get('worker') and 'x' in g3.jobs, 'Telegram не ответил 45 с: короткая пауза вместо остановки')


async def serve_test():
    gw.PORT = 18799
    t = asyncio.create_task(gw.cmd_serve())
    await asyncio.sleep(1.5)
    page = await asyncio.to_thread(lambda: urllib.request.urlopen('http://127.0.0.1:18799/', timeout=5).read().decode())
    ok('__LOCAL_KEY__' not in page and 'secret' in page, 'служба без сеансов запускается, панель отдаётся')
    os.kill(os.getpid(), signal.SIGTERM)
    await asyncio.wait_for(t, 10)
    ok(True, 'служба корректно останавливается по SIGTERM')


asyncio.run(main())
asyncio.run(serve_test())
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
