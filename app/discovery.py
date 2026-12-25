"""Public communities and direct requests for a heart on a specific story."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from urllib.request import urlopen

from telethon import types, errors, functions
from pipeline import TOPICS as BUSINESS_TOPICS
from growth import NAME, username, Problem, search_public

FEED = 'https://aevkone.github.io/VzrivProdazh/catalog.json'
TOPICS = ('предприниматели','малый бизнес','онлайн-школы','продюсеры','маркетинг','психологи','рилс') + BUSINESS_TOPICS
REQUEST = re.compile(
    r'(?:пожалуйста,?\s+)?поставьте\s+лайк\s+на\s+мою\s+(?:историю|сторис)\s*[:!]?\s*'
    r'https://t\.me/('+NAME+r')/s/([1-9][0-9]{0,9})[.!]?',re.I)


def remote_items():
    with urlopen(FEED, timeout=6) as response:
        return json.loads(response.read(2_000_000))['items']


def invitation(msg):
    if (msg.out or msg.fwd_from or msg.via_bot_id or not isinstance(msg.from_id,types.PeerUser)
            or not 0 <= time.time()-msg.date.timestamp() < 86400):
        return
    m=REQUEST.fullmatch((msg.message or '').strip().lower())
    if m and int(m[2])<=2147483647:
        return m[1],int(m[2]),msg.from_id.user_id


class Discovery:
    def __init__(self,ledger):
        self.db=ledger.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY, title TEXT, kind TEXT, query TEXT,
            checked INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS discovery_state(key TEXT PRIMARY KEY, value TEXT);
        """)
        self.add(json.loads(Path(__file__).with_name('catalog.json').read_text('utf-8'))['items'])
        self.status='Ожидает подключения'
        self.feed_error=False

    def get(self,k):
        row=self.db.execute('SELECT value FROM discovery_state WHERE key=?',(k,)).fetchone()
        return row[0] if row else ''

    def put(self,k,v):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO discovery_state VALUES(?,?)',(k,v))

    def add(self,rows):
        if not isinstance(rows,list):
            raise ValueError('Некорректный каталог')
        with self.db:
            for r in rows:
                if (not isinstance(r,dict) or not all(isinstance(r.get(k),str) for k in ('name','title','kind','query'))
                    or not re.fullmatch(NAME,r['name']) or r['kind'] not in ('group','channel')):
                    continue
                self.db.execute('INSERT OR IGNORE INTO sources(name,title,kind,query) VALUES(?,?,?,?)',
                                (r['name'],r['title'][:140],r['kind'],r['query'][:240]))

    def view(self):
        return dict(handle=self.get('sender'),status=self.status,feedError=self.feed_error,
                    items=[dict(r) for r in self.db.execute('SELECT name,title,kind,query FROM sources')])

    async def scan(self,g,channel):
        handle=self.get('sender')
        if handle not in g.clients or handle in g.paused:
            return
        now=int(time.time())
        if int(self.get('feed') or 0)<=now:
            try:
                self.add(await asyncio.to_thread(remote_items))
                self.feed_error=False
            except Exception:
                self.feed_error=True
            self.put('feed',now+(900 if self.feed_error else 21600))
        async with g.lock:
            if handle!=self.get('sender') or handle in g.paused:
                return
            uid,client=g.clients[handle]
            me=await client.get_me()
            if not me or me.id!=uid or username(me)!=handle:
                g.pause(handle)
                return
            if int(self.get('search') or 0)<=now:
                i=int(self.get('topic') or 0)
                q=TOPICS[i%len(TOPICS)]
                self.add([dict(r,query=q) for r in await search_public(client,q,channel)])
                self.put('topic',i+1)
                self.put('search',now+1800)
            row=self.db.execute("SELECT name FROM sources WHERE kind='group' AND checked<? ORDER BY checked,rowid LIMIT 1",(now-3600,)).fetchone()
            if not row:
                self.status='Проверены все доступные группы за последний час'
                return
            name=row[0]
            with self.db:
                self.db.execute('UPDATE sources SET checked=? WHERE name=?',(now,name))
            self.status='Проверяю @'+name
            try:
                group=await client.get_entity('@'+name)
                if (not isinstance(group,types.Channel) or not group.megagroup or username(group)!=name
                    or group.scam or group.fake or group.restricted):
                    self.status='Пропущена площадка @'+name
                    return
                messages=await client.get_messages(group,limit=20,search='поставьте лайк')
            except (errors.ChannelPrivateError,errors.ChatAdminRequiredError,ValueError):
                self.status='Нет доступа к @'+name
                return
            self.status='@'+name+' · свежих приглашений не найдено'
            for msg in messages:
                invite=invitation(msg)
                if not invite:
                    continue
                author,sid,peer=invite
                if g.ledger.step(peer) or g.ledger.blocked(peer,sid) or g.ledger.due(peer)>now:
                    continue
                try:
                    person=await g.person(client,author,uid)
                    if person.id==peer:
                        g.ledger.bind_author(author,peer)
                except (Problem,ValueError):
                    continue
                if person.id!=peer or person.scam or person.fake:
                    continue
                result=await client(functions.stories.GetStoriesByIDRequest(person,[sid]))
                if not any(isinstance(s,types.StoryItem) and s.id==sid and s.public and not s.sent_reaction
                           and s.expire_date>datetime.now(timezone.utc) for s in result.stories):
                    continue
                fresh=await client.get_messages(group,ids=msg.id)
                if not fresh or invitation(fresh)!=invite or self.get('sender')!=handle:
                    continue
                await g.deliver(client,handle,author,person,sid,'❤️','invite')
                g.ledger.postpone(peer,48*3600)
                self.status='Поставлена реакция по просьбе @'+author
                return

    async def loop(self,g,channel):
        while True:
            handle=self.get('sender')
            try:
                await asyncio.wait_for(self.scan(g,channel),45)
            except (errors.FloodWaitError,errors.PeerFloodError) as exc:
                g.limit(handle,exc)
                self.status='Ограничение Telegram, см. журнал'
            except (asyncio.TimeoutError,OSError,errors.ServerError):
                self.status='Нет связи. Следующая проверка через пять минут.'
            except Exception:
                self.status='Поиск остановлен. Проверьте подключение и журнал.'
                if self.get('sender')==handle:
                    self.put('sender','')
            await asyncio.sleep(300)
