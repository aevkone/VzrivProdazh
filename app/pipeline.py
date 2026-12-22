"""Read-only public business research. No member lists, chats on behalf of users or story actions."""
import asyncio
import re
import json
import math
import time
from telethon import errors, functions, types
from growth import username, NAME

TOPICS = ('авторские курсы', 'производство роликов', 'маркетинг клиники', 'бизнес клуб',
          'контент завод', 'монтаж видео', 'продюсер экспертов', 'ищу монтажера',
          'автоматизация контента', 'школа дизайна', 'клуб предпринимателей', 'короткие видео',
          'франшиза', 'продвижение экспертов', 'маркетинг недвижимости', 'обучение мастеров')
INTEREST = (
    ('Основатель или управление компанией', r'основател|руковожу|владел[ие]|собственник|соосновал|наш[ае] (?:агентство|студия|школа)|мой бизнес'),
    ('Обучение или консультации', r'обучаю|набор на курс|набираю группу|консультаци|наставнич|мастер.класс|веду курс|спикер'),
    ('Маркетинг и продвижение', r'продвижени|маркетинг|маркетолог|продюсер|лидогенерац|таргетолог|\bsmm\b'),
    ('Услуги и портфолио', r'работаю с клиент|беру проект|мои услуги|портфолио|веду прием|запись на|открыта запись|предлагаю услуги'),
)
CONTACT = re.compile(r'(?:автор(?: канала| блога)?|связь со мной|связаться со мной|моя личка|личка|мой телеграм|пишите мне|мне в личку|написать мне|для связи|по работе со мной|по вопросам сотрудничества)\s*[:—→\-👇]*\s*(?:@|(?:https?://)?t\.me/)('+NAME+r')(?![\w/])')
ASK = re.compile(r'\b(?:подскажите|порекомендуйте|посоветуйте|ищу|ищем|ищет|нужны|нужен|нужна|требуется|требуются|нанимаем|закажу)\b.{0,65}?(?:монтаж[её]р|монтаж видео|видеомонтаж|рилс|рилз|видеограф|видеомейкер|видеоредак|reels|shorts|смм\b|smm\b|ведени[ея] соц|контент.мейкер|контент.менеджер|нарезк[ау] видео|коротк\w* видео)')
OFFER = re.compile(r'ищ[уе]м? (?:заказы|заказчика|работу|подработку|клиентов|ваканс|проект|ученик)|монтирую|беру заказы|предлагаю услуги|ищу кому|ищу того кому|услуги монтаж|готов монтировать')
CLOSED = re.compile(r'поиск (?:остановлен|завершен)|закрыт[ао]?\b|не ?актуальн|исполнитель найден|уже нашли|не ищ[уе]|не нужен|больше не нуж')
SPAM = re.compile(r'казино|схемы заработка|ставки на спорт|криптосигнал|гарантированный доход')
THEMES = [('Автоматизация',r'контент[ -]завод|автоматизац|нейросет|ии.агент'),('Производство видео',r'рилс|reels|монтаж|shorts|коротк\w* видео'),('Личный бренд',r'личн\w* бренд|продвижение блога'),('Продажи',r'воронк|заявк\w* из|продаж\w* через')]
def normal(text):
    return ' '.join((text or '').lower().replace('ё','е').split())

def detect(text):
    s=normal(text)
    if not s or SPAM.search(s) or CLOSED.search(s):
        return None
    if ASK.search(s) and not OFFER.search(s):
        return 'Запрос','Ищут подрядчика на контент или монтаж'
    if re.search(r'(не успеваю|не хватает времени|сложно|не справляюсь|хочу автоматизировать).{0,55}(контент|монтаж|монтир|соцсети|посты|видео|рилс|блог)',s):
        return 'Проблема','Не хватает времени на выпуск контента'
    return next((('Автор',label) for label,pat in INTEREST if re.search(pat,s)),None)

def explicit(text,source):
    names={n for n in CONTACT.findall(normal(text)) if n!=source and not n.endswith('bot')}
    return names.pop() if len(names)==1 else ''

# Telegram limits username lookups (contacts.ResolveUsername) much harder than reads by id.
NEW_PER_DAY=30  # поиск площадок; вместе с поиском людей (40) — до 70 в сутки на аккаунт
MISSING_TTL=7*86400

class NoBudget(Exception):
    pass

class ReadPolicy:
    """One saved macOS session. Only read operations may resume automatically."""
    def __init__(self,cat):
        self.cat=cat
        self.key='public_read_v1'
        self.data=json.loads(cat.get(self.key) or '{}')

    def save(self,**changes):
        self.data.update(changes)
        self.cat.put(self.key,json.dumps(self.data,ensure_ascii=False))

    def arm_once(self,handle):
        # Record consent once. Stopping from the panel survives restarts.
        if not self.data.get('installed'):
            with self.cat.db:
                self.cat.db.executemany('INSERT OR REPLACE INTO discovery_state VALUES(?,?)',
                    [('research',handle),(self.key,json.dumps(dict(self.data,installed=True)))])
            self.data['installed']=True

    @property
    def pace(self):
        return max(120,min(900,int(self.data.get('pace',120))))

    def remaining(self):
        return max(0,math.ceil(self.data.get('until',0)-time.time()))

    def manual(self):
        return self.data.get('code') in ('PEER_FLOOD','FLOOD_UNKNOWN')

    def reason(self):
        stage=self.data.get('stage','')
        if self.manual():
            return stage+' · Telegram не указал срок. Автоповтор отключён. Проверьте аккаунт.'
        if self.remaining():
            return stage+' · Telegram попросил подождать. Повтор через '+str(self.remaining())+' с'
        return ''

    def limit(self,exc,stage):
        secs=int(getattr(exc,'seconds',0) or 0)
        code='PEER_FLOOD' if isinstance(exc,errors.PeerFloodError) else 'FLOOD_UNKNOWN'
        if code!='PEER_FLOOD' and secs>0:
            code='FLOOD_WAIT'
        until=max(self.data.get('until',0),math.ceil(time.time())+secs+5) if code=='FLOOD_WAIT' else 0
        self.save(code=code,stage=stage,seconds=secs,until=until,at=int(time.time()),
                  pace=min(900,self.pace*2),successes=0)

    def success(self):
        count=self.data.get('successes',0)+1
        self.save(successes=count%10,pace=max(120,self.pace-30) if count>=10 else self.pace)

    def snapshot(self):
        return dict(reason=self.reason(),until=self.data.get('until',0),manual=self.manual(),
                    code=self.data.get('code',''),pace=self.pace,stage=self.data.get('stage',''),
                    seconds=self.data.get('seconds',0),at=self.data.get('at',0))

class Pipeline:
    def __init__(self,discovery):
        self.cat=discovery
        self.db=discovery.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS research_checks(source TEXT PRIMARY KEY, checked INTEGER, ok INTEGER);
        CREATE TABLE IF NOT EXISTS research_posts(url TEXT PRIMARY KEY, source TEXT, title TEXT,
          handle TEXT, kind TEXT, reason TEXT, first INTEGER, published INTEGER);
        CREATE TABLE IF NOT EXISTS research_topics(url TEXT, topic TEXT, published INTEGER, PRIMARY KEY(url,topic));
        CREATE TABLE IF NOT EXISTS research_peers(name TEXT PRIMARY KEY, id INTEGER, hash INTEGER, checked INTEGER);
        """)
        self.status='Ожидает проверки'
        self.policy=ReadPolicy(discovery)
        self.next_at=0
        self.stage='Проверка площадки'
    def resolves_left(self):
        day=time.strftime('%Y-%m-%d')
        used=self.policy.data.get('resolves',{})
        return NEW_PER_DAY-(used.get('n',0) if used.get('day')==day else 0)

    def spend_resolve(self):
        day=time.strftime('%Y-%m-%d')
        used=self.policy.data.get('resolves',{})
        self.policy.save(resolves=dict(day=day,n=(used.get('n',0) if used.get('day')==day else 0)+1))

    async def peer(self,client,name,user=False):
        """Look up a public username once, then reuse the saved id. Raises ValueError when absent, NoBudget when the daily limit is spent."""
        row=self.db.execute('SELECT id,hash,checked FROM research_peers WHERE name=?',(name,)).fetchone()
        if row and row[0]:
            ref=types.InputPeerUser(row[0],row[1]) if user else types.InputPeerChannel(row[0],row[1])
            try:
                entity=await client.get_entity(ref)
                if username(entity)==name:
                    return entity
            except (ValueError,TypeError,errors.ChannelInvalidError,errors.ChannelPrivateError,
                    errors.PeerIdInvalidError,errors.UserIdInvalidError):
                pass
            with self.db:
                self.db.execute('DELETE FROM research_peers WHERE name=?',(name,))
        elif row and time.time()-row[2]<MISSING_TTL:
            raise ValueError('Имя не найдено')
        if self.resolves_left()<=0:
            raise NoBudget()
        self.spend_resolve()
        try:
            entity=await client.get_entity('@'+name)
        except (ValueError,errors.UsernameInvalidError,errors.UsernameNotOccupiedError):
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO research_peers VALUES(?,?,?,?)',(name,0,0,int(time.time())))
            raise ValueError('Имя не найдено')
        if username(entity)==name and getattr(entity,'access_hash',None) is not None:
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO research_peers VALUES(?,?,?,?)',(name,entity.id,entity.access_hash,int(time.time())))
        return entity

    def view(self):
        now=int(time.time())
        count,ok,last=self.db.execute('SELECT count(*),coalesce(sum(ok),0),max(checked) FROM research_checks').fetchone()
        return dict(sender=self.cat.get('research'),status=self.status,policy=self.policy.snapshot(),
                    nextAt=self.next_at,total=self.db.execute('SELECT count(*) FROM sources').fetchone()[0],checked=count,ok=ok,last=last,
                    items=[dict(r) for r in self.db.execute("""SELECT * FROM research_posts
                    WHERE published>=? ORDER BY first DESC LIMIT 2000""",(now-30*86400,))],
                    topics=[dict(r) for r in self.db.execute("""SELECT topic,count(*) AS total,max(published) AS recent
                    FROM research_topics WHERE published>=? GROUP BY topic ORDER BY total DESC""",(now-7*86400,))])
    async def inspect(self,client,row,now):
        name=row['name']
        self.stage='Поиск открытой площадки'
        group=await self.peer(client,name)
        if not isinstance(group,types.Channel) or username(group)!=name or group.restricted or group.fake or group.scam:
            raise ValueError('Недоступная площадка')
        base='https://t.me/'+name
        await asyncio.sleep(2)
        self.stage='Чтение публикаций'
        posts=await client.get_messages(group,limit=24)
        about=''
        if group.broadcast:
            await asyncio.sleep(2)
            self.stage='Чтение описания'
            full=(await client(functions.channels.GetFullChannelRequest(group))).full_chat
            about=full.about or ''
            pin=getattr(full,'pinned_msg_id',None)
            if pin and not any(m.id==pin for m in posts if m):
                await asyncio.sleep(2)
                self.stage='Чтение закреплённой публикации'
                posts=list(posts)+[await client.get_messages(group,ids=pin)]
        # Keep only category, link, professional attribution and dates. No text or member database.
        entries=[(base,about,now)] if about else []
        read_at=max(now,int(time.time()))
        for m in posts:
            if not isinstance(m,types.Message) or not m.message or m.fwd_from or m.out or m.via_bot_id:
                continue
            stamp=int(m.date.timestamp())
            if read_at-30*86400<=stamp<=read_at:
                entries.append((base+'/'+str(m.id),m.message,stamp))
        signals=[]; topics=[]; resolved={}
        for url,body,stamp in entries:
            if group.broadcast and url!=base and stamp>=now-7*86400 and not SPAM.search(normal(body)):
                topics.extend((url,label,stamp) for label,rx in THEMES if re.search(rx,normal(body)))
            info=detect(body)
            if not info or (url==base and info[0]!='Автор'):
                continue
            kind,reason=info
            handle=explicit(body,name)
            if handle and handle not in resolved and len(resolved)<3:
                try:
                    await asyncio.sleep(2)
                    self.stage='Проверка делового профиля'
                    user=await self.peer(client,handle,user=True)
                    if isinstance(user,types.User) and username(user)==handle and not (user.bot or user.deleted or user.scam or user.fake or user.restricted or user.is_self):
                        resolved[handle]=' '.join(filter(None,[user.first_name,user.last_name]))[:100] or '@'+handle
                    else:
                        resolved[handle]=''
                except (ValueError,errors.UsernameInvalidError,errors.UsernameNotOccupiedError):
                    resolved[handle]=''
                except NoBudget:
                    pass
            if not resolved.get(handle):
                handle=''
            if kind=='Автор' and handle and not re.search(r'автор(?: канала| блога)?|связь со мной|связаться со мной|моя личка|личка|мой телеграм|пишите мне|мне в личку|написать мне|по работе со мной',normal(body)):
                kind='Контакт'
            if kind=='Автор' and not handle:
                continue
            title=resolved.get(handle) or group.title[:100]
            signals.append((url,name,title,handle,kind,reason,now,stamp))
        with self.db:
            self.db.executemany("DELETE FROM research_posts WHERE url=? AND source=?",
                [(url,name) for url,_,_ in entries if not any(x[0]==url for x in signals)])
            self.db.executemany("""INSERT INTO research_posts VALUES(?,?,?,?,?,?,?,?)
              ON CONFLICT(url) DO UPDATE SET title=excluded.title,handle=excluded.handle,kind=excluded.kind,
              reason=excluded.reason,published=excluded.published,first=CASE WHEN handle=excluded.handle THEN first ELSE excluded.first END""",signals)
            self.db.executemany("INSERT OR REPLACE INTO research_topics VALUES(?,?,?)",topics)
            self.db.execute('DELETE FROM research_posts WHERE published<?',(now-30*86400,))
            self.db.execute('DELETE FROM research_topics WHERE published<?',(now-7*86400,))
    async def step(self,g):
        sender=self.cat.get('research')
        if not sender or sender not in g.clients or sender in g.paused or g.read_blocked():
            self.status=g.read_blocked() or g.startup or g.link_status.get(sender) or ('Ожидаю подключения' if sender else 'Выключен')
            return
        now=int(time.time())
        known='' if self.resolves_left()>0 else ' AND s.name IN (SELECT name FROM research_peers WHERE id!=0)'
        row=self.db.execute("""SELECT s.* FROM sources s LEFT JOIN research_checks c ON c.source=s.name
            WHERE coalesce(c.checked,0)<?"""+known+""" ORDER BY coalesce(c.checked,0),s.rowid LIMIT 1""",(now-7200,)).fetchone()
        if not row:
            self.status=('Новые площадки — завтра: дневной лимит поиска по имени исчерпан' if known else
                         'Все доступные площадки проверены за последние два часа')
            return
        async with g.lock:
            if sender!=self.cat.get('research') or sender in g.paused or g.read_blocked():
                return
            uid,client=g.clients[sender]
            self.stage='Сверка рабочего аккаунта'
            me=await client.get_me()
            if not me or me.id!=uid or username(me)!=sender:
                g.pause(sender)
                return
            ok=0
            try:
                await asyncio.wait_for(self.inspect(client,row,now),36)
                ok=1
                self.status='Проверена @'+row['name']
            except (errors.FloodWaitError,errors.PeerFloodError,errors.UnauthorizedError,
                    errors.AuthKeyNotFound,errors.AuthKeyDuplicatedError,errors.ServerError,asyncio.TimeoutError):
                raise
            except NoBudget:
                self.status='Новые площадки — завтра: дневной лимит поиска по имени исчерпан'
                return
            except (ValueError,errors.RPCError):
                self.status='Не удалось прочитать @'+row['name']
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO research_checks VALUES(?,?,?)',(row['name'],now,ok))
            if ok:
                self.policy.success()
            return True

    async def once(self,g):
        sender=self.cat.get('research')
        if not sender or sender not in g.clients or sender in g.paused or g.read_blocked():
            self.status=g.read_blocked() or g.startup or g.link_status.get(sender) or ('Ожидаю подключения' if sender else 'Выключен')
            return 5
        now=int(time.time())
        if self.next_at>now:
            return min(5,self.next_at-now)
        try:
            checked=await asyncio.wait_for(self.step(g),45)
            delay=self.policy.pace if checked else 60
        except (errors.FloodWaitError,errors.PeerFloodError) as exc:
            g.read_limit(sender,exc,self.stage)
            self.status=g.read_blocked() or 'Проверка приостановлена'
            delay=0
        except (errors.UnauthorizedError,errors.AuthKeyNotFound,errors.AuthKeyDuplicatedError):
            g.pause(sender)
            g.link_status[sender]='Сеанс недействителен. Нужен вход.'
            self.status=g.link_status[sender]
            delay=0
        except (OSError,asyncio.TimeoutError,errors.ServerError):
            self.status='Сбой связи. Повторю ту же площадку.'
            delay=max(180,self.policy.pace)
        except Exception:
            self.status='Ошибка чтения. Повторю ту же площадку.'
            delay=max(300,self.policy.pace)
        self.next_at=int(time.time())+delay if delay else 0
        if delay:
            self.policy.save(next_at=self.next_at)
        return 5

    async def loop(self,g):
        self.next_at=self.policy.data.get('next_at',0)
        while True:
            await asyncio.sleep(await self.once(g))
