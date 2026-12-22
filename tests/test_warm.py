"""Модельная проверка C5: тёплые люди."""
import asyncio, os, sys, tempfile, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
from growth import Ledger
from telethon import types, functions


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


NOW = datetime.now(timezone.utc)


def U(i, name, **kw):
    return types.User(id=i, username=name, access_hash=1000 + i, **kw)


VIEWERS = [U(11, 'viewer_one'), U(12, 'reactor_two'), U(13, None), U(14, 'some_bot', bot=True),
           U(15, 'hidden_one'), U(16, 'excluded_guy'), U(17, 'already_list')]


class D:
    def __init__(self, e): self.entity, self.is_user = e, isinstance(e, types.User)


class Fake:
    def __init__(self, uid, handle):
        self.uid, self.handle, self.calls, self.resolves = uid, handle, [], 0

    def is_connected(self): return True

    async def get_me(self): return types.User(id=self.uid, username=self.handle, access_hash=1)

    async def get_entity(self, x):
        if isinstance(x, str):
            self.resolves += 1
            raise AssertionError('поиск по имени не ожидался: ' + x)
        return {u.id: u for u in VIEWERS + [U(21, 'writer_one')]}[x.user_id]

    async def iter_dialogs(self, limit):
        for e in [U(21, 'writer_one'), types.Chat(id=5, title='g', photo=types.ChatPhotoEmpty(), participants_count=1, date=None, version=1), U(self.uid, self.handle)]:
            yield D(e)

    async def __call__(self, req):
        self.calls.append(type(req).__name__)
        if isinstance(req, functions.stories.GetPeerStoriesRequest):
            if isinstance(req.peer, types.InputPeerSelf):
                st = [types.StoryItem(id=5, date=NOW - timedelta(hours=3), expire_date=NOW + timedelta(hours=20), media=types.MessageMediaEmpty())]
                return types.stories.PeerStories(stories=types.PeerStories(peer=types.PeerUser(self.uid), stories=st), chats=[], users=[])
            st = [types.StoryItem(id=1, date=NOW, expire_date=NOW + timedelta(hours=5), media=types.MessageMediaEmpty(), public=True, caption='')]
            return types.stories.PeerStories(stories=types.PeerStories(peer=types.PeerUser(getattr(req.peer, "user_id", None) or req.peer.id), stories=st, max_read_id=0), chats=[], users=[])
        if isinstance(req, functions.stories.GetStoriesArchiveRequest):
            old = types.StoryItem(id=2, date=NOW - timedelta(days=5), expire_date=NOW - timedelta(days=4), media=types.MessageMediaEmpty())
            return types.stories.Stories(count=1, stories=[old], chats=[], users=[])
        if isinstance(req, functions.stories.GetStoryViewsListRequest):
            assert req.id == 5, 'старые истории не запрашиваются'
            views = [types.StoryView(user_id=u.id, date=NOW, reaction=types.ReactionEmoji('🔥') if u.id == 12 else None,
                                     blocked_my_stories_from=(u.id == 15)) for u in VIEWERS]
            return types.stories.StoryViewsList(count=len(views), views_count=len(views), forwards_count=0, reactions_count=1,
                                                views=views, chats=[], users=VIEWERS, next_offset=None)
        if isinstance(req, functions.stories.SendReactionRequest):
            return types.Updates(updates=[], users=[], chats=[], date=datetime.now(), seq=0)
        raise AssertionError(req)


async def main():
    (TMP / 'exclusions.txt').write_text('@excluded_guy — не трогать\n')
    g = gw.Gateway(Ledger(str(TMP / 'a.sqlite3')))
    A = Fake(1, 'main_acc'); B = Fake(2, 'second_acc')
    g.clients = {'main_acc': (1, A), 'second_acc': (2, B)}
    await g.run('start', dict(handle='main_acc', owner='anton', names=['already_list'], confirmed=True, pool=True, fallback='🔥'))
    g.bind('reactor_two', 'second_acc')   # уже закреплён за другим аккаунтом
    await g.warm.run_once('main_acc')
    w = g.jobs.get('warm', {}).get('authors', {})
    ok(set(w) == {'viewer_one', 'reactor_two', 'writer_one'}, f'в «Тёплые»: зрители, реакции, писавшие: {sorted(w)}')
    ok('hidden_one' not in w and 'excluded_guy' not in w and 'some_bot' not in w, 'скрытые от историй, исключения и боты пропущены')
    ok('already_list' not in w, 'кто уже в другом списке — не дублируется')
    ok(g.assign['viewer_one'] == 'main_acc' and g.assign['reactor_two'] == 'second_acc', 'закрепление: за откликнувшимся аккаунтом, прежнее сохраняется')
    peers = {r[0] for r in g.ledger.db.execute('select author from user_peers where owner=1')}
    ok({'viewer_one', 'writer_one'} <= peers, 'пропуск сохранён — поиск по имени не нужен')
    src = dict(g.ledger.db.execute('select author,source from warm_people'))
    ok(src.get('reactor_two') == 'реакция на историю' and src.get('writer_one') == 'писал аккаунту', f'источники записаны: {src}')
    # визит без поиска по имени
    g.ledger.db.execute('DELETE FROM resolve_budget')
    for n in list(g.jobs['warm']['authors']):
        g.jobs['warm']['authors'][n] = 0 if n != 'reactor_two' else time.time() + 999
    for _ in range(3):
        await g.tick('main_acc')
    ok(A.resolves == 0 and A.calls.count('SendReactionRequest') == 3, f'визиты тёплым без поиска по имени, реакций {A.calls.count("SendReactionRequest")}')
    # повторный сбор не дублирует
    before = len(g.jobs['warm']['authors'])
    await g.warm.run_once('main_acc')
    ok(len(g.jobs['warm']['authors']) == before, 'повторный сбор ничего не дублирует')
    ok(g.warm.view()['inSchedule'] == before, f'сводка для панели: {g.warm.view()}')
    # список «Тёплые» переживает перезапуск
    g2 = gw.Gateway(Ledger(str(TMP / 'a.sqlite3'))); g2.clients = g.clients
    g2.restore_jobs()
    ok('warm' in g2.jobs, '«Тёплые» восстанавливаются после перезапуска')


asyncio.run(main())
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
