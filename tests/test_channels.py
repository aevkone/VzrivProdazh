"""Модельная проверка: каналы → группа комментариев → комментаторы, без вступления и без поиска по @имени."""
import asyncio, json, os, sys, tempfile, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
import chats as ch
from growth import Ledger
from telethon import types, functions, errors


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


def chan(i, name, n, title='Родословная', broadcast=True):
    return types.Channel(id=i, title=title, photo=types.ChatPhotoEmpty(), date=None, access_hash=i * 7,
                         broadcast=broadcast, megagroup=not broadcast, username=name, participants_count=n)


class Fake:
    def __init__(self):
        self.calls = []; self.free = True

    def is_connected(self): return True

    async def iter_dialogs(self, limit=None):
        return
        yield

    async def __call__(self, req):
        self.calls.append(type(req).__name__)
        if isinstance(req, functions.channels.CheckSearchPostsFloodRequest):
            return SimpleNamespace(query_is_free=self.free, remains=0 if not self.free else 5)
        if isinstance(req, functions.channels.SearchPostsRequest) and getattr(self, 'premium', False):
            raise errors.PremiumAccountRequiredError(request=None)
        if isinstance(req, functions.contacts.SearchRequest):
            return SimpleNamespace(chats=[chan(30, 'family_tree_ch', 2000), chan(31, 'rod_chat', 900, 'Генеалогия', False)])
        if isinstance(req, functions.channels.SearchPostsRequest):
            ok(req.allow_paid_stars is None, 'платный поиск не используется')
            return SimpleNamespace(chats=[chan(10, 'rod_history', 800), chan(11, 'tiny', 50),
                                          chan(12, 'crypto_rod', 9000, 'Крипта'), chan(13, 'nocomments', 5000)])
        if isinstance(req, functions.channels.GetChannelRecommendationsRequest):
            self.seeds = getattr(self, 'seeds', []) + [req.channel.channel_id]
            base = 1000 + 10 * len(self.seeds)
            return SimpleNamespace(chats=[chan(base, f'similar{base}', 5000, 'Похожий канал'),
                                          chan(base + 1, f'small{base}', 500, 'Маленький')])
        if isinstance(req, functions.channels.GetFullChannelRequest):
            cid = req.channel.channel_id
            if cid == 10:
                return SimpleNamespace(full_chat=SimpleNamespace(linked_chat_id=20),
                                       chats=[chan(10, 'rod_history', 800), chan(20, None, 100, 'Обсуждение', False)])
            return SimpleNamespace(full_chat=SimpleNamespace(linked_chat_id=None), chats=[])
        if isinstance(req, functions.messages.GetHistoryRequest):
            ok(req.peer.channel_id == 20, 'читается группа комментариев')
            now = datetime.now(timezone.utc)
            m = lambda i, u, d=0: types.Message(id=i, peer_id=types.PeerChannel(20), date=now - timedelta(days=d),
                                                message='x', from_id=types.PeerUser(u))
            return types.messages.ChannelMessages(pts=1, count=2, topics=[], chats=[], messages=[m(5, 301), m(4, 302)], users=[
                types.User(id=301, min=True, access_hash=1, username='commenter_a'),
                types.User(id=302, access_hash=302, username='commenter_b', status=types.UserStatusRecently())])
        if isinstance(req, functions.users.GetUsersRequest):
            ok(all(isinstance(r, types.InputUserFromMessage) for r in req.id), 'урезанные авторы — по ссылке на сообщение')
            return [types.User(id=301, access_hash=3011, username='commenter_a', status=types.UserStatusRecently())]
        if isinstance(req, functions.channels.JoinChannelRequest):
            raise AssertionError('вступление не нужно')
        return True


async def main():
    g = gw.Gateway(Ledger(str(TMP / 'a.sqlite3')))
    c = Fake()
    g.clients = {'main_acc': (1, c)}
    g.register('main_acc')
    with g.ledger.db:
        g.ledger.db.execute('UPDATE accounts SET added=0')
    await g.chats.find_channels('main_acc')
    pool = {r[0]: r[1] for r in g.ledger.db.execute('SELECT name,status FROM channel_pool')}
    ok(set(pool) == {'rod_history', 'nocomments'}, 'тематические каналы в запасе; мелкие и крипта — нет')
    n = c.calls.count('SearchPostsRequest')
    await g.chats.find_channels('main_acc')
    ok(c.calls.count('SearchPostsRequest') == n, 'поиск постов не чаще раза в 2 часа')
    ok(c.calls.count('GetChannelRecommendationsRequest') == 1, 'похожие каналы ищутся и без каналов с комментариями')

    async def run():
        g.chats.last.clear()
        await g.chats.step('main_acc')

    await run(); await run()
    rows = g.chats.rows('main_acc')
    ok(rows['c:rod_history']['status'] == 'комментарии' and rows['c:rod_history']['cid'] == 20, 'группа комментариев найдена')
    st = dict(g.ledger.db.execute('SELECT name,status FROM channel_pool'))
    ok(st['nocomments'] == 'без комментариев', 'канал без комментариев пропущен')
    used = g.resolve_state(1)[1]
    await run()
    peers = dict(g.ledger.db.execute('SELECT author,hash FROM user_peers WHERE owner=1'))
    ok(peers == {'commenter_a': 3011, 'commenter_b': 302}, 'комментаторы взяты с полным ключом доступа')
    ok(g.resolve_state(1)[1] == used == 0, 'поиск по @имени не тратится')
    ok(set(g.jobs['found']['authors']) == {'commenter_a', 'commenter_b'}, 'комментаторы в расписании')

    # Бесплатные запросы кончились — платные не используются.
    g.ledger.db.execute("UPDATE channel_pool SET status='готово'")
    g.discovery.put('channels_search:main_acc', '{}')
    c.free = False
    n = c.calls.count('SearchPostsRequest')
    await g.chats.find_channels('main_acc')
    ok(c.calls.count('SearchPostsRequest') == n, 'без бесплатных запросов поиск постов не идёт')
    # Без Premium: поиск постов недоступен → тематический поиск по названию.
    c.free = True
    c.premium = True
    g.discovery.put('channels_search:main_acc', '{}')
    await g.chats.find_channels('main_acc')
    ok(g.discovery.get('posts_premium:main_acc') == '1', 'отсутствие Premium запомнено')
    names = {r[0] for r in g.ledger.db.execute('SELECT name FROM channel_pool')}
    pool = set(g.chats.pool('main_acc'))
    ok('family_tree_ch' in names and 'rod_chat' in pool, 'по названию: канал в каналы, чат — в очередь чатов')

    # --- Бесконечная очередь каналов.
    qs = [ch.channel_query(i) for i in range(2000)]
    ok(qs[0][1] == 'тема' and qs[1][1] == 'бизнес' and qs[1][2] == ch.CHANNEL_MIN, 'запросы: род и предприниматели по очереди')
    ok(len({q for q, _, _ in qs}) > 500, f'разных запросов много ({len({q for q, _, _ in qs})})')
    ok(any('Москва' in q for q, _, _ in qs) and any(q.startswith('генеалогия ') for q, _, _ in qs), 'темы с городами и формами')
    # Похожие каналы: каждый раз от нового канала; от делового — помечаются деловыми.
    db = g.ledger.db
    with db:
        db.execute("INSERT INTO channel_pool VALUES('main_acc',500,5,'biz_channel','Бизнес клуб',9000,'бизнес','новый',?)",
                   (int(time.time()),))
    seeds = []
    for _ in range(3):
        st = json.loads(g.discovery.get('channels_search:main_acc') or '{}')
        st.update(posts_at=time.time(), rec_at=0)
        g.discovery.put('channels_search:main_acc', json.dumps(st))
        await g.chats.find_channels('main_acc')
        seeds.append(c.seeds[-1])
    ok(len(set(seeds)) == 3, 'похожие каналы — каждый раз от другого канала')
    ok(500 in seeds, 'деловой канал тоже источник похожих')
    biz = [r for r in db.execute("SELECT source FROM channel_pool WHERE source='похожие-бизнес'")]
    ok(len(biz) == 1, 'похожие на деловой канал — деловые; мелкие деловые (<1000) не берутся')
    # Очередь большая — поиск реже; очень большая — пауза.
    with db:
        for k in range(ch.CHANNELS_LOW):
            db.execute("INSERT INTO channel_pool VALUES('main_acc',?,1,?,'Канал',5000,'тема','новый',0)", (3000 + k, f'q{k}'))
    st = json.loads(g.discovery.get('channels_search:main_acc'))
    st.update(posts_at=time.time() - ch.POSTS_EVERY - 10, rec_at=time.time())
    g.discovery.put('channels_search:main_acc', json.dumps(st))
    n = len(c.calls)
    await g.chats.find_channels('main_acc')
    ok(len(c.calls) == n, 'очередь больше 40 — поиск втрое реже')
    st['posts_at'] = time.time() - 3 * ch.POSTS_EVERY - 10
    g.discovery.put('channels_search:main_acc', json.dumps(st))
    await g.chats.find_channels('main_acc')
    ok(len(c.calls) > n, 'но не останавливается')
    with db:
        for k in range(ch.CHANNELS_MAX):
            db.execute("INSERT INTO channel_pool VALUES('main_acc',?,1,?,'Канал',5000,'тема','новый',0)", (5000 + k, f'w{k}'))
    g.discovery.put('channels_search:main_acc', '{}')
    n = len(c.calls)
    await g.chats.find_channels('main_acc')
    ok(len(c.calls) == n, 'очередь больше 300 — пополнение на паузе')
    # Семьи каналов открываются по очереди.
    fams = [ch.family(dict(db.execute('SELECT name,source FROM channel_pool'))[g.chats.next_channel('main_acc')[2]])
            for _ in range(2)]
    ok(fams == ['бизнес', 'род'] or fams == ['род', 'бизнес'], f'род и предприниматели по очереди ({fams})')
    # Перечитывание через 3 недели — только новые комментарии.
    old = int(time.time()) - 22 * 86400
    with db:
        db.execute("UPDATE chat_harvest SET status='готово', at=? WHERE chat='c:rod_history'", (old,))
        db.execute("DELETE FROM channel_pool")
    ok(g.chats.reread('main_acc'), 'старый прочитанный канал снова в чтении')
    ok(g.chats.rows('main_acc')['c:rod_history']['status'] == 'комментарии', 'статус «комментарии»')
    ok(not g.chats.reread('main_acc'), 'одновременно — один канал')
    ok(float(g.discovery.get('reread:main_acc:c:rod_history')) == old, 'граница — прошлое чтение')
    # Выдохшийся канал: страницы подряд без новых людей — переходим к следующему.
    g.discovery.put('dry:main_acc:c:rod_history', '0')
    for k in range(ch.DRY_PAGES):
        row = g.chats.rows('main_acc')['c:rod_history']
        ok(row['status'] == 'комментарии', f'страница {k + 1}: канал ещё читается')
        await g.chats.history('main_acc', 1, c, 'c:rod_history', row, 100)
    ok(g.chats.rows('main_acc')['c:rod_history']['status'] == 'готово', f'{ch.DRY_PAGES} пустые страницы — канал выдохся')
    ok(g.discovery.get('dry:main_acc:c:rod_history') == '0', 'счёт пустых страниц сброшен для перечитывания')
    print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: каналы и комментаторы')


asyncio.run(main())
