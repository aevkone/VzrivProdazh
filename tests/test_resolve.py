"""Модельная проверка: лимит поиска по @имени, мягкое ограничение, канал по номеру."""
import asyncio, os, sys, tempfile, time, json
from datetime import datetime, timezone, timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
gw.RESOLVE_SPREAD = 0   # в основной части теста поиски без пауз между ними
from growth import Ledger
from telethon import types, functions, errors


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


NAMES = {}


class Fake:
    def __init__(self):
        self.resolves = 0; self.full = 0; self.flood = False; self.missing = set(); self.sent = []

    def is_connected(self): return True

    async def get_me(self): return types.User(id=1, username='main_acc', access_hash=1)

    async def get_entity(self, x):
        if isinstance(x, types.InputPeerChannel):
            return types.Channel(id=x.channel_id, title='c', photo=types.ChatPhotoEmpty(), date=None, access_hash=x.access_hash, broadcast=True, username=gw.CHANNEL)
        if isinstance(x, str):
            self.resolves += 1
            if self.flood:
                raise errors.FloodWaitError(request=None, capture=36000)
            name = x.lstrip('@')
            if name in self.missing:
                raise errors.UsernameNotOccupiedError(request=None)
            if name == gw.CHANNEL:
                return types.Channel(id=77, title='c', photo=types.ChatPhotoEmpty(), date=None, access_hash=5, broadcast=True, username=name)
            uid = abs(hash(name)) % 10**6 + 10; NAMES[uid] = name
            return types.User(id=uid, username=name, access_hash=7)
        return types.User(id=x.user_id, username=NAMES[x.user_id], access_hash=7)

    async def __call__(self, req):
        if isinstance(req, functions.stories.GetPeerStoriesRequest):
            now = datetime.now(timezone.utc)
            st = [types.StoryItem(id=1, date=now, expire_date=now + timedelta(hours=5), media=types.MessageMediaEmpty(), public=True, caption='')]
            return types.stories.PeerStories(stories=types.PeerStories(peer=types.PeerUser(req.peer.id), stories=st, max_read_id=0), chats=[], users=[])
        if isinstance(req, functions.channels.GetFullChannelRequest):
            self.full += 1
            from types import SimpleNamespace
            return SimpleNamespace(full_chat=SimpleNamespace(participants_count=1234))
        if isinstance(req, functions.stories.SendReactionRequest):
            self.sent.append(NAMES[req.peer.id])
            return types.Updates(updates=[], users=[], chats=[], date=datetime.now(), seq=0)
        raise AssertionError(req)


async def main():
    g = gw.Gateway(Ledger(str(TMP / 'a.sqlite3')))
    c = Fake()
    g.clients = {'main_acc': (1, c)}
    g.register('main_acc')
    with g.ledger.db:
        g.ledger.db.execute('UPDATE accounts SET added=0')
    people = [f'person_{i:03d}' for i in range(50)]
    await g.run('start', dict(handle='main_acc', owner='anton', names=people, confirmed=True, pool=True, fallback='🔥'))
    for _ in range(60):
        await g.tick('main_acc')
    ok(c.resolves == gw.PEOPLE_PER_DAY, f'за сутки не больше {gw.PEOPLE_PER_DAY} поисков по имени: {c.resolves}')
    ok(len(set(c.sent)) == gw.PEOPLE_PER_DAY and 'main_acc' not in g.paused, 'найденные получили реакции, аккаунт работает')
    job, n = g.choose('main_acc', time.time() + 10**7)
    ok(n is None or n in g.known(1), 'после лимита новые люди не выбираются')

    # новый день, Telegram ограничил поиск: без паузы, найденные продолжают
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET day='2000-01-01'")
    c.flood = True
    known = g.known(1)
    for n in people:
        g.jobs['anton']['authors'][n] = 0 if n not in known else time.time() + 999
    before = c.resolves
    for _ in range(5):
        await g.tick('main_acc')
    ok('main_acc' not in g.paused and c.resolves == before + 1, 'ограничение поиска: один запрос, аккаунт не на паузе')
    ok(g.resolves_left(1) == 0, 'поиск заблокирован до конца ограничения')
    for n in people:
        g.jobs['anton']['authors'][n] = 0
    picks = {g.choose('main_acc', time.time())[1] for _ in range(30)}
    ok(picks and picks <= g.known(1), 'найденные люди продолжают получать визиты, новые ждут')

    # гибкий лимит: ограничение снижает лимит, день без ограничений с выбранным лимитом — повышает
    day, n, blocked, cap, last = g.resolve_state(1)
    ok(cap == int(48 * gw.PEOPLE_CUT), f'после ограничения лимит снижен: {cap}')
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET day='2000-01-01', n=?, blocked=0", (cap,))
    ok(g.resolve_state(1)[3] == cap, 'ограничение было меньше суток назад — лимит не растёт')
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET day='2000-01-01', n=?, last_flood=0", (cap,))
    grown = g.resolve_state(1)[3]
    ok(grown == max(cap + 5, int(cap * gw.PEOPLE_GROW)), f'лимит выбран без ограничений — вырос {cap} → {grown}')
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET day='2000-01-01', n=3")
    ok(g.resolve_state(1)[3] == grown, 'лимит почти не использован — не растёт')
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET day='2000-01-01', n=1000, cap=?", (gw.PEOPLE_MAX,))
    ok(g.resolve_state(1)[3] == gw.PEOPLE_MAX, 'потолок лимита')
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET cap=?, last_flood=0", (gw.PEOPLE_MIN,))
    g.spend_resolve(1, blocked=int(time.time()) + 10)
    ok(g.resolve_state(1)[3] == gw.PEOPLE_MIN, 'нижняя граница лимита')

    # поиски растянуты: после поиска следующий — не раньше чем через 12 ч / лимит
    gw.RESOLVE_SPREAD = 12 * 3600
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET blocked=0, n=0, cap=40, last_at=?", (int(time.time()),))
    ok(g.resolves_left(1) == 0, 'сразу после поиска следующий ждёт')
    with g.ledger.db:
        g.ledger.db.execute("UPDATE resolve_budget SET last_at=?", (int(time.time()) - 12 * 3600 // 40 - 1,))
    ok(g.resolves_left(1) == 40, 'через 18 минут поиск снова разрешён')
    gw.RESOLVE_SPREAD = 0

    # несуществующее имя убирается из расписания
    c.flood = False
    with g.ledger.db:
        g.ledger.db.execute('DELETE FROM resolve_budget')
    c.missing.add('ghost_name')
    await g.run('stop', dict(owner='anton'))
    await g.run('start', dict(handle='main_acc', owner='expert', names=['ghost_name'], confirmed=True, fallback='🔥'))
    await g.tick('main_acc')
    ok('expert' not in g.jobs, 'несуществующее @имя убрано из расписания после одного поиска')

    # канал: по сохранённому номеру, без поиска по имени
    g.discovery.put('channel_peer_v1', json.dumps(dict(uid=1, id=77, hash=5)))
    before = c.resolves
    ch = await g.channel(c, 1)
    ok(c.resolves == before and ch.id == 77, 'канал берётся по сохранённому номеру, без поиска')
    ch = await g.channel(c, 2)
    ok(c.resolves == before + 1 and '2' in json.loads(g.discovery.get('channel_peers')), 'для нового аккаунта — один поиск и сохранение')
    await g.channel(c, 2)
    ok(c.resolves == before + 1, 'повторно для нового аккаунта поиска нет')

    # подписчики: замер записывается, повторный в течение часа не делается
    await g.measure_subscribers()
    await g.measure_subscribers()
    rows = [tuple(r) for r in g.ledger.db.execute('SELECT channel, total FROM subscriber_counts')]
    ok(rows == [(gw.CHANNEL, 1234)] and c.full == 1, f'замер подписчиков раз в час: {rows}, запросов {c.full}')


asyncio.run(main())
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
