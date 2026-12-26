"""Модельная проверка пакетной проверки историй: визит только к тем, у кого новая история."""
import asyncio, os, sys, tempfile, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
gw.RESOLVE_SPREAD = 0
gw.SCAN_GAP = 0
from growth import Ledger
from telethon import types, functions, errors


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


NAMES = {}


class Fake:
    def __init__(self):
        self.stories = {}      # имя → id последней активной истории (0 — нет)
        self.story_calls = []  # к кому заходили за историями
        self.scans = 0
        self.flood = False
        self.short = 0         # столько раз подряд — короткая просьба подождать

    def is_connected(self): return True

    async def get_me(self): return types.User(id=1, username='main_acc', access_hash=1)

    async def get_entity(self, x):
        if isinstance(x, str):
            name = x.lstrip('@'); uid = abs(hash(name)) % 10**6 + 10; NAMES[uid] = name
            return types.User(id=uid, username=name, access_hash=7)
        return types.User(id=x.user_id, username=NAMES[x.user_id], access_hash=7)

    async def __call__(self, req):
        if isinstance(req, functions.users.GetUsersRequest):
            self.scans += 1
            if self.flood:
                raise errors.FloodWaitError(request=None, capture=600)
            if self.short:
                self.short -= 1
                raise errors.FloodWaitError(request=None, capture=1)
            out = []
            for p in req.id:
                sid = self.stories.get(NAMES[p.user_id], 0)
                out.append(types.User(id=p.user_id, username=NAMES[p.user_id], access_hash=7,
                                      stories_max_id=types.RecentStory(max_id=sid) if sid else None))
            return out
        if isinstance(req, functions.stories.GetPeerStoriesRequest):
            pid = getattr(req.peer, 'user_id', None) or req.peer.id; name = NAMES[pid]; self.story_calls.append(name)
            sid = self.stories.get(name, 0)
            now = datetime.now(timezone.utc)
            st = [types.StoryItem(id=sid, date=now, expire_date=now + timedelta(hours=5), media=types.MessageMediaEmpty(), public=True, caption='')] if sid else []
            return types.stories.PeerStories(stories=types.PeerStories(peer=types.PeerUser(pid), stories=st, max_read_id=0), chats=[], users=[])
        if isinstance(req, functions.stories.SendReactionRequest):
            return types.Updates(updates=[], users=[], chats=[], date=datetime.now(), seq=0)
        raise AssertionError(req)


async def main():
    g = gw.Gateway(Ledger(str(TMP / 'a.sqlite3')))
    c = Fake()
    g.clients = {'main_acc': (1, c)}
    g.register('main_acc')
    with g.ledger.db:
        g.ledger.db.execute('UPDATE accounts SET added=0')
    people = [f'person_{i:02d}' for i in range(6)]
    await g.run('start', dict(handle='main_acc', owner='anton', names=people, confirmed=True, pool=True, fallback='🔥'))
    for _ in range(12):                      # первые визиты: все найдены, историй нет
        await g.tick('main_acc')
    ok(len(g.known(1)) == 6, 'все люди найдены')

    job = g.jobs['anton']
    before = dict(job['authors'])
    await g.scan_stories('main_acc')         # режим сверки: ничего не откладываем
    ok(c.scans == 1 and job['authors'] == before and not g.scan_alive('main_acc'), 'без подтверждений проверка только сверяет')
    c.stories['person_00'] = 3; g.scan_seen.clear()
    g.scan_last['main_acc'] = 0
    await g.scan_stories('main_acc')
    g.scan_check(next(pid for pid, n in NAMES.items() if n == 'person_00'), True)
    ok(g.scan_score() == (1, 0), 'визит подтвердил данные проверки')
    g.discovery.put('story_scan_v1', '{"hit": 10, "miss": 0}')
    c.stories.clear()
    with g.ledger.db:
        g.ledger.db.execute("DELETE FROM reactions")
    g.scan_last['main_acc'] = 0
    await g.scan_stories('main_acc')         # доверие есть: историй нет ни у кого
    ok(c.scans == 3 and g.scan_alive('main_acc'), 'после 10 подтверждений проверка работает: один запрос на всех')
    ok(all(t >= time.time() + gw.NO_STORY_WAIT - 5 for t in job['authors'].values()), 'без истории визит отложен на 6 часов')
    c.story_calls.clear()
    for _ in range(10):
        await g.tick('main_acc')
    ok(c.story_calls == [], 'к людям без истории программа не ходит')

    c.stories['person_03'] = 5                     # у одного появилась история
    g.scan_ok['main_acc'] = 0; g.scan_last['main_acc'] = 0
    await g.scan_stories('main_acc')
    ok(job['authors']['person_03'] <= time.time(), 'человек с новой историей — визит сразу')
    for n in job['authors']:
        if n != 'person_03':
            job['authors'][n] = 0      # у остальных срок давно подошёл — всё равно первым идёт найденный
    ok(g.choose('main_acc', time.time())[1] == 'person_03', 'найденный проверкой — вне очереди')
    for _ in range(5):
        await g.tick('main_acc')
    ok(c.story_calls[:1] == ['person_03'], f'первый визит — к нему: {c.story_calls}')
    ok('person_03' not in g.hot, 'после визита — обычная очередь')
    sent = g.ledger.db.execute("SELECT COUNT(*) FROM reactions WHERE status='sent'").fetchone()[0]
    ok(sent == 1, 'реакция поставлена')

    c.stories['person_01'] = 9               # у другого история, чтобы ответ не был пустым
    g.scan_ok['main_acc'] = 0; g.scan_last['main_acc'] = 0                # та же история у person_03 — повторно не зовём
    await g.scan_stories('main_acc')
    ok(job['authors']['person_03'] > time.time(), 'на уже отмеченную историю второй раз не идём')

    # защита: Telegram не показал историй ни у кого, хотя недавно ставили реакции — данным не верим
    c.stories.clear()
    g.scan_ok['main_acc'] = 0; g.scan_last['main_acc'] = 0
    before = dict(job['authors'])
    with g.ledger.db:
        g.ledger.db.execute('UPDATE schedule SET due=0')
    await g.scan_stories('main_acc')
    ok(g.scan_block['main_acc'] > time.time() and not g.scan_alive('main_acc'), 'пустой ответ при недавних реакциях — проверке не доверяем')
    g.scan_block['main_acc'] = 0

    c.flood = True                           # ограничение на пакетный запрос
    g.scan_ok['main_acc'] = 0; g.scan_last['main_acc'] = 0
    await g.scan_stories('main_acc')
    ok('main_acc' not in g.paused and g.scan_block['main_acc'] > time.time(), 'ограничение: аккаунт работает, проверка отложена')
    ok(not g.scan_alive('main_acc'), 'без пакетной проверки — проверка чаще')

    # короткая просьба Telegram подождать: проверка выдерживает её и доходит до конца
    c.flood = False; c.short = 1; g.scan_block['main_acc'] = 0; c.stories['person_02'] = 11
    g.scan_ok['main_acc'] = 0; g.scan_last['main_acc'] = 0
    calls = c.scans
    await g.scan_stories('main_acc')
    ok(c.scans == calls + 2 and g.scan_alive('main_acc'), 'короткая пауза Telegram — проверка продолжена и завершена')

    # тихие: неделю без историй — заглядываем раз в 2,5 дня, без проверки — раз в 12 часов
    pid = next(p for p, n in NAMES.items() if n == 'person_05')
    with g.ledger.db:
        g.ledger.db.execute('DELETE FROM visits WHERE peer=?', (pid,))
        g.ledger.db.execute('INSERT OR REPLACE INTO waiting VALUES(?,?)', (pid, int(time.time()) - 8 * 86400))
    g.ledger.wait_for_story(pid)
    ok(g.ledger.quiet_since(pid) <= time.time() - 8 * 86400, 'повторное ожидание не сдвигает начало тишины')
    now = time.time()
    ok(g.story_wait('main_acc', pid, now, alive=True) == gw.QUIET_WAIT, 'тихий — раз в 2,5 дня')
    ok(g.story_wait('main_acc', pid, now, alive=False) == gw.BLIND_QUIET_WAIT, 'тихий без пакетной проверки — раз в 12 ч')
    other = next(p for p, n in NAMES.items() if n == 'person_04')
    with g.ledger.db:
        g.ledger.db.execute('INSERT OR REPLACE INTO waiting VALUES(?,?)', (other, int(now)))
    ok(g.story_wait('main_acc', other, now, alive=True) == gw.NO_STORY_WAIT, 'недавний — через 6 ч')
    ok(g.story_wait('main_acc', other, now, alive=False) == gw.BLIND_WAIT, 'недавний без проверки — через 3 ч')

    # визиты не кончаются: после шестого — раз в 2 дня
    import growth
    led = Ledger(':memory:')
    for step in range(1, 10):
        row = led.begin('main_acc', 'x', 42, step, '🔥', 'schedule')
        with led.db:
            led.db.execute('UPDATE schedule SET due=0 WHERE peer=42')
        got, due = led.confirm_visit(42, row)
        ok(got == step and abs(due - time.time() - growth.gap(step) * 86400) < 5, f'визит {step}: перерыв {growth.gap(step)} дн.')
    ok(growth.gap(6) == 2 and growth.gap(9) == 2, 'после шестого визита — раз в 2 дня')



asyncio.run(main())
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
