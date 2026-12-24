"""Модельная проверка выгрузки людей из чатов: медленно, только с историями, без поиска по @имени."""
import asyncio, os, sys, tempfile, time
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
import chats as ch
gw.RESOLVE_SPREAD = 0
from growth import Ledger
from telethon import types, functions, errors


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


def person(i, name, stories=True, **kw):
    return types.User(id=1000 + i, username=name, access_hash=500 + i,
                      stories_max_id=types.RecentStory(max_id=3) if stories else None, **kw)


class Fake:
    def __init__(self):
        self.calls = []; self.flood = None; self.hidden = set(); self.dialog_chats = []
        self.members = [person(0, 'biz_anna'), person(1, 'biz_boris', stories=False), person(2, 'shop_bot', bot=True),
                        person(3, 'hidden_one'), person(4, None), person(5, 'biz_vera'), person(6, 'biz_gleb'),
                        person(7, 'biz_dina', stories=False, status=types.UserStatusRecently()),
                        person(8, 'biz_long', stories=False, status=types.UserStatusEmpty())]

    def is_connected(self): return True

    async def iter_dialogs(self, limit=None):
        for e in self.dialog_chats:
            yield type('D', (), {'entity': e})()

    async def get_me(self): return types.User(id=1, username='main_acc', access_hash=1)

    async def get_entity(self, x):
        if isinstance(x, types.InputPeerUser):
            return next(u for u in self.members if u.id == x.user_id and u.access_hash == x.access_hash)
        self.calls.append(('resolve', x))
        if x == '@news_channel':
            return types.Channel(id=77, title='n', photo=types.ChatPhotoEmpty(), date=None, access_hash=9, broadcast=True)
        if x == '@secret_chat':
            return types.Channel(id=88, title='s', photo=types.ChatPhotoEmpty(), date=None, access_hash=3, megagroup=True, left=True)
        if x == '@gone_chat':
            raise errors.UsernameNotOccupiedError(request=None)
        return types.Channel(id=55, title='b', photo=types.ChatPhotoEmpty(), date=None, access_hash=8, megagroup=True, left=True)

    async def __call__(self, req):
        if self.flood:
            raise self.flood
        self.calls.append(type(req).__name__)
        if isinstance(req, functions.contacts.SearchRequest):
            mk = lambda i, u, n, title='Бизнес', mega=True: types.Channel(
                id=i, title=title, photo=types.ChatPhotoEmpty(), date=None, access_hash=i * 10, megagroup=mega,
                broadcast=not mega, username=u, participants_count=n, left=True)
            return types.contacts.Found(my_results=[], results=[], users=[], chats=[
                mk(501, 'Found_Biz', 2500), mk(502, 'tiny_biz', 120), mk(503, 'crypto_biz', 5000, 'Крипта и бизнес'),
                mk(504, 'news_biz', 9000, mega=False), mk(505, 'biz_chat', 3000), mk(506, None, 4000)])
        if isinstance(req, functions.channels.GetFullChannelRequest):
            from types import SimpleNamespace
            hidden = req.channel.channel_id in (66, 88)
            return SimpleNamespace(full_chat=SimpleNamespace(participants_hidden=hidden, can_view_participants=not hidden))
        if isinstance(req, functions.channels.GetParticipantsRequest) and req.channel.channel_id == 66:
            return types.channels.ChannelParticipants(count=2, participants=[
                types.ChannelParticipantCreator(user_id=9, admin_rights=types.ChatAdminRights(), rank=None)],
                chats=[], users=[person(9, 'chat_owner')])
        if isinstance(req, functions.messages.GetHistoryRequest):
            from datetime import datetime, timezone, timedelta
            now = datetime.now(timezone.utc)
            authors = [person(20, 'talk_ira'), person(21, 'talk_oleg', stories=False), person(22, 'year_post'),
                       person(24, 'just_wrote', stories=False),
                       person(23, 'ancient_post')]
            if req.offset_id:
                return types.messages.ChannelMessages(pts=1, count=3, messages=[], chats=[], users=[], topics=[])
            msgs = [types.Message(id=300, peer_id=types.PeerChannel(66), date=now, message='a', from_id=types.PeerUser(1020)),
                    types.Message(id=299, peer_id=types.PeerChannel(66), date=now - timedelta(days=60), message='b',
                                  from_id=types.PeerUser(1021)),
                    types.Message(id=298, peer_id=types.PeerChannel(66), date=now, message='e', from_id=types.PeerUser(1024)),
                    types.Message(id=100, peer_id=types.PeerChannel(66), date=now - timedelta(days=200), message='c',
                                  from_id=types.PeerUser(1022)),
                    types.Message(id=50, peer_id=types.PeerChannel(66), date=now - timedelta(days=400), message='d',
                                  from_id=types.PeerUser(1023))]
            return types.messages.ChannelMessages(pts=1, count=3, messages=msgs, chats=[], users=authors, topics=[])
        if isinstance(req, functions.channels.GetParticipantsRequest):
            ok(req.limit == ch.PAGE, 'страница по 200')
            part = self.members[req.offset:req.offset + 4]
            return types.channels.ChannelParticipants(
                count=len(self.members), participants=[types.ChannelParticipant(user_id=u.id, date=None) for u in part],
                chats=[], users=part)
        return True


async def main():
    (TMP / 'exclusions.txt').write_text('@hidden_one\n', 'utf-8')
    (TMP / 'chats.txt').write_text('# утверждено\n@gone_chat\nhttps://t.me/news_channel\n@secret_chat\nt.me/Biz_Chat\n', 'utf-8')
    ok(ch.approved_chats() == ['gone_chat', 'news_channel', 'secret_chat', 'biz_chat'], 'список чатов читается из ссылок и @имён')
    g = gw.Gateway(Ledger(str(TMP / 'a.sqlite3')))
    c = Fake()
    g.clients = {'main_acc': (1, c)}
    g.register('main_acc')
    with g.ledger.db:
        g.ledger.db.execute('UPDATE accounts SET added=0')
    ok(g.chats.caps('main_acc') == (ch.JOIN_DAY, ch.PEOPLE_DAY), 'обычные лимиты')
    g.mark_login('main_acc')
    ok(g.chats.caps('main_acc') == (ch.JOIN_DAY // 2, ch.PEOPLE_DAY // 2), 'после входа — вдвое меньше')

    async def run():
        g.chats.last.clear()
        await g.chats.step('main_acc')

    await run()
    ok(g.chats.rows('main_acc')['gone_chat']['status'] == 'нет такого чата', 'несуществующий чат пропущен')
    await run()
    ok(g.chats.rows('main_acc')['news_channel']['status'] == 'не группа', 'канал не трогаем')
    ok('JoinChannelRequest' not in c.calls, 'в каналы не вступаем')
    await run()
    ok(g.chats.rows('main_acc')['secret_chat']['status'] == 'участники скрыты', 'скрытый чат распознан по карточке')
    ok('JoinChannelRequest' not in c.calls and g.chats.today('main_acc')['joins'] == 0, 'в скрытый чат не вступаем, лимит не тратим')
    await run()
    rows = g.chats.rows('main_acc')
    ok(rows['biz_chat']['status'] == 'вступили', 'вступили в чат')
    ok(c.calls.count('JoinChannelRequest') == 1 and 'UpdateNotifySettingsRequest' in c.calls, 'одно вступление, уведомления выключены')
    ok(g.chats.today('main_acc')['joins'] == 1, 'вступление засчитано в дневной лимит')

    # Без перерыва второй шаг не делается.
    n = len(c.calls)
    await g.chats.step('main_acc')
    ok(len(c.calls) == n, 'не чаще одного действия за цикл')

    await run()
    peers = dict(g.ledger.db.execute('SELECT author,hash FROM user_peers WHERE owner=1'))
    ok(set(peers) == {'biz_anna', 'biz_boris'}, 'взяты люди с @именем, статус не важен (не бот, не исключение, без @имени — нет)')
    await run()
    peers = dict(g.ledger.db.execute('SELECT author,hash FROM user_peers WHERE owner=1'))
    ok({'biz_vera', 'biz_gleb', 'biz_dina'} <= set(peers) and peers['biz_vera'] == 505,
       'вторая страница, ключ доступа сохранён')
    await run()
    peers = dict(g.ledger.db.execute('SELECT author,hash FROM user_peers WHERE owner=1'))
    ok('biz_long' in peers, '«был давно» тоже берём — статус не учитываем')
    ok(g.chats.rows('main_acc')['biz_chat']['status'] == 'готово', 'чат пройден до конца')
    ok(set(g.jobs['found']['authors']) == {'biz_anna', 'biz_boris', 'biz_vera', 'biz_gleb', 'biz_dina', 'biz_long'}, 'люди в расписании «Из поиска»')
    ok(all(g.assign[n] == 'main_acc' for n in peers), 'закреплены за выгрузившим аккаунтом')
    used = g.resolve_state(1)[1]
    ok(used == 4, 'поиск по @имени потрачен только на четыре чата, не на людей')

    # Визит к человеку из чата не тратит поиск.
    p = await g.person(c, 'biz_vera', 1)
    ok(p.id == 1005 and g.resolve_state(1)[1] == used, 'визит без поиска по @имени')

    # Повторно тех же людей не берём; ограничение Telegram откладывает выгрузку, аккаунт не на паузе.
    (TMP / 'chats.txt').write_text('@second_chat\n', 'utf-8')
    c.flood = errors.FloodWaitError(request=None, capture=900)
    await run()
    ok(g.chats.block['main_acc'] > time.time() + 900 and 'main_acc' not in g.paused, 'пауза только у выгрузки')
    c.flood = None
    await run()
    ok(g.chats.rows('main_acc').get('second_chat', {}).get('status', 'ждёт') == 'ждёт', 'во время паузы ничего не делаем')
    g.chats.block.clear()
    await run(); await run(); await run()
    ok(g.chats.rows('main_acc')['second_chat']['taken'] == 0, 'уже взятых людей повторно не берём')

    # Дневной лимит людей.
    g.chats.count('main_acc', people=10 ** 6)
    n = len(c.calls)
    await run()
    ok(len(c.calls) == n, 'дневной лимит людей останавливает выгрузку')
    # Чат, в который вступили с телефона, находится без поиска по @имени и без вступления.
    g.chats.count('main_acc', people=-10 ** 6)
    g.chats.dialogs_at.clear()
    c.dialog_chats = [types.Channel(id=66, title='p', photo=types.ChatPhotoEmpty(), date=None, access_hash=6,
                                    megagroup=True, username='Phone_Chat')]
    (TMP / 'chats.txt').write_text('@unknown_chat\n@phone_chat\n', 'utf-8')
    used = g.resolve_state(1)[1]; joins = c.calls.count('JoinChannelRequest')
    await run()
    r = g.chats.rows('main_acc')['phone_chat']
    ok(r['status'] == 'по сообщениям' and r['cid'] == 66, 'чат с телефона найден; участники скрыты — сразу по сообщениям')
    ok(g.resolve_state(1)[1] == used and c.calls.count('JoinChannelRequest') == joins, 'без поиска и без вступления')
    # Скрытые участники (видны только админы) → авторы сообщений за 30 дней.
    await run()
    r = g.chats.rows('main_acc')['phone_chat']
    peers = {a for (a,) in g.ledger.db.execute('SELECT author FROM user_peers')}
    ok('talk_ira' in peers and 'year_post' in peers and 'talk_oleg' in peers and 'ancient_post' not in peers,
       'авторы за год взяты, статус не важен; старше года — нет')
    ok('just_wrote' in peers, 'писал в чат за месяц — считается заходившим, даже без статуса')
    ok(r['status'] == 'готово', 'дошли до сообщений старше года — чат пройден')
    ok('ReadHistoryRequest' not in c.calls, 'сообщения не отмечаются прочитанными')
    # Поиск новых чатов: когда запас мал — ищем штатным поиском, без лимита поиска по @имени.
    g.chats.block.clear()
    (TMP / 'chats.txt').write_text('', 'utf-8')
    used = g.resolve_state(1)[1]
    await g.chats.find('main_acc')
    pool = g.chats.pool('main_acc')
    ok(set(pool) == {'found_biz'}, 'в запас: открытая группа от 300 человек; мелкие, крипта, каналы, уже известные — нет')
    ok(pool['found_biz'] == (501, 5010), 'ключ доступа к найденному чату сохранён')
    n = len(c.calls)
    await g.chats.find('main_acc')
    ok(len(c.calls) == n, 'поиск не чаще раза в 2 часа')
    g.chats.count('main_acc', joins=-100, probes=-100)
    await run()
    r = g.chats.rows('main_acc')['found_biz']
    ok(r['status'] == 'вступили' and g.resolve_state(1)[1] == used, 'найденный чат: вступили без поиска по @имени')
    # Рост лимитов: +10% за спокойный день, ограничение сбрасывает.
    base = g.chats.caps('main_acc')
    g.discovery.put('chats_calm:main_acc', str(time.time() - 5 * 86400))
    grown = g.chats.caps('main_acc')
    ok(grown[1] > base[1], 'лимит людей растёт со спокойными днями')
    g.discovery.put('chats_calm:main_acc', str(time.time() - 100 * 86400))
    ok(g.chats.caps('main_acc')[1] <= base[1] * 2, 'не больше чем вдвое')
    print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ: выгрузка из чатов')


asyncio.run(main())
