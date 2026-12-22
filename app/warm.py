"""Источник А: «тёплые» люди, которые сами откликнулись на рабочий аккаунт.

Раз в WARM_EVERY для каждого рабочего аккаунта собираем:
- кто смотрел его истории за последние двое суток и кто ставил на них реакции;
- кто сам писал ему в личные сообщения (список чатов, сообщения не открываются и не читаются).

Такие люди приходят вместе с «пропуском» (id и access_hash), поэтому поиск по @имени
и его суточный лимит не тратятся. Человек закрепляется за тем аккаунтом, на который
откликнулся (если уже не закреплён за другим), и попадает в список «warm».
"""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from telethon import errors, functions, types

from growth import VISITS, username, data_dir

WARM_OWNER = 'warm'
WARM_EVERY = 2 * 3600
STORY_WINDOW = timedelta(hours=48)
DIALOGS = 300


def log(message):
    print(time.strftime('%d.%m %H:%M:%S ') + message, flush=True)


def exclusions():
    """@имена, которых не трогаем никогда: файл exclusions.txt в папке данных (не в репозитории)."""
    path = data_dir() / 'exclusions.txt'
    if not path.exists():
        return set()
    out = set()
    for line in path.read_text('utf-8').splitlines():
        name = line.strip().split()[0].lstrip('@').lower() if line.strip() else ''
        if name:
            out.add(name)
    return out


def usable(user, uid, ours):
    return (isinstance(user, types.User) and user.id != uid and user.id != 777000
            and not (user.bot or user.deleted or user.scam or user.fake or user.support)
            and user.access_hash is not None and not getattr(user, 'min', False)
            and username(user) and username(user) not in ours)


class Warm:
    def __init__(self, gateway):
        self.g = gateway
        self.db = gateway.ledger.db
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS warm_people(author TEXT, owner INTEGER, source TEXT, at INTEGER, '
                            'PRIMARY KEY(author, owner))')
        self.next = {}
        self.status = {}

    async def collect(self, handle):
        """Один проход для аккаунта. Возвращает {@имя: источник}."""
        uid, client = self.g.clients[handle]
        ours = set(self.g.clients) | {'kontentkotoriiprodaet'}
        found = {}
        users = {}

        # 1. Истории рабочего аккаунта: активные и из архива за 48 часов.
        me = types.InputPeerSelf()
        stories = list((await client(functions.stories.GetPeerStoriesRequest(me))).stories.stories)
        archive = await client(functions.stories.GetStoriesArchiveRequest(me, offset_id=0, limit=30))
        since = datetime.now(timezone.utc) - STORY_WINDOW
        ids = sorted({s.id for s in stories + list(archive.stories)
                      if isinstance(s, types.StoryItem) and s.date and s.date >= since})
        for sid in ids:
            offset = ''
            for _ in range(10):   # до 1000 зрителей на историю
                page = await client(functions.stories.GetStoryViewsListRequest(me, sid, offset=offset, limit=100,
                                                                                reactions_first=True))
                users.update({u.id: u for u in page.users})
                for view in page.views:
                    if isinstance(view, types.StoryView) and not (view.blocked or view.blocked_my_stories_from):
                        user = users.get(view.user_id)
                        if usable(user, uid, ours):
                            found.setdefault(username(user), (user, 'реакция на историю' if view.reaction else 'смотрел историю'))
                if not page.next_offset:
                    break
                offset = page.next_offset
                await asyncio.sleep(1)

        # 2. Кто писал рабочему аккаунту. Сообщения не открываются: берётся только список чатов.
        async for dialog in client.iter_dialogs(limit=DIALOGS):
            user = dialog.entity
            if dialog.is_user and usable(user, uid, ours):
                found.setdefault(username(user), (user, 'писал аккаунту'))
        return found

    def add(self, handle, found):
        g, db = self.g, self.db
        uid = g.clients[handle][0]
        skip = exclusions()
        progress = g.ledger.progress()
        active = {n for owner, j in g.jobs.items() if owner != WARM_OWNER for n in j['authors']}
        now = time.time()
        added = []
        with db:
            for name, (user, source) in found.items():
                if name in skip:
                    continue
                # «Пропуск» сохраняется сразу: поиск по @имени для этого человека не понадобится.
                db.execute('INSERT OR IGNORE INTO user_peers VALUES(?,?,?,?)', (name, uid, user.id, user.access_hash))
                fresh = db.execute('INSERT OR IGNORE INTO warm_people VALUES(?,?,?,?)',
                                   (name, uid, source, int(now))).rowcount
                if name not in g.assign:
                    g.bind(name, handle)
                if name in active or progress.get(name, {}).get('visits', 0) >= VISITS:
                    continue
                job = g.jobs.get(WARM_OWNER)
                if job is None:
                    job = g.jobs[WARM_OWNER] = dict(handle='*', authors={}, fallback='🔥', status='Ожидает проверки')
                if name not in job['authors']:
                    job['authors'][name] = max(now, progress.get(name, {}).get('due', 0))
                    if fresh:
                        added.append(name)
        if WARM_OWNER in g.jobs:
            g.persist(WARM_OWNER)
        return added

    async def run_once(self, handle):
        g = self.g
        async with g.lock:
            if not g.ready(handle):
                return
            try:
                found = await asyncio.wait_for(self.collect(handle), 120)
            except errors.FloodWaitError as exc:
                self.next[handle] = time.monotonic() + exc.seconds + 600
                self.status[handle] = f'Telegram попросил подождать {exc.seconds} с'
                return
            except (errors.RPCError, OSError, asyncio.TimeoutError) as exc:
                self.next[handle] = time.monotonic() + 1800
                self.status[handle] = f'Ошибка сбора: {type(exc).__name__}'
                return
            added = self.add(handle, found)
        self.status[handle] = f'Откликнулись {len(found)}, новых в расписании {len(added)}'
        log(f'Тёплые @{handle}: откликнулись {len(found)}, добавлены {len(added)}'
            + (': ' + ', '.join('@' + n for n in added[:20]) if added else ''))

    async def loop(self):
        await asyncio.sleep(120)   # дать аккаунтам подключиться
        while True:
            for handle in list(self.g.clients):
                if time.monotonic() >= self.next.get(handle, 0) and self.g.ready(handle):
                    self.next[handle] = time.monotonic() + WARM_EVERY
                    await self.run_once(handle)
            await asyncio.sleep(60)

    def view(self):
        rows = self.db.execute('SELECT source, COUNT(*) FROM warm_people GROUP BY source').fetchall()
        return dict(status=self.status, total=dict(rows),
                    inSchedule=len(self.g.jobs.get(WARM_OWNER, {}).get('authors', {})))

