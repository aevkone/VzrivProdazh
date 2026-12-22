"""Модельная проверка C3: несколько аккаунтов."""
import asyncio, os, sys, tempfile, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
gw.RESOLVE_SPREAD = 0   # модель: поиски без пауз между ними
from growth import Ledger
from telethon import types, functions


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


NAMES = {}


class Fake:
    def __init__(self, uid, handle):
        self.uid, self.handle, self.sent, self.calls = uid, handle, [], 0

    def is_connected(self):
        return True

    async def get_me(self):
        return types.User(id=self.uid, username=self.handle, access_hash=1)

    async def get_entity(self, x):
        if isinstance(x, str):
            name = x.lstrip('@'); uid = abs(hash(name)) % 10**6 + 10; NAMES[uid] = name
        else:
            uid = x.user_id; name = NAMES[uid]
        return types.User(id=uid, username=name, access_hash=7)

    async def __call__(self, req):
        self.calls += 1
        if isinstance(req, functions.stories.GetPeerStoriesRequest):
            now = datetime.now(timezone.utc)
            st = [types.StoryItem(id=1, date=now, expire_date=now + timedelta(hours=5), media=types.MessageMediaEmpty(), public=True, caption='')]
            return types.stories.PeerStories(stories=types.PeerStories(peer=types.PeerUser(req.peer.id), stories=st, max_read_id=0), chats=[], users=[])
        if isinstance(req, functions.stories.SendReactionRequest):
            self.sent.append(NAMES[req.peer.id])
            return types.Updates(updates=[], users=[], chats=[], date=datetime.now(), seq=0)
        raise AssertionError(req)


async def main():
    db = str(TMP / 'activity.sqlite3')
    # --- миграция: до этой версии вёл один аккаунт
    old = Ledger(db)
    with old.db:
        old.db.execute("INSERT INTO identities VALUES('olga_old',5)")
        old.db.execute("INSERT INTO reactions(ts,handle,author,peer,story,emoji,status,detail,origin) VALUES(?,?,?,?,?,?,?,?,?)",
                       (int(time.time()), 'main_acc', 'olga_old', 5, 1, '🔥', 'sent', '', 'schedule'))
    g = gw.Gateway(Ledger(db))
    ok(g.assign.get('olga_old') == 'main_acc', 'миграция: прежние люди закреплены за прежним аккаунтом')

    A, B = Fake(1, 'main_acc'), Fake(2, 'second_acc')
    g.clients = {'main_acc': (1, A), 'second_acc': (2, B)}
    g.register('main_acc')
    with g.ledger.db:   # main_acc «старый», second_acc новый
        g.ledger.db.execute('UPDATE accounts SET added=? WHERE handle=?', (int(time.time()) - 30 * 86400, 'main_acc'))
    g.register('second_acc')
    ok(g.pace('main_acc') == 60 and g.pace('second_acc') == 120, 'новый аккаунт первую неделю в половину скорости')

    people = ['p_alpha', 'p_bravo', 'p_charlie', 'p_delta', 'p_echo', 'p_foxtrot']
    try:
        await g.run('start', dict(handle='main_acc', owner='anton', names=people + ['second_acc'], confirmed=True, pool=True))
        ok(False, 'свой аккаунт в списке должен отклоняться')
    except gw.Problem:
        ok(True, 'свой аккаунт в списке отклоняется')
    r = await g.run('start', dict(handle='main_acc', owner='anton', names=people, confirmed=True, pool=True, fallback='🔥'))
    ok(r == {'started': True} and g.jobs['anton']['handle'] == '*', 'общее расписание на все аккаунты')

    for _ in range(12):
        for h in ('main_acc', 'second_acc'):
            await g.tick(h)
    got = {n: g.assign.get(n) for n in people}
    ok(all(got.values()), f'все люди закреплены: {got}')
    a = [n for n in people if got[n] == 'main_acc']; b = [n for n in people if got[n] == 'second_acc']
    ok(len(b) in (2, 3) and len(a) + len(b) == 6, f'распределение с учётом прогрева: main {len(a)}+1 прежний, second {len(b)}')
    ok(set(A.sent) == set(a) and set(B.sent) == set(b) and not set(A.sent) & set(B.sent),
       f'каждому человеку реакции ставит только его аккаунт: A={A.sent} B={B.sent}')

    # пауза второго: его люди ждут, первый их не берёт
    g.pause('second_acc', 'тест ограничения')
    ok('anton' in g.jobs, 'пауза одного аккаунта не снимает общее расписание')
    for n in people:
        g.jobs['anton']['authors'][n] = 0
    before_b = list(B.sent); seen_by_a = set()
    for _ in range(10):
        job, n = g.choose('main_acc', time.time())
        if n: seen_by_a.add(n); g.jobs['anton']['authors'][n] = time.time() + 999
    ok(not seen_by_a & set(b) and B.sent == before_b, 'люди приостановленного аккаунта не переходят к другому')

    # новые люди при паузе второго идут к первому
    g.jobs['anton']['authors']['p_golf'] = 0
    job, n = g.choose('main_acc', time.time())
    ok(n == 'p_golf', 'новых людей берёт работающий аккаунт')

    # закрепление переживает перезапуск
    g2 = gw.Gateway(Ledger(db))
    ok(all(g2.assign.get(x) == got[x] for x in people), 'закрепление сохраняется после перезапуска')

    # список на конкретный аккаунт: сообщает о чужих людях
    await g2.run('stop', dict(owner='anton'))
    g2.clients = {'main_acc': (1, A), 'second_acc': (2, B)}
    r = await g2.run('start', dict(handle='main_acc', owner='expert', names=people, confirmed=True))
    ok(r.get('otherAccount') == len(b), f'запуск на один аккаунт сообщает о людях другого: {r}')

    # темп: worker не тикает аккаунт чаще его скорости
    with g2.ledger.db:
        g2.ledger.db.execute('DELETE FROM account_pauses')
    g3 = gw.Gateway(Ledger(db)); g3.clients = {'main_acc': (1, A), 'second_acc': (2, B)}
    ticks = []
    async def fake_tick(h):
        ticks.append(h)
    g3.tick = fake_tick
    sleep = asyncio.sleep; n_sleep = []
    async def quick(t):
        n_sleep.append(t)
        if len(n_sleep) > 5:
            raise asyncio.CancelledError
    gw.asyncio.sleep = quick
    try:
        await g3.worker()
    except asyncio.CancelledError:
        pass
    gw.asyncio.sleep = sleep
    ok(sorted(ticks) == ['main_acc', 'second_acc'], f'за минуту каждый аккаунт делает не больше одной проверки: {ticks}')


asyncio.run(main())
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
