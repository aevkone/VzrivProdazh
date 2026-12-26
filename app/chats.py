"""Люди из открытых чатов предпринимателей — сразу в расписание, без поиска по @имени.

Владелец утверждает список чатов: файл chats.txt в папке данных (не в репозитории),
строки «@имя_чата» или ссылки t.me/имя. Утверждение чата = одобрение его участников
(правило «незнакомые только после одобрения владельца»).

Рабочий аккаунт медленно вступает в чат (без сообщений, уведомления выключены, чат в архиве),
затем читает список участников страницами по 200. Берём всех людей с @именем (статус «был в сети» не учитываем;
у кого истории прямо сейчас — первыми), без ботов, исключений и тех, кто уже в работе.
Участник сохраняется вместе с ключом доступа (user_peers), поэтому визит к нему не тратит
дневной лимит поиска по @имени. Человек закреплён за аккаунтом, который его выгрузил.

Медленно: одно действие Telegram за цикл (вступление или одна страница), дневные лимиты
на вступления и новых людей, в первые трое суток после входа — вдвое меньше.
"""
import json
import re
import time
from datetime import datetime

from telethon import errors, functions, types

from growth import VISITS, data_dir, username
from candidates import OWNER


def log(message):
    print(time.strftime('%d.%m %H:%M:%S ') + message, flush=True)

CHATS_EVERY = 15 * 60        # одно действие на аккаунт раз в 15 минут
JOIN_DAY = 4                 # вступлений в день (свежий аккаунт — вдвое меньше)
PROBE_DAY = 10               # проверок карточек чатов в день (каждая — один поиск по @имени)
PEOPLE_DAY = 500             # новых людей в день (свежий аккаунт — вдвое меньше)
PAGE = 200
MAX_OFFSET = 10000
HISTORY_PAGE = 100            # чаты со скрытыми участниками: авторы сообщений
HISTORY_DAYS = 365           # авторы сообщений за последний год
HISTORY_MAX = 20000
SEEN_DAYS = 31               # «недавно заходил»: в сети не позже месяца назад (точнее Telegram не сообщает)
ACTIVE = ('вступили', 'по сообщениям')

# Поиск новых чатов: штатный поиск Telegram (contacts.Search) — без лимита поиска по @имени.
SEARCH_EVERY = 2 * 3600       # не чаще раза в 2 часа на аккаунт
SEARCH_DAY = 6                # поисков в день (новый/свежий аккаунт — вдвое меньше)
POOL_LOW = 15                 # держим запас непроверенных чатов не меньше этого
MIN_MEMBERS = 300
GROW = 0.10                   # +10% к лимитам за каждый спокойный день (без ограничений Telegram)
GROW_MAX = 2.0                # не больше чем вдвое от базовых лимитов
QUERIES = (
    'чат предпринимателей', 'бизнес чат', 'предприниматели', 'собственники бизнеса', 'клуб предпринимателей',
    'бизнес клуб', 'бизнес сообщество', 'нетворкинг', 'бизнес нетворкинг', 'малый бизнес', 'семейный бизнес',
    'бизнес завтрак', 'деловой клуб', 'эксперты чат', 'продюсеры', 'инфобизнес', 'наставники бизнес',
    'бизнес Москва', 'предприниматели Москвы', 'бизнес Санкт-Петербург', 'предприниматели Петербурга',
    'бизнес Екатеринбург', 'бизнес Казань', 'бизнес Новосибирск', 'бизнес Краснодар', 'бизнес Сочи',
    'бизнес Ростов', 'бизнес Самара', 'бизнес Нижний Новгород', 'бизнес Уфа', 'бизнес Челябинск',
    'бизнес Пермь', 'бизнес Воронеж', 'бизнес Тюмень', 'бизнес Калининград', 'бизнес Красноярск',
    'русские предприниматели Дубай', 'бизнес Дубай', 'бизнес Кипр', 'бизнес Турция', 'бизнес Сербия',
    'бизнес Казахстан', 'бизнес Минск', 'франшиза', 'бизнес идеи чат', 'стартап чат', 'инвесторы чат',
    'психологи чат', 'коучи чат', 'фитнес бизнес', 'бьюти бизнес', 'ресторанный бизнес', 'строительный бизнес',
    'юристы предприниматели', 'бухгалтеры предприниматели', 'риелторы чат', 'врачи частная практика',
)
# Каналы с комментариями: комментаторы — активные читатели. Группа комментариев читается без вступления.
CHANNEL_MIN = 1000            # бизнес-каналы из общего поиска
TOPIC_MIN = 300               # тематические каналы (родословная, подарки) — нишевые, бывают небольшими
POSTS_EVERY = 2 * 3600        # тематический поиск раз в 2 часа (посты — только бесплатно; без Premium — по названию)
RECOMMEND_EVERY = 2 * 3600    # «похожие каналы» от Telegram
CHANNELS_LOW = 40             # ниже — пополняем очередь каналов с обычной частотой
CHANNELS_MAX = 300            # выше — не пополняем (очередь и так на недели); между ними — втрое реже
REREAD_DAYS = 21              # прочитанный канал перечитываем через 3 недели — только новые комментарии
DRY_PAGE = 2                  # страница комментариев, давшая столько новых людей или меньше, — «пустая»
DRY_PAGES = 4                 # столько пустых страниц подряд — канал выдохся, переходим к следующему
# Поиск каналов чередует две семьи: род/генеалогия и предприниматели/эксперты. Запросов сотни, по кругу.
TOPICS = (
    'родословная', 'генеалогия', 'семейное древо', 'родословное древо', 'история семьи', 'мои предки',
    'поиск предков', 'архив предки', 'метрические книги', 'ревизские сказки', 'происхождение фамилии',
    'история рода', 'семейная история', 'подарок на юбилей', 'подарок родителям', 'подарок на годовщину свадьбы',
    'семейные ценности', 'наследие семьи',
)
TOPIC_FORMS = ('', 'канал', 'блог', 'клуб')
BUSINESS_TOPICS = (
    'предприниматели', 'бизнес', 'собственник бизнеса', 'бизнес клуб', 'эксперты', 'экспертный блог', 'личный бренд',
    'маркетинг', 'продажи', 'продюсер', 'наставник', 'коучинг', 'психология', 'саморазвитие', 'финансы',
    'инвестиции', 'недвижимость', 'юрист', 'бухгалтерия', 'HR', 'управление командой', 'стартапы', 'франшизы',
    'малый бизнес', 'семейный бизнес', 'нетворкинг', 'блог предпринимателя', 'бизнес завтраки', 'менеджмент',
    'руководитель', 'блогер', 'блог мамы', 'мамы предприниматели', 'материнство', 'психолог', 'семейный психолог',
    'коуч', 'нутрициолог', 'стилист', 'фотограф', 'путешествия', 'дизайн интерьера', 'женский клуб',
    'астролог', 'таролог', 'эзотерика', 'рукоделие', 'кулинарный блог', 'фитнес тренер', 'бьюти мастер',
)
BUSINESS_PLACES = ('', 'Москва', 'Петербург', 'Екатеринбург', 'Казань', 'Новосибирск', 'Краснодар', 'Сочи', 'Ростов',
                   'Самара', 'Нижний Новгород', 'Уфа', 'Дубай', 'Казахстан', 'Минск')
BUSINESS_SOURCES = ('бизнес', 'похожие-бизнес', 'поиск')


def channel_query(i):
    """i-й запрос поиска каналов: чётные — род, нечётные — предприниматели и эксперты.
    Возвращает (запрос, источник, минимум подписчиков)."""
    k = i // 2
    if i % 2 == 0:
        t, f = TOPICS[k % len(TOPICS)], TOPIC_FORMS[(k // len(TOPICS)) % len(TOPIC_FORMS)]
        return (t + ' ' + f).strip(), 'тема', TOPIC_MIN
    t, p = BUSINESS_TOPICS[k % len(BUSINESS_TOPICS)], BUSINESS_PLACES[(k // len(BUSINESS_TOPICS)) % len(BUSINESS_PLACES)]
    return (t + ' ' + p).strip(), 'бизнес', CHANNEL_MIN


def family(source):
    return 'бизнес' if source in BUSINESS_SOURCES else 'род'
# Не наша аудитория или спам-чаты: по названию.
STOP = re.compile(r'крипт|crypto|btc|ставк|казино|casino|бетт|арбитраж трафик|ваканси|подработ|работа |знакомств|18\+|'
                  r'взаимн|пиар|барахол|объявлен|такси|доставк|wildberries|\bwb\b|ozon|селлер|маркетплейс|'
                  r'p2p|форекс|forex|трейд|сигнал|раскрут|накрут|займ|кредит|заработ|пассивн|халяв|розыгрыш|слив', re.I)
SOURCE = 'чат'
LINK = re.compile(r'(?:https?://)?(?:t\.me/|telegram\.me/)?@?([A-Za-z][A-Za-z0-9_]{3,31})/?$')


def approved_chats():
    """Чаты из chats.txt по порядку; # — комментарий."""
    path = data_dir() / 'chats.txt'
    if not path.exists():
        return []
    out = []
    for line in path.read_text('utf-8').splitlines():
        line = line.split('#', 1)[0].strip()
        m = LINK.fullmatch(line.split()[0]) if line else None
        if m and m[1].lower() not in out:
            out.append(m[1].lower())
    return out


def has_stories(user):
    return user.stories_max_id is not None and not user.stories_unavailable


def recent(user):
    """Заходил в Telegram за последний месяц. «Был давно» (UserStatusEmpty) и без статуса — нет."""
    st = user.status
    if isinstance(st, (types.UserStatusOnline, types.UserStatusRecently, types.UserStatusLastWeek,
                       types.UserStatusLastMonth)):
        return True
    if isinstance(st, types.UserStatusOffline):
        return time.time() - st.was_online.timestamp() <= SEEN_DAYS * 86400
    return False


class Chats:
    def __init__(self, gateway):
        self.g = gateway
        self.db = gateway.ledger.db
        self.block = {}       # аккаунт → время, до которого выгрузка отложена (ограничение Telegram)
        self.last = {}
        self.pace_base = 60      # обычный темп; служба передаёт свой PACE
        self.why = ''
        self.flip = {}
        self.turns = {}
        self.dialogs = {}
        self.dialogs_at = {}
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS chat_harvest(handle TEXT, chat TEXT, status TEXT, cid INTEGER, '
                            'chash INTEGER, offset INTEGER, taken INTEGER, seen INTEGER, at INTEGER, '
                            'PRIMARY KEY(handle, chat))')
            self.db.execute('CREATE TABLE IF NOT EXISTS chat_pool(handle TEXT, chat TEXT, title TEXT, members INTEGER, '
                            'query TEXT, cid INTEGER, chash INTEGER, added INTEGER, PRIMARY KEY(handle, chat))')
            self.db.execute('CREATE TABLE IF NOT EXISTS channel_pool(handle TEXT, cid INTEGER, chash INTEGER, name TEXT, '
                            'title TEXT, members INTEGER, source TEXT, status TEXT, added INTEGER, PRIMARY KEY(handle, cid))')

    # --- дневные лимиты
    def today(self, handle):
        day = datetime.now().strftime('%Y-%m-%d')
        raw = json.loads(self.g.discovery.get(f'chats_day:{handle}') or '{}')
        return raw if raw.get('day') == day else dict(day=day, joins=0, people=0)

    def count(self, handle, **inc):
        d = self.today(handle)
        for k, v in inc.items():
            d[k] = d.get(k, 0) + v
        self.g.discovery.put(f'chats_day:{handle}', json.dumps(d))

    def slow(self, handle):
        """Новый аккаунт (первая неделя) или первые трое суток после входа — вдвое медленнее."""
        return self.g.fresh(handle) or self.g.pace(handle) > self.pace_base

    def growth(self, handle):
        """Постепенный рост: +10% за каждый спокойный день с запуска выгрузки, до двукратного.
        Любое ограничение Telegram по чатам сбрасывает рост."""
        key = f'chats_calm:{handle}'
        since = float(self.g.discovery.get(key) or 0)
        if not since:
            since = time.time()
            self.g.discovery.put(key, str(since))
        days = int((time.time() - since) // 86400)
        return min(GROW_MAX, 1 + GROW * days)

    def caps(self, handle):
        k = (0.5 if self.slow(handle) else 1) * self.growth(handle)
        return max(1, int(JOIN_DAY * k)), max(10, int(PEOPLE_DAY * k))

    def rows(self, handle):
        return {r[0]: dict(status=r[1], cid=r[2], chash=r[3], offset=r[4] or 0, taken=r[5] or 0, seen=r[6] or 0)
                for r in self.db.execute('SELECT chat,status,cid,chash,offset,taken,seen FROM chat_harvest WHERE handle=?',
                                         (handle,))}

    def save(self, handle, chat, **kw):
        row = self.rows(handle).get(chat, dict(status='ждёт', cid=None, chash=None, offset=0, taken=0, seen=0))
        row.update(kw)
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO chat_harvest VALUES(?,?,?,?,?,?,?,?,?)',
                            (handle, chat, row['status'], row['cid'], row['chash'], row['offset'], row['taken'],
                             row['seen'], int(time.time())))

    def view(self):
        out = []
        for h, c, s, o, t, seen, at in self.db.execute(
                'SELECT handle,chat,status,offset,taken,seen,at FROM chat_harvest ORDER BY at DESC'):
            out.append(dict(handle=h, chat=c, status=s, read=o, taken=t, seen=seen, at=at))
        days = {h: self.today(h) for h in self.g.clients}
        return dict(chats=out, approved=approved_chats(), today=days)

    def skip(self, uid):
        """Кого не брать: уже в работе или закреплены, исключения, скрытые истории, уже известные кандидаты."""
        names = self.g.candidates.known()
        names |= {r[0] for r in self.db.execute('SELECT author FROM candidates')}
        names |= {r[0] for r in self.db.execute('SELECT author FROM user_peers WHERE owner=?', (uid,))}
        try:
            names |= {r[0] for r in self.db.execute('SELECT name FROM story_hidden')}
        except Exception:
            pass
        return names

    # --- одно действие за цикл
    async def step(self, handle):
        g = self.g
        now = time.time()
        if (handle not in g.clients or not g.ready(handle) or g.read_blocked() or self.block.get(handle, 0) > now
                or now - self.last.get(handle, 0) < CHATS_EVERY - 5):
            return
        pool = self.pool(handle)
        chats = approved_chats() + [c for c in pool if c not in approved_chats()]
        joins, people = self.caps(handle)
        day = self.today(handle)
        if day['people'] >= people:
            return
        rows = self.rows(handle)
        for c, (cid, chash) in pool.items():
            rows.setdefault(c, dict(status='ждёт', cid=cid, chash=chash, offset=0, taken=0, seen=0))
        uid, client = g.clients[handle]
        waiting = [c for c in chats if rows.get(c, {}).get('status', 'ждёт') == 'ждёт']
        joined = [c for c in chats if rows.get(c, {}).get('status') == 'вступили']
        slow = [c for c in chats if rows.get(c, {}).get('status') == 'по сообщениям']   # мало людей — в последнюю очередь
        if waiting:
            await self.from_dialogs(handle, client, waiting[0])   # обновить список чатов (не чаще раза в час)
        mine = [c for c in waiting if c in self.dialogs.get(handle, {})]
        can_join = day['joins'] < joins
        probes = PROBE_DAY // (2 if self.slow(handle) else 1)
        can_probe = can_join and day.get('probes', 0) < probes and g.resolves_left(uid, handle) > 0
        # Чат из очереди берём, только если сегодня с ним можно что-то сделать; иначе — чтение сообщений.
        ready = [c for c in waiting if c not in mine and can_join and (rows.get(c, {}).get('cid') or can_probe)]
        comments = [c for c, r in rows.items() if r.get('status') == 'комментарии']
        # Открыть новый канал, когда читать нечего; при очереди чатов — через шаг (чаты и каналы по очереди).
        channel = None
        if not (joined or mine or comments):
            self.flip[handle] = not self.flip.get(handle, False)
            if not ready or self.flip[handle]:
                self.turns[handle] = self.turns.get(handle, 0) + 1
                if (self.turns[handle] % 3 == 0 or not self.channels_left(handle)) and self.reread(handle):
                    self.last[handle] = now
                    return
                channel = self.next_channel(handle)
        chat = next(iter(joined + mine + comments + ready + slow), None)
        if channel is not None:
            self.last[handle] = now
            async with g.lock:
                if g.ready(handle):
                    try:
                        await self.open_channel(handle, client, channel)
                    except errors.FloodWaitError as exc:
                        self.block[handle] = now + exc.seconds + 300
                        log(f'@{handle}: каналы — Telegram просит паузу {exc.seconds} с')
            return
        if chat is None:
            return
        row = rows.get(chat, dict(status='ждёт', cid=None, chash=None, offset=0, taken=0, seen=0))
        self.last[handle] = now
        async with g.lock:
            if not g.ready(handle):
                return
            try:
                if row['status'] == 'ждёт':
                    await self.join(handle, uid, client, chat, row, can_join)
                elif row['status'] in ('по сообщениям', 'комментарии'):
                    await self.history(handle, uid, client, chat, row, people - day['people'])
                else:
                    await self.page(handle, uid, client, chat, row, people - day['people'])
            except errors.FloodWaitError as exc:
                self.block[handle] = now + exc.seconds + 300
                self.g.discovery.put(f'chats_calm:{handle}', str(now))
                if row['cid'] is None:
                    g.spend_resolve(uid, blocked=int(now) + exc.seconds + 300)
                log(f'@{handle}: чаты — Telegram просит паузу {exc.seconds} с, выгрузка отложена')
            except (errors.PeerFloodError, errors.ChannelsTooMuchError) as exc:
                self.block[handle] = now + 24 * 3600
                self.g.discovery.put(f'chats_calm:{handle}', str(now))
                log(f'@{handle}: чаты — ограничение Telegram ({type(exc).__name__}), выгрузка остановлена на сутки')

    async def visible(self, client, cid, chash):
        """Виден ли список участников — по карточке чата, без вступления.
        True/False; None — карточку получить не удалось (тогда проверит первая страница участников)."""
        try:
            full = (await client(functions.channels.GetFullChannelRequest(types.InputChannel(cid, chash)))).full_chat
        except errors.FloodWaitError:
            raise
        except errors.RPCError:
            return None
        if getattr(full, 'participants_hidden', False):
            return False
        return bool(getattr(full, 'can_view_participants', True))

    async def join(self, handle, uid, client, chat, row, can_join=True):
        g = self.g
        if row['cid'] is None:
            ent = await self.from_dialogs(handle, client, chat)
            if ent is not None:
                if not ent.megagroup:
                    self.save(handle, chat, status='не группа')
                    return
                vis = await self.visible(client, ent.id, ent.access_hash)
                status = 'по сообщениям' if vis is False else 'вступили'
                self.save(handle, chat, status=status, cid=ent.id, chash=ent.access_hash)
                log(f'@{handle}: @{chat} найден среди ваших чатов (вступили с телефона)'
                    + (' — участники скрыты, беру авторов сообщений' if vis is False else ''))
                await self.quiet(client, ent.id, ent.access_hash)
                return
            probes = PROBE_DAY // (2 if self.slow(handle) else 1)
            if not can_join or self.today(handle).get('probes', 0) >= probes or g.resolves_left(uid, handle) <= 0:
                return
            g.spend_resolve(uid)
            self.count(handle, probes=1)
            try:
                ent = await client.get_entity('@' + chat)
            except (ValueError, errors.UsernameInvalidError, errors.UsernameNotOccupiedError):
                self.save(handle, chat, status='нет такого чата')
                log(f'@{handle}: чат @{chat} не найден, пропущен')
                return
            if not isinstance(ent, types.Channel) or not ent.megagroup:
                self.save(handle, chat, status='не группа')
                log(f'@{handle}: @{chat} — канал, а не чат, пропущен')
                return
            row.update(cid=ent.id, chash=ent.access_hash)
            self.save(handle, chat, status='ждёт', cid=ent.id, chash=ent.access_hash)   # поиск не пропадёт при паузе
            if not ent.left:
                vis = await self.visible(client, ent.id, ent.access_hash)
                self.save(handle, chat, status='по сообщениям' if vis is False else 'вступили')
                return
        if not can_join:
            return
        if await self.visible(client, row['cid'], row['chash']) is False:
            self.save(handle, chat, status='участники скрыты')
            log(f'@{handle}: в @{chat} список участников скрыт — не вступаем, следующий чат')
            return
        peer = types.InputChannel(row['cid'], row['chash'])
        try:
            await client(functions.channels.JoinChannelRequest(peer))
        except errors.InviteRequestSentError:
            self.save(handle, chat, status='заявка отправлена', cid=row['cid'], chash=row['chash'])
            self.count(handle, joins=1)
            log(f'@{handle}: в @{chat} вступление по заявке — ждём одобрения админа, чат пропущен')
            return
        except (errors.ChannelPrivateError, errors.ChannelInvalidError, errors.ChannelPublicGroupNaError) as exc:
            self.save(handle, chat, status='закрыт', cid=row['cid'], chash=row['chash'])
            log(f'@{handle}: @{chat} недоступен ({type(exc).__name__}), пропущен')
            return
        self.count(handle, joins=1)
        self.save(handle, chat, status='вступили', cid=row['cid'], chash=row['chash'])
        log(f'@{handle}: вступили в @{chat}')
        await self.quiet(client, row['cid'], row['chash'])

    async def quiet(self, client, cid, chash):
        """Тишина для владельца: уведомления выключены, чат в архиве. Сбой здесь не мешает выгрузке."""
        try:
            await client(functions.account.UpdateNotifySettingsRequest(
                types.InputNotifyPeer(types.InputPeerChannel(cid, chash)),
                types.InputPeerNotifySettings(mute_until=2 ** 31 - 1)))
            await client(functions.folders.EditPeerFoldersRequest(
                [types.InputFolderPeer(types.InputPeerChannel(cid, chash), folder_id=1)]))
        except errors.RPCError:
            pass

    async def from_dialogs(self, handle, client, chat):
        """Чат, в который владелец вступил с телефона: берём из списка чатов, без поиска по @имени.
        Список чатов читается не чаще раза в час."""
        now = time.time()
        if now - self.dialogs_at.get(handle, 0) > 3600:
            self.dialogs_at[handle] = now
            found = {}
            async for d in client.iter_dialogs(limit=1000):
                e = d.entity
                if isinstance(e, types.Channel) and e.username and e.access_hash is not None:
                    found[e.username.lower()] = e
            self.dialogs[handle] = found
        return self.dialogs.get(handle, {}).get(chat)

    async def page(self, handle, uid, client, chat, row, room):
        g = self.g
        peer = types.InputChannel(row['cid'], row['chash'])
        try:
            res = await client(functions.channels.GetParticipantsRequest(
                peer, types.ChannelParticipantsRecent(), row['offset'], PAGE, hash=0))
        except errors.ChatAdminRequiredError:
            self.save(handle, chat, status='по сообщениям', offset=0)
            log(f'@{handle}: в @{chat} список участников скрыт — беру авторов сообщений')
            return
        except (errors.ChannelPrivateError, errors.ChannelInvalidError) as exc:
            self.save(handle, chat, status='закрыт')
            log(f'@{handle}: @{chat} недоступен ({type(exc).__name__}), пропущен')
            return
        staff = (types.ChannelParticipantAdmin, types.ChannelParticipantCreator)
        if row['offset'] == 0 and res.participants and all(isinstance(p, staff) for p in res.participants):
            self.save(handle, chat, status='по сообщениям', offset=0)
            log(f'@{handle}: в @{chat} список участников скрыт (видны только админы) — беру авторов сообщений')
            return
        users = [u for u in getattr(res, 'users', []) if isinstance(u, types.User)]
        skip = self.skip(uid)
        fresh = self.pick(users, skip)[:room]
        offset = row['offset'] + len(res.participants) if users else row['offset']
        done = not res.participants or offset >= MAX_OFFSET or offset >= (res.count or 0)
        self.add(handle, uid, chat, fresh)
        self.count(handle, people=len(fresh))
        self.save(handle, chat, status='готово' if done else 'вступили', offset=offset,
                  taken=row['taken'] + len(fresh), seen=row['seen'] + len(users))
        log(f'@{handle}: @{chat} — прочитано {offset} из {res.count}, взято {len(fresh)} (с историями сейчас {sum(has_stories(u) for _, u in fresh)})'
              + (f' · {self.why}' if self.why else '') + (' · чат пройден' if done else ''))

    def pick(self, users, skip, active=()):
        fresh = []
        why = {}
        for u in users:
            name = username(u)
            if not name:
                reason = 'без @имени'
            elif name in skip:
                reason = 'уже в работе или исключены'
            elif u.bot or u.deleted or u.is_self or u.scam or u.fake or u.support:
                reason = 'боты и служебные'
            elif u.min or u.access_hash is None:
                reason = 'нет ключа доступа'
            else:   # статус «был в сети» и метку «истории недоступны» не учитываем — проверит визит
                if u.stories_unavailable:
                    why['взяты с меткой «истории недоступны»'] = why.get('взяты с меткой «истории недоступны»', 0) + 1
                fresh.append((name, u))
                skip.add(name)
                continue
            why[reason] = why.get(reason, 0) + 1
        fresh.sort(key=lambda x: not has_stories(x[1]))   # у кого истории прямо сейчас — первыми
        self.why = ', '.join(f'{k} {v}' for k, v in why.items())
        return fresh

    async def history(self, handle, uid, client, chat, row, room):
        """Скрытые участники: авторы сообщений за последний год, от новых к старым, по 100 сообщений.
        Сообщения не отмечаются прочитанными."""
        peer = types.InputPeerChannel(row['cid'], row['chash'])
        try:
            res = await client(functions.messages.GetHistoryRequest(
                peer, offset_id=row['offset'] or 0, offset_date=None, add_offset=0, limit=HISTORY_PAGE,
                max_id=0, min_id=0, hash=0))
        except (errors.ChannelPrivateError, errors.ChannelInvalidError, errors.ChatAdminRequiredError) as exc:
            self.save(handle, chat, status='закрыт')
            log(f'@{handle}: {self.label(chat)} недоступен ({type(exc).__name__}), пропущен')
            return
        msgs = [m for m in res.messages if getattr(m, 'date', None)]
        cutoff = max(time.time() - HISTORY_DAYS * 86400,
                     float(self.g.discovery.get(f'reread:{handle}:{chat}') or 0))   # перечитывание — только новое
        recent = [m for m in msgs if m.date.timestamp() >= cutoff]
        authors = {m.from_id.user_id for m in recent if isinstance(getattr(m, 'from_id', None), types.PeerUser)}
        users = await self.full_users(client, peer, recent, [u for u in res.users if isinstance(u, types.User)
                                                              and u.id in authors])
        month = time.time() - SEEN_DAYS * 86400
        active = {m.from_id.user_id for m in recent if m.date.timestamp() >= month
                  and isinstance(getattr(m, 'from_id', None), types.PeerUser)}   # писал в чат за месяц = заходил
        picked = self.pick(users, self.skip(uid), active)
        fresh = picked[:room]
        seen = row['seen'] + len(msgs)
        offset = min((m.id for m in msgs), default=row['offset'])
        done = not msgs or len(recent) < len(msgs) or seen >= HISTORY_MAX
        dry = ''
        if row['status'] == 'комментарии':   # комментаторы повторяются: выдохшийся канал не дочитываем
            key = f'dry:{handle}:{chat}'
            n = int(self.g.discovery.get(key) or 0) + 1 if len(picked) <= DRY_PAGE else 0
            self.g.discovery.put(key, str(n))
            if n >= DRY_PAGES and not done:
                done, dry = True, f' · {DRY_PAGES} страницы подряд почти без новых людей — канал выдохся'
            if done:
                self.g.discovery.put(key, '0')   # при перечитывании через 3 недели счёт заново
        self.add(handle, uid, chat, fresh)
        self.count(handle, people=len(fresh))
        self.save(handle, chat, status='готово' if done else row['status'], offset=offset,
                  taken=row['taken'] + len(fresh), seen=seen)
        log(f'@{handle}: {self.label(chat)} — сообщений просмотрено {seen}, авторов {len(users)}, взято {len(fresh)} (с историями сейчас {sum(has_stories(u) for _, u in fresh)})'
            + (f' · {self.why}' if self.why else '') + (dry or (' · чат пройден' if done else '')))

    def add(self, handle, uid, chat, fresh):
        """В расписание «Из поиска» (found), с ключом доступа — без поиска по @имени."""
        if not fresh:
            return
        g = self.g
        now = int(time.time())
        job = g.jobs.get(OWNER)
        if job is None:
            job = g.jobs[OWNER] = dict(handle='*', authors={}, fallback='🔥', status='Ожидает проверки')
        with self.db:
            for name, u in fresh:
                self.db.execute('INSERT OR REPLACE INTO user_peers VALUES(?,?,?,?)', (name, uid, u.id, u.access_hash))
                self.db.execute('INSERT OR IGNORE INTO candidates VALUES(?,?,?,?,?,?)',
                                (name, SOURCE, '@' + chat, now, 'approved', now))
        for name, _ in fresh:
            g.bind(name, handle)
            job['authors'].setdefault(name, now)
        g.persist(OWNER)

    # --- Поиск новых чатов: запас никогда не кончается.
    def pool(self, handle):
        """Найденные поиском чаты этого аккаунта: имя → (id, ключ доступа). Ключ годится только этому аккаунту."""
        return {c: (cid, h) for c, cid, h in self.db.execute(
            'SELECT chat,cid,chash FROM chat_pool WHERE handle=? ORDER BY members DESC', (handle,))}

    def pending(self, handle):
        """Сколько чатов ещё не проверено/не начато (запас)."""
        rows = self.rows(handle)
        names = set(approved_chats()) | set(self.pool(handle))
        return sum(1 for c in names if rows.get(c, {}).get('status', 'ждёт') == 'ждёт')

    def known_chats(self, handle):
        names = set(approved_chats()) | set(self.rows(handle)) | set(self.pool(handle))
        names |= {r[0] for r in self.db.execute('SELECT chat FROM chat_pool')}   # найденные другими аккаунтами
        return names

    async def find(self, handle):
        g = self.g
        now = time.time()
        if (handle not in g.clients or not g.ready(handle) or g.read_blocked() or self.block.get(handle, 0) > now
                or self.pending(handle) >= POOL_LOW):
            return
        st = json.loads(g.discovery.get(f'chats_search:{handle}') or '{}')
        day = datetime.now().strftime('%Y-%m-%d')
        if st.get('day') != day:
            st.update(day=day, n=0)
        limit = SEARCH_DAY // (2 if self.slow(handle) else 1)
        if st['n'] >= limit or now - st.get('at', 0) < SEARCH_EVERY:
            return
        i = st.get('i', 0) % len(QUERIES)
        query = QUERIES[i]
        uid, client = g.clients[handle]
        async with g.lock:
            if not g.ready(handle):
                return
            st.update(i=i + 1, n=st['n'] + 1, at=now)
            g.discovery.put(f'chats_search:{handle}', json.dumps(st))
            try:
                res = await client(functions.contacts.SearchRequest(q=query, limit=50))
            except errors.FloodWaitError as exc:
                self.block[handle] = now + exc.seconds + 300
                g.discovery.put(f'chats_calm:{handle}', str(now))
                log(f'@{handle}: поиск чатов — Telegram просит паузу {exc.seconds} с')
                return
        chans = self.add_channels(handle, getattr(res, 'chats', []), 'поиск', CHANNEL_MIN)
        known = self.known_chats(handle)
        added = []
        with self.db:
            for ch in getattr(res, 'chats', []):
                name = (getattr(ch, 'username', None) or '').lower()
                title = getattr(ch, 'title', '') or ''
                if (not isinstance(ch, types.Channel) or not ch.megagroup or not name or name in known
                        or ch.access_hash is None or (ch.participants_count or 0) < MIN_MEMBERS
                        or STOP.search(title) or STOP.search(name)):
                    continue
                self.db.execute('INSERT OR IGNORE INTO chat_pool VALUES(?,?,?,?,?,?,?,?)',
                                (handle, name, title[:120], ch.participants_count, query, ch.id, ch.access_hash, int(now)))
                known.add(name)
                added.append(f'@{name} ({ch.participants_count})')
        log(f'@{handle}: поиск чатов «{query}» — новых {len(added)}' + (': ' + ', '.join(added[:8]) if added else '')
            + f' · в запасе {self.pending(handle)}' + (f' · каналов +{len(chans)}' if chans else ''))

    @staticmethod
    def label(chat):
        return f'комментарии канала {chat[2:]}' if chat.startswith('c:') else '@' + chat

    async def full_users(self, client, peer, msgs, users):
        """Авторы из чужого чата приходят «урезанными» (без годного ключа доступа). Полные данные —
        одним запросом на 100 человек по ссылке «автор этого сообщения»."""
        out = [u for u in users if not u.min]
        mins = {u.id for u in users if u.min}
        refs, seen = [], set()
        for m in msgs:
            uid = getattr(getattr(m, 'from_id', None), 'user_id', None)
            if uid in mins and uid not in seen:
                seen.add(uid)
                refs.append(types.InputUserFromMessage(peer, m.id, uid))
        for i in range(0, len(refs), 100):
            try:
                got = await client(functions.users.GetUsersRequest(refs[i:i + 100]))
            except errors.FloodWaitError:
                raise
            except errors.RPCError:
                continue
            out += [u for u in got if isinstance(u, types.User) and not u.min]
        return out

    # --- Каналы: группа комментариев → комментаторы.
    def add_channels(self, handle, chans, source, minimum):
        known = {r[0] for r in self.db.execute('SELECT cid FROM channel_pool')}
        added = []
        with self.db:
            for ch in chans:
                if (not isinstance(ch, types.Channel) or not ch.broadcast or ch.id in known or ch.access_hash is None
                        or (ch.participants_count or 0) < minimum or STOP.search(ch.title or '')
                        or STOP.search(ch.username or '')):
                    continue
                self.db.execute('INSERT OR IGNORE INTO channel_pool VALUES(?,?,?,?,?,?,?,?,?)',
                                (handle, ch.id, ch.access_hash, (ch.username or '').lower(), (ch.title or '')[:120],
                                 ch.participants_count, source, 'новый', int(time.time())))
                known.add(ch.id)
                added.append(ch.username and '@' + ch.username or ch.title)
        return added

    def channels_left(self, handle):
        return self.db.execute("SELECT COUNT(*) FROM channel_pool WHERE handle=? AND status='новый'", (handle,)).fetchone()[0]

    def next_channel(self, handle):
        """Следующий канал: семьи «род» и «предприниматели» по очереди; в семье — найденные поиском первыми, затем крупные."""
        rows = self.db.execute("SELECT cid,chash,name,title,source FROM channel_pool WHERE handle=? AND status='новый' "
                               "ORDER BY source IN ('тема','бизнес') DESC, members DESC", (handle,)).fetchall()
        if not rows:
            return None
        key = f'channels_turn:{handle}'
        want = 'бизнес' if self.g.discovery.get(key) == 'род' else 'род'
        row = next((r for r in rows if family(r[4]) == want), rows[0])
        self.g.discovery.put(key, family(row[4]))
        return row[:4]

    def reread(self, handle):
        """Прочитанный канал старше REREAD_DAYS — снова в чтение, только комментарии новее прошлого чтения."""
        row = self.db.execute("SELECT chat,at FROM chat_harvest WHERE handle=? AND status='готово' AND chat LIKE 'c:%' "
                              "AND at < ? ORDER BY at LIMIT 1", (handle, int(time.time()) - REREAD_DAYS * 86400)).fetchone()
        if not row:
            return False
        chat, at = row
        self.g.discovery.put(f'reread:{handle}:{chat}', str(at))
        self.save(handle, chat, status='комментарии', offset=0, seen=0)
        log(f'@{handle}: {self.label(chat)} — перечитываю новые комментарии (прошлое чтение {datetime.fromtimestamp(at):%d.%m})')
        return True

    async def open_channel(self, handle, client, channel):
        cid, chash, name, title = channel
        label = '@' + name if name else title
        try:
            full = await client(functions.channels.GetFullChannelRequest(types.InputChannel(cid, chash)))
        except errors.FloodWaitError:
            raise
        except errors.RPCError as exc:
            self._channel_status(handle, cid, 'недоступен')
            log(f'@{handle}: канал {label} недоступен ({type(exc).__name__})')
            return
        linked = getattr(full.full_chat, 'linked_chat_id', None)
        group = next((c for c in full.chats if isinstance(c, types.Channel) and c.id == linked), None)
        if not linked or group is None or group.access_hash is None:
            self._channel_status(handle, cid, 'без комментариев')
            log(f'@{handle}: канал {label} — комментарии закрыты, следующий')
            return
        chat = 'c:' + (name or str(cid))
        if chat not in self.rows(handle):
            self.save(handle, chat, status='комментарии', cid=group.id, chash=group.access_hash)
        self._channel_status(handle, cid, 'комментарии')
        log(f'@{handle}: канал {label} — читаю комментаторов')

    def _channel_status(self, handle, cid, status):
        with self.db:
            self.db.execute('UPDATE channel_pool SET status=? WHERE handle=? AND cid=?', (status, handle, cid))

    async def topic_search(self, handle, client, query, source='тема', minimum=TOPIC_MIN):
        """Без Premium: штатный поиск по названию — тематические каналы (комментарии) и чаты (участники)."""
        g = self.g
        async with g.lock:
            if not g.ready(handle):
                return
            try:
                res = await client(functions.contacts.SearchRequest(q=query, limit=50))
            except errors.FloodWaitError as exc:
                self.block[handle] = time.time() + exc.seconds + 300
                log(f'@{handle}: поиск «{query}» — Telegram просит паузу {exc.seconds} с')
                return
        found = getattr(res, 'chats', [])
        chans = self.add_channels(handle, found, source, minimum)
        known = self.known_chats(handle)
        groups = []
        with self.db:
            for c in found:
                name = (getattr(c, 'username', None) or '').lower()
                if (isinstance(c, types.Channel) and c.megagroup and name and name not in known
                        and c.access_hash is not None and (c.participants_count or 0) >= min(minimum, MIN_MEMBERS)
                        and not STOP.search(c.title or '') and not STOP.search(name)):
                    self.db.execute('INSERT OR IGNORE INTO chat_pool VALUES(?,?,?,?,?,?,?,?)',
                                    (handle, name, (c.title or '')[:120], c.participants_count, query, c.id,
                                     c.access_hash, int(time.time())))
                    known.add(name)
                    groups.append('@' + name)
        log(f'@{handle}: поиск «{query}» — каналов {len(chans)}' + (': ' + ', '.join(chans[:6]) if chans else '')
            + f', чатов {len(groups)}' + (': ' + ', '.join(groups[:6]) if groups else ''))

    async def find_channels(self, handle):
        """Очередь каналов пополняется всегда: поиск по темам рода и предпринимателей/экспертов
        (посты — только бесплатные запросы; без Premium — по названию) и «похожие каналы» от каждого найденного канала
        по очереди. Ниже CHANNELS_LOW — с обычной частотой, до CHANNELS_MAX — втрое реже, выше — пауза."""
        g = self.g
        now = time.time()
        left = self.channels_left(handle)
        if (handle not in g.clients or not g.ready(handle) or g.read_blocked() or self.block.get(handle, 0) > now
                or left >= CHANNELS_MAX):
            return
        slow = 1 if left < CHANNELS_LOW else 3
        st = json.loads(g.discovery.get(f'channels_search:{handle}') or '{}')
        uid, client = g.clients[handle]
        if now - st.get('posts_at', 0) >= POSTS_EVERY * slow:
            st['posts_at'] = now
            i = st.get('i', 0)
            st['i'] = i + 1
            g.discovery.put(f'channels_search:{handle}', json.dumps(st))
            query, source, minimum = channel_query(i)
            if g.discovery.get(f'posts_premium:{handle}'):
                await self.topic_search(handle, client, query, source, minimum)
                return
            async with g.lock:
                try:
                    flood = await client(functions.channels.CheckSearchPostsFloodRequest(query=query))
                    if not flood.query_is_free and flood.remains <= 0:
                        log(f'@{handle}: поиск постов «{query}» — бесплатные запросы на сегодня исчерпаны, платные не используем')
                        return
                    res = await client(functions.channels.SearchPostsRequest(
                        offset_rate=0, offset_peer=types.InputPeerEmpty(), offset_id=0, limit=50, query=query))
                except errors.FloodWaitError as exc:
                    self.block[handle] = now + exc.seconds + 300
                    log(f'@{handle}: поиск постов — Telegram просит паузу {exc.seconds} с')
                    return
                except errors.RPCError as exc:
                    if 'Premium' in type(exc).__name__ or 'PREMIUM' in str(exc):
                        g.discovery.put(f'posts_premium:{handle}', '1')
                        log(f'@{handle}: поиск постов только с Premium — ищу каналы и чаты по названию')
                    else:
                        log(f'@{handle}: поиск постов «{query}» недоступен ({type(exc).__name__})')
            if g.discovery.get(f'posts_premium:{handle}'):
                await self.topic_search(handle, client, query, source, minimum)
                return
            added = self.add_channels(handle, res.chats, source, minimum)
            log(f'@{handle}: поиск постов «{query}» — новых каналов {len(added)}'
                + (': ' + ', '.join(added[:8]) if added else '') + f' · каналов в запасе {self.channels_left(handle)}')
            return
        if now - st.get('rec_at', 0) >= RECOMMEND_EVERY * slow:
            seed = self.next_seed(handle, st)
            if not seed:
                return
            st['rec_at'] = now
            g.discovery.put(f'channels_search:{handle}', json.dumps(st))
            cid, chash, source, label = seed
            async with g.lock:
                try:
                    res = await client(functions.channels.GetChannelRecommendationsRequest(
                        channel=types.InputChannel(cid, chash)))
                except errors.FloodWaitError as exc:
                    self.block[handle] = now + exc.seconds + 300
                    return
                except errors.RPCError:
                    return
            fam = family(source)
            added = self.add_channels(handle, res.chats, 'похожие-бизнес' if fam == 'бизнес' else 'похожие',
                                      CHANNEL_MIN if fam == 'бизнес' else TOPIC_MIN)
            log(f'@{handle}: похожие на {label} — новых {len(added)}' + (': ' + ', '.join(added[:8]) if added else '')
                + f' · каналов в запасе {self.channels_left(handle)}')

    def next_seed(self, handle, st):
        """Канал, от которого ещё не брали «похожие»: семьи по очереди, сначала каналы с комментариями.
        Каждый найденный канал со временем сам становится источником — цепочка не кончается."""
        used = set(json.loads(self.g.discovery.get(f'rec_seeds:{handle}') or '[]'))
        rows = [r for r in self.db.execute(
            "SELECT cid,chash,source,name,title FROM channel_pool WHERE handle=? "
            "ORDER BY status IN ('комментарии','готово') DESC, added DESC", (handle,)) if r[0] not in used]
        if not rows:
            return None
        want = 'бизнес' if st.get('rec_family') == 'род' else 'род'
        r = next((x for x in rows if family(x[2]) == want), rows[0])
        st['rec_family'] = family(r[2])
        used = list(used)[-4999:] + [r[0]]
        self.g.discovery.put(f'rec_seeds:{handle}', json.dumps(used))
        return r[0], r[1], r[2], ('@' + r[3]) if r[3] else r[4]

    async def loop(self):
        import asyncio
        while True:
            for handle in list(self.g.clients):
                try:
                    await self.find(handle)
                    await self.find_channels(handle)
                    await self.step(handle)
                except (errors.RPCError, OSError, asyncio.TimeoutError) as exc:
                    log(f'@{handle}: чаты — ошибка {type(exc).__name__}, повтор позже')
            await asyncio.sleep(60)
