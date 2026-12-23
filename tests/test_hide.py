"""Модельная проверка «Скрыть мои истории от»: по одному человеку, из дневного лимита поиска, без блокировки."""
import asyncio, os, sys, tempfile, time
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
gw.RESOLVE_SPREAD = 0
from growth import Ledger
from telethon import types, functions, errors


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


class Fake:
    def __init__(self):
        self.blocked = []; self.resolved = []; self.flood = False

    def is_connected(self): return True

    async def get_me(self): return types.User(id=1, username='main_acc', access_hash=1)

    async def get_entity(self, x):
        name = x.lstrip('@'); self.resolved.append(name)
        if self.flood:
            raise errors.FloodWaitError(request=None, capture=600)
        if name == 'gone_person':
            raise errors.UsernameNotOccupiedError(request=None)
        return types.User(id=abs(hash(name)) % 10**6 + 10, username=name, access_hash=7)

    async def __call__(self, req):
        if isinstance(req, functions.contacts.BlockRequest):
            ok(req.my_stories_from is True, 'только «Скрыть истории», не блокировка')
            self.blocked.append(req.id.username); return True
        raise AssertionError(req)


async def main():
    (TMP / 'exclusions.txt').write_text('@Hidden_one\n@gone_person\nhidden_two\n', 'utf-8')
    g = gw.Gateway(Ledger(str(TMP / 'a.sqlite3')))
    c = Fake()
    g.clients = {'main_acc': (1, c)}
    g.register('main_acc')
    with g.ledger.db:
        g.ledger.db.execute('UPDATE accounts SET added=0')
    for _ in range(5):
        await g.hide_one('main_acc')
    done = g.hidden('main_acc')
    ok(c.blocked == ['hidden_one', 'hidden_two'], 'двое скрыты, по одному за раз')
    ok(done == {'gone_person': 'нет такого @имени', 'hidden_one': 'скрыто', 'hidden_two': 'скрыто'}, 'итог записан')
    ok(c.resolved == ['gone_person', 'hidden_one', 'hidden_two'], 'каждое имя ищется один раз')
    ok(g.resolve_state(1)[1] == 3, 'поиски засчитаны в дневной лимит')

    # Лимит исчерпан — не ищем.
    (TMP / 'exclusions.txt').write_text('@new_one\n', 'utf-8')
    with g.ledger.db:
        g.ledger.db.execute('UPDATE resolve_budget SET n=cap')
    await g.hide_one('main_acc')
    ok('new_one' not in c.resolved, 'без остатка лимита поиска не ищем')

    # Ограничение поиска — запись блока, без паузы аккаунта.
    with g.ledger.db:
        g.ledger.db.execute('UPDATE resolve_budget SET n=0')
    c.flood = True
    await g.hide_one('main_acc')
    ok('main_acc' not in g.paused and g.resolve_state(1)[2] > time.time() and 'new_one' not in g.hidden('main_acc'),
       'ограничение поиска — ждём, аккаунт не на паузе, человек остаётся в очереди')
    print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')


asyncio.run(main())
