"""Локальное подключение рабочих аккаунтов. Сеансы только в памяти."""
import asyncio
import sqlite3
from discovery import Discovery
from pipeline import Pipeline
from warm import Warm, exclusions
from candidates import Candidates
from chats import Chats
import random
from growth import (Ledger, Problem, VISITS, NAME, EMOJI, active_stories, suggestion, username,
                    match_contacts, search_public, data_dir, RECHECK)
import signal
import traceback
import base64
import binascii
import getpass
import json
import re
import secrets
import subprocess
import sys
import os
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from telethon import TelegramClient, functions, types, errors
from telethon.sessions import MemorySession

CHANNEL = 'kontentkotoriiprodaet'
PER_VISIT = 2  # не больше двух реакций на самые свежие истории за визит
PORT = 18764
# Порты, через которые открывают панель (на сервере — через SSH-туннель, например 18765).
PANEL_HOSTS = {'127.0.0.1:%s' % p.strip() for p in
               (os.environ.get('VZRIV_PANEL_PORTS') or str(PORT)).split(',') if p.strip().isdigit()}
POOL = '*'              # расписание на все подключённые аккаунты
PACE = 60               # не больше одной проверки человека в минуту на аккаунт
WARMUP_DAYS = 7         # новый аккаунт первую неделю — в половину скорости
# Поиск человека по @имени (contacts.ResolveUsername) Telegram ограничивает строже всего.
# Каждого нового человека ищем один раз и не больше этого числа в сутки на аккаунт.
PEOPLE_PER_DAY = 40      # стартовый суточный лимит поиска людей по @имени на аккаунт
PEOPLE_MIN, PEOPLE_MAX = 20, 150   # гибкий лимит: растёт без ограничений Telegram, падает при ограничении
PEOPLE_GROW = 1.2        # +20% на следующий день, если вчерашний лимит выбран (>=90%) и Telegram не ограничивал
PEOPLE_CUT = 0.7         # -30% сразу при ограничении поиска
SCAN_EVERY = 2*3600     # пакетная проверка: у кого появились новые истории (до 100 человек за запрос)
SCAN_BATCH = 100
NO_STORY_WAIT = 6*3600  # без новой истории следующий визит — не раньше; пакетная проверка позовёт раньше
QUIET_DAYS = 7          # неделю без историй — «тихий» человек
QUIET_WAIT = 60*3600    # тихого проверяем раз в 2,5 дня; новую историю заметит пакетная проверка
BLIND_WAIT = 3*3600     # пакетная проверка не работает: без истории — через 3 ч (история живёт сутки)
BLIND_QUIET_WAIT = 12*3600   # то же для тихих
SCAN_GAP = 10           # пауза между пачками пакетной проверки, с
SCAN_RETRY = 120        # просьбу Telegram подождать до 2 минут выдерживаем и продолжаем
SESSIONS_EVERY = 6*3600  # раз в 6 ч сверяем список устройств аккаунта
OTHER_ACTIVE = 2*3600    # копия программы, активная за последние 2 ч, — второй экземпляр
SHORT_FLOOD = 300       # ограничение Telegram до 5 мин — без остановки: выдерживаем в 10 раз дольше
SHORT_HOLD = 600        # и не меньше 10 минут
ODD_HOLD = 2*3600       # три непредвиденные ошибки за час — перерыв 2 ч вместо остановки
FRESH_HOURS = 72         # после нового входа 3 суток — половинная скорость
REVOKED = 'Telegram отключил сеанс (вход признан подозрительным). Нужен повторный вход'
HIDE_EVERY = 300         # «Скрыть мои истории от»: не чаще одного человека в 5 мин, поиск — из дневного лимита
SUBS_EVERY = 3600        # замер числа подписчиков канала раз в час
RESOLVE_SPREAD = 12*3600 # суточный лимит растягивается минимум на 12 часов, без серий подряд


class NoResolve(Problem):
    pass


class Missing(Problem):
    pass
NET_ERRORS = (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, errors.ServerError)


def log(message):
    print(time.strftime('%d.%m %H:%M:%S ') + message, flush=True)


def parse_story(url):
    m = re.fullmatch(r'https://t\.me/('+NAME+r')/s/([1-9][0-9]{0,9})', str(url).lower())
    if not m or int(m[2]) > 2147483647:
        raise Problem('Нужна публичная ссылка вида https://t.me/username/s/123')
    return m[1], int(m[2])


def valid_origin(host, origin, port=None):
    return host in PANEL_HOSTS and origin == 'http://' + host


def photo_bytes(value):
    if not value:
        return None
    if not isinstance(value, str) or not value.startswith('data:image/jpeg;base64,'):
        raise Problem('Выберите фото заново.')
    try:
        raw = base64.b64decode(value.split(',', 1)[1], validate=True)
    except (ValueError, binascii.Error):
        raise Problem('Ошибка чтения фотографии.')
    if len(raw) > 400000 or not raw.startswith(b'\xff\xd8\xff') or not raw.endswith(b'\xff\xd9'):
        raise Problem('Нужен снимок JPEG до 400 КБ.')
    return raw


class Gateway:
    def __init__(self,ledger=None):
        self.ledger=ledger or Ledger()
        self.discovery=Discovery(self.ledger)
        self.pipeline=Pipeline(self.discovery)
        self.jobs={}
        self.cache={}
        self.clients = {}
        self.tickets = {}
        self.sent = set()
        self.paused = set()
        self.lock = asyncio.Lock()
        self.next_probe={}
        self.failures={}
        self.link_status={}
        self.last_seen={}
        self.interruptions={}
        self.managed=False
        self.startup=""
        self.retry_login=asyncio.Event()
        self.warm=None
        self.held={}
        self.oddities=[]
        db=self.ledger.db
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS jobs(owner TEXT PRIMARY KEY, handle TEXT, fallback TEXT, names TEXT, created INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS account_pauses(handle TEXT PRIMARY KEY, reason TEXT, at INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS user_peers(author TEXT, owner INTEGER, id INTEGER, hash INTEGER, PRIMARY KEY(author,owner))')
        self.paused.update(r[0] for r in db.execute('SELECT handle FROM account_pauses'))
        self.next_tick={}
        self.scan_ok={}       # аккаунт → время последней успешной пакетной проверки
        self.scan_block={}    # аккаунт → до какого времени пакетная проверка отложена
        self.scan_last={}     # аккаунт → время последней пакетной проверки (в том числе в режиме сверки)
        self.scan_seen={}     # человек → (последняя история по пакетной проверке, когда)
        self.hot={}           # @имя → когда пакетная проверка нашла у него новую историю: такие идут первыми
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS assignments(author TEXT PRIMARY KEY, handle TEXT NOT NULL, at INTEGER)')
            db.execute('CREATE TABLE IF NOT EXISTS accounts(handle TEXT PRIMARY KEY, added INTEGER)')
            if not db.execute('SELECT 1 FROM assignments LIMIT 1').fetchone():
                # Переход на несколько аккаунтов: всех, кого уже вели, закрепляем за аккаунтом,
                # который вёл расписание (до этой версии аккаунт был один).
                top=db.execute("SELECT handle FROM reactions WHERE origin='schedule' GROUP BY handle "
                               "ORDER BY MAX(ts) DESC LIMIT 1").fetchone()
                if top:
                    db.execute('INSERT OR IGNORE INTO assignments SELECT author,?,? FROM identities',(top[0],int(time.time())))
        self.assign=dict(db.execute('SELECT author,handle FROM assignments'))
        self.warm=Warm(self)
        self.candidates=Candidates(self)
        self.chats=Chats(self)
        self.chats.pace_base=PACE
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS resolve_budget(uid INTEGER PRIMARY KEY, day TEXT, n INTEGER, blocked INTEGER)')
            cols={r[1] for r in db.execute('PRAGMA table_info(resolve_budget)')}
            for col in ('cap','last_flood','last_at'):
                if col not in cols:
                    db.execute(f'ALTER TABLE resolve_budget ADD COLUMN {col} INTEGER')

    # --- Суточный лимит поиска новых людей по @имени, отдельно для каждого аккаунта.
    def resolve_state(self,uid):
        """(день, поисков сегодня, блок до, лимит на сегодня, время последнего поиска).
        При смене дня лимит пересчитывается: рост, если вчера он выбран и ограничений не было."""
        db=self.ledger.db
        row=db.execute('SELECT day,n,blocked,cap,last_flood,last_at FROM resolve_budget WHERE uid=?',(uid,)).fetchone()
        day=time.strftime('%Y-%m-%d')
        if not row:
            return day,0,0,PEOPLE_PER_DAY,0
        old_day,n,blocked,cap,flood,last=row[0],row[1] or 0,row[2] or 0,row[3] or PEOPLE_PER_DAY,row[4] or 0,row[5] or 0
        if old_day!=day:
            new=cap
            if n>=cap*0.9 and time.time()-flood>24*3600:
                new=min(PEOPLE_MAX,max(cap+5,int(cap*PEOPLE_GROW)))
            with db:
                db.execute('UPDATE resolve_budget SET day=?,n=0,cap=? WHERE uid=?',(day,new,uid))
            log(f'Поиск людей, аккаунт {uid}: вчера {n} из {cap}, лимит на сегодня {new}')
            return day,0,blocked,new,last
        return day,n,blocked,cap,last

    def resolves_left(self,uid,handle=None):
        day,n,blocked,cap,last=self.resolve_state(uid)
        if blocked>time.time():
            return 0
        limit=max(1,cap//2) if handle and self.pace(handle)>PACE else cap
        if RESOLVE_SPREAD and time.time()-last<RESOLVE_SPREAD/limit:
            return 0   # не подряд: следующий поиск — после паузы, найденные люди продолжают получать визиты
        return max(0,limit-n)

    def spend_resolve(self,uid,blocked=None):
        day,n,old,cap,last=self.resolve_state(uid)
        now=int(time.time())
        with self.ledger.db:
            if blocked:
                cut=max(PEOPLE_MIN,int(cap*PEOPLE_CUT))
                self.ledger.db.execute('INSERT OR REPLACE INTO resolve_budget(uid,day,n,blocked,cap,last_flood,last_at) VALUES(?,?,?,?,?,?,?)',
                                       (uid,day,n,blocked,cut,now,last))
                log(f'Поиск людей, аккаунт {uid}: ограничение Telegram, лимит снижен {cap} → {cut}')
            else:
                row=self.ledger.db.execute('SELECT last_flood FROM resolve_budget WHERE uid=?',(uid,)).fetchone()
                self.ledger.db.execute('INSERT OR REPLACE INTO resolve_budget(uid,day,n,blocked,cap,last_flood,last_at) VALUES(?,?,?,?,?,?,?)',
                                       (uid,day,n+1,old,cap,(row[0] if row else 0) or 0,now))

    def known(self,uid):
        return {r[0] for r in self.ledger.db.execute('SELECT author FROM user_peers WHERE owner=?',(uid,))}

    async def channel(self,client,uid):
        """Канал по сохранённому номеру; поиск по имени — только если номера нет."""
        saved=json.loads(self.discovery.get('channel_peers') or '{}')
        legacy=json.loads(self.discovery.get('channel_peer_v1') or '{}')
        if legacy.get('uid') and str(legacy['uid']) not in saved:
            saved[str(legacy['uid'])]=[legacy['id'],legacy['hash']]
        if str(uid) in saved:
            try:
                return await client.get_entity(types.InputPeerChannel(*saved[str(uid)]))
            except (ValueError,TypeError,errors.ChannelInvalidError,errors.ChannelPrivateError):
                pass
        target=await client.get_entity('@'+CHANNEL)
        if isinstance(target,types.Channel) and target.access_hash is not None:
            saved[str(uid)]=[target.id,target.access_hash]
            self.discovery.put('channel_peers',json.dumps(saved))
        return target

    # --- Подписчики канала: замер раз в час, история в subscriber_counts.
    async def measure_subscribers(self):
        db=self.ledger.db
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS subscriber_counts(ts INTEGER, channel TEXT, total INTEGER)')
        last=db.execute('SELECT MAX(ts) FROM subscriber_counts WHERE channel=?',(CHANNEL,)).fetchone()[0] or 0
        if time.time()-last<SUBS_EVERY-60 or self.read_blocked():
            return
        ready=[h for h in self.clients if h not in self.paused]
        if not ready:
            return
        async with self.lock:
            handle=ready[0]
            if handle not in self.clients or handle in self.paused:
                return
            uid,client=self.clients[handle]
            try:
                full=await client(functions.channels.GetFullChannelRequest(await self.channel(client,uid)))
            except (errors.FloodWaitError,errors.PeerFloodError) as exc:
                log(f'Замер подписчиков отложен: Telegram просит паузу {getattr(exc,"seconds","?")} с')
                return
            except (errors.RPCError,ValueError,OSError,asyncio.TimeoutError):
                return
        n=full.full_chat.participants_count
        if n is not None:
            with db:
                db.execute('INSERT INTO subscriber_counts VALUES(?,?,?)',(int(time.time()),CHANNEL,n))

    # --- Пакетная проверка историй: один запрос на 100 человек вместо визита к каждому.
    def scan_alive(self,handle):
        return self.scan_trusted() and time.time()-self.scan_ok.get(handle,0)<SCAN_EVERY*1.5

    # Сверка: пакетной проверке доверяем, только когда визиты подтвердили её данные.
    def scan_score(self):
        s=json.loads(self.discovery.get('story_scan_v1') or '{}')
        return s.get('hit',0),s.get('miss',0)

    def scan_trusted(self):
        hit,miss=self.scan_score()
        return hit>=10 and miss<=hit*0.05

    def scan_check(self,pid,has_story):
        seen=self.scan_seen.get(pid)
        if not seen or time.time()-seen[1]>SCAN_EVERY or not has_story:
            return
        hit,miss=self.scan_score()
        if seen[0]:
            hit+=1
        else:
            miss+=1
        self.discovery.put('story_scan_v1',json.dumps(dict(hit=hit,miss=miss)))

    def story_wait(self,handle,pid,now,alive=None):
        """Через сколько секунд снова заглянуть к человеку без новой истории."""
        quiet=now-self.ledger.quiet_since(pid)>=QUIET_DAYS*86400
        if self.scan_alive(handle) if alive is None else alive:
            return QUIET_WAIT if quiet else NO_STORY_WAIT
        return BLIND_QUIET_WAIT if quiet else BLIND_WAIT

    def scan_targets(self,handle,uid,now):
        """Найденные люди этого аккаунта, которым положен визит (не в перерыве между визитами)."""
        db=self.ledger.db
        names={}
        for job in self.jobs.values():
            if handle in self.pool(job):
                for n in job['authors']:
                    if self.assign.get(n)==handle:
                        names[n]=job
        out=[]
        for author,pid,phash in db.execute('SELECT author,id,hash FROM user_peers WHERE owner=?',(uid,)).fetchall():
            if author not in names:
                continue
            if self.ledger.step(pid)>=VISITS or self.ledger.due(pid)>now+RECHECK:
                continue
            out.append((author,pid,phash))
        out.sort(key=lambda t:self.scan_seen.get(t[1],(0,0))[1])   # давно не проверенные — первыми
        return out

    async def scan_stories(self,handle):
        now=time.time()
        if (handle not in self.clients or not self.ready(handle) or self.scan_block.get(handle,0)>now
                or now-self.scan_last.get(handle,0)<SCAN_EVERY):
            return
        self.scan_last[handle]=now
        uid,client=self.clients[handle]
        targets=self.scan_targets(handle,uid,now)
        last=dict(self.ledger.db.execute('SELECT peer,MAX(story) FROM reactions GROUP BY peer').fetchall())
        tops={}
        cut=''
        i=0
        retries=0
        while i<len(targets):
            chunk=targets[i:i+SCAN_BATCH]
            wait=0
            async with self.lock:
                if not self.ready(handle):
                    if not tops:
                        self.scan_last[handle]=0   # аккаунт на паузе — повторим сразу после неё, а не через 2 часа
                    return
                try:
                    users=await client(functions.users.GetUsersRequest(
                        [types.InputUser(pid,phash) for _,pid,phash in chunk]))
                except (errors.FloodWaitError,errors.PeerFloodError) as exc:
                    seconds=getattr(exc,'seconds',0) or 0
                    if isinstance(exc,errors.FloodWaitError) and seconds<=SCAN_RETRY and retries<3:
                        wait=seconds+5   # короткая просьба подождать: выдерживаем и продолжаем с этой же пачки
                    else:
                        self.scan_block[handle]=time.time()+max(SCAN_EVERY,seconds)
                        cut=f'Telegram просит паузу {seconds or "?"} с'
                except (errors.RPCError,ValueError,TypeError) as exc:
                    self.scan_block[handle]=time.time()+SCAN_EVERY
                    cut=f'ошибка {type(exc).__name__}'
            if cut:
                break
            if wait:
                retries+=1
                await asyncio.sleep(wait)
                continue
            for u in users:
                if isinstance(u,types.User):
                    recent=u.stories_max_id
                    tops[u.id]=(getattr(recent,'max_id',None) if recent is not None else None) or 0
            i+=SCAN_BATCH
            await asyncio.sleep(SCAN_GAP)
        if cut and not tops:
            log(f'@{handle}: пакетная проверка историй отложена ({cut}), визиты идут по-старому')
            return
        if cut:   # проверенная часть годится; остальные — первыми в следующий раз
            log(f'@{handle}: пакетная проверка прервана ({cut}) — проверено {len(tops)} из {len(targets)}')
        targets=[t for t in targets if t[1] in tops]
        active=sum(1 for v in tops.values() if v)
        for pid,top in tops.items():
            self.scan_seen[pid]=(top,time.time())
        if not self.scan_trusted():
            hit,miss=self.scan_score()
            log(f'@{handle}: пакетная проверка (сверка) — {len(targets)} чел., с историями {active}; '
                f'визиты подтвердили {hit}, расхождений {miss}. Пока визиты идут по-старому.')
            return
        # Проверка самой проверки: если Telegram не показал историй ни у кого, а мы недавно
        # ставили реакции этим людям, — данным не верим и ничего не откладываем.
        recent_peers={r[0] for r in self.ledger.db.execute(
            "SELECT DISTINCT peer FROM reactions WHERE status='sent' AND ts>?",(int(now)-12*3600,))}
        if targets and not active and recent_peers & {pid for _,pid,_ in targets}:
            self.scan_block[handle]=time.time()+24*3600
            log(f'@{handle}: пакетная проверка не видит историй ({len(targets)} чел.) — не доверяю, визиты идут по-старому')
            return
        now=time.time()
        fresh=0
        for author,pid,_ in targets:
            top=tops.get(pid,0)
            for job in self.jobs.values():
                if author not in job['authors']:
                    continue
                if top>last.get(pid,0):
                    job['authors'][author]=min(job['authors'][author],now)
                    self.hot[author]=now
                    with self.ledger.db:   # снять короткое ожидание «заглянуть через 30 минут», перерыв между визитами не трогать
                        self.ledger.db.execute('UPDATE schedule SET due=? WHERE peer=? AND due<=?',(int(now),pid,int(now+RECHECK)))
                    fresh+=1
                else:
                    wait=self.story_wait(handle,pid,now,alive=True)
                    if job['authors'][author]<now+wait:
                        job['authors'][author]=now+wait
        self.scan_ok[handle]=time.time()
        if targets:
            log(f'@{handle}: пакетная проверка историй — {len(targets)} чел., с историями {active}, новых для нас {fresh}')

    async def scan_loop(self):
        while True:
            for handle in list(self.clients):
                await self.scan_stories(handle)
            await asyncio.sleep(60)

    async def subscribers_loop(self):
        while True:
            await self.measure_subscribers()
            await asyncio.sleep(300)

    # --- Несколько аккаунтов: человек закреплён за одним аккаунтом навсегда.
    def register(self,handle):
        db=self.ledger.db
        first=db.execute('SELECT MIN(ts) FROM reactions WHERE handle=?',(handle,)).fetchone()[0]
        with db:
            db.execute('INSERT OR IGNORE INTO accounts VALUES(?,?)',(handle,first or int(time.time())))

    def pace(self,handle):
        row=self.ledger.db.execute('SELECT added FROM accounts WHERE handle=?',(handle,)).fetchone()
        young=row is not None and time.time()-row[0]<WARMUP_DAYS*86400
        return PACE*2 if young or self.fresh(handle) else PACE

    # --- Безопасность сеанса: один экземпляр программы на аккаунт, без лишних устройств.
    def fresh(self,handle):
        at=float(self.discovery.get('login_at:'+handle) or 0)
        return time.time()-at<FRESH_HOURS*3600

    def mark_login(self,handle):
        self.discovery.put('login_at:'+handle,str(int(time.time())))

    async def lost(self,handle,client):
        """get_me() вернул пусто: сеанс отключён Telegram или временный сбой."""
        try:
            await asyncio.wait_for(client(functions.updates.GetStateRequest()),12)
        except (errors.UnauthorizedError,errors.AuthKeyNotFound,errors.AuthKeyDuplicatedError):
            return self.revoked(handle)
        except Exception:
            self.hold(handle,60,'Нет связи с Telegram. Переподключаюсь.')
            return
        self.pause(handle,'Имя или владелец аккаунта изменились')

    def revoked(self,handle):
        self.pause(handle,REVOKED)
        self.link_status[handle]='Сеанс отключён Telegram. Нужен вход.'
        self.discovery.put('revoked:'+handle,str(int(time.time())))

    async def check_sessions(self,handle):
        """Сверка «Устройств»: второй экземпляр программы — пауза; старые сеансы программы закрываем."""
        if handle not in self.clients or handle in self.paused:
            return
        uid,client=self.clients[handle]
        try:
            res=await asyncio.wait_for(client(functions.account.GetAuthorizationsRequest()),20)
        except (errors.UnauthorizedError,errors.AuthKeyNotFound,errors.AuthKeyDuplicatedError):
            return self.revoked(handle)
        except (errors.FloodWaitError,errors.RPCError,*NET_ERRORS,asyncio.TimeoutError) as exc:
            log(f'@{handle}: список устройств недоступен ({type(exc).__name__})')
            return
        ours=getattr(client,'api_id',None); now=time.time(); extra=[]
        for a in res.authorizations:
            if a.current:
                continue
            where=a.country or 'страна неизвестна'
            if ours and a.api_id==ours:
                active=a.date_active.timestamp() if a.date_active else 0
                if now-active<OTHER_ACTIVE:
                    self.pause(handle,f'Программа уже работает с этого аккаунта на другом устройстве ({where}). '
                               'Второй экземпляр остановлен')
                    return 'conflict'
                try:
                    await client(functions.account.ResetAuthorizationRequest(hash=a.hash))
                    log(f'@{handle}: закрыт старый сеанс программы ({where})')
                except (errors.RPCError,*NET_ERRORS) as exc:
                    extra.append(f'старый сеанс программы ({where}, {type(exc).__name__})')
            elif not a.official_app or a.platform.lower() in ('web','') or 'web' in (a.app_name or '').lower():
                extra.append(f'{a.app_name or a.device_model} ({where})')
        if extra:
            log(f'@{handle}: кроме телефона подключены: {", ".join(extra)}. '
                'Лишние устройства повышают риск отключения — закройте их в «Устройствах».')
        return 'ok'

    # --- «Скрыть мои истории от»: люди из exclusions.txt не видят истории рабочих аккаунтов.
    def hidden(self,handle):
        db=self.ledger.db
        db.execute('CREATE TABLE IF NOT EXISTS story_hidden(handle TEXT, name TEXT, status TEXT, peer INTEGER, at INTEGER, '
                   'PRIMARY KEY(handle,name))')
        return {r[0]:r[1] for r in db.execute('SELECT name,status FROM story_hidden WHERE handle=?',(handle,))}

    async def hide_one(self,handle):
        """Одно @имя из исключений → список «Скрыть мои истории от» (не блокировка: писать человек может)."""
        if not self.ready(handle) or self.read_blocked():
            return
        todo=sorted(exclusions()-set(self.hidden(handle)))
        uid,client=self.clients[handle]
        if not todo or self.resolves_left(uid,handle)<=0:
            return
        name=todo[0]
        async with self.lock:
            if not self.ready(handle):
                return
            self.spend_resolve(uid)   # Telegram считает и неудачные поиски
            pid=None
            try:
                person=await client.get_entity('@'+name)
            except errors.FloodWaitError as exc:
                self.spend_resolve(uid,blocked=int(time.time())+exc.seconds+300)
                log(f'Поиск по @имени ограничен Telegram на {exc.seconds} с (аккаунт {uid}). Скрытие историй продолжится позже.')
                return
            except (ValueError,errors.UsernameInvalidError,errors.UsernameNotOccupiedError):
                status='нет такого @имени'
            else:
                if not isinstance(person,types.User) or person.bot:
                    status='не пользователь'
                else:
                    try:
                        await client(functions.contacts.BlockRequest(id=person,my_stories_from=True))
                    except (errors.FloodWaitError,errors.PeerFloodError) as exc:
                        self.hold(handle,getattr(exc,'seconds',3600)+60,'Telegram ограничил «Скрыть истории». Пауза.')
                        return
                    status,pid='скрыто',person.id
            with self.ledger.db:
                self.ledger.db.execute('INSERT OR REPLACE INTO story_hidden VALUES(?,?,?,?,?)',
                                       (handle,name,status,pid,int(time.time())))
            left=len(todo)-1
            log(f'@{handle}: истории скрыты от @{name}, осталось {left}' if pid
                else f'@{handle}: @{name} — {status}, пропущен, осталось {left}')
            if not left:
                done=self.hidden(handle)
                miss=[n for n,st in done.items() if st!='скрыто']
                log(f'@{handle}: «Скрыть мои истории от» готово — {len(done)-len(miss)} чел.'
                    + (f'; не найдены: {", ".join("@"+n for n in miss)}' if miss else ''))

    async def hide_loop(self):
        while True:
            for handle in list(self.clients):
                try:
                    await self.hide_one(handle)
                except (errors.RPCError,*NET_ERRORS) as exc:
                    log(f'@{handle}: скрытие историй — ошибка {type(exc).__name__}, повтор позже')
            await asyncio.sleep(HIDE_EVERY)

    async def sessions_loop(self):
        while True:
            for handle in list(self.clients):
                await self.check_sessions(handle)
            await asyncio.sleep(SESSIONS_EVERY)

    def pool(self,job):
        return list(self.clients) if job['handle']==POOL else [job['handle']]

    def load(self):
        counts={}
        for h in self.assign.values():
            counts[h]=counts.get(h,0)+1
        return counts

    def bind(self,author,handle):
        self.assign[author]=handle
        with self.ledger.db:
            self.ledger.db.execute('INSERT OR IGNORE INTO assignments VALUES(?,?,?)',(author,handle,int(time.time())))

    # --- Короткая пауза при обрыве связи: расписания сохраняются, аккаунт продолжит сам.
    def hold(self,handle,seconds,reason):
        self.held[handle]=time.monotonic()+seconds
        self.link_status[handle]=reason
        log(f'@{handle}: {reason} (пауза {seconds} с)')

    def ready(self,handle):
        return (handle in self.clients and handle not in self.paused
                and self.held.get(handle,0)<=time.monotonic())

    # --- Расписания хранятся в базе и возвращаются после перезапуска.
    def persist(self,owner):
        db=self.ledger.db
        job=self.jobs.get(owner)
        with db:
            if not job or not job['authors']:
                db.execute('DELETE FROM jobs WHERE owner=?',(owner,))
            else:
                db.execute('INSERT OR REPLACE INTO jobs VALUES(?,?,?,?,?)',
                           (owner,job['handle'],job.get('fallback'),json.dumps(list(job['authors'])),int(time.time())))

    def restore_jobs(self,only=None):
        progress=self.ledger.progress()
        now=time.time()
        restored=[]
        for owner,handle,fallback,names in self.ledger.db.execute('SELECT owner,handle,fallback,names FROM jobs').fetchall():
            if owner in self.jobs or (only and handle not in (only,POOL)):
                continue
            if handle!=POOL and (handle not in self.clients or handle in self.paused):
                continue
            if handle==POOL and not self.clients:
                continue
            active={n for j in self.jobs.values() for n in j['authors']}
            authors={n:max(now,progress.get(n,{}).get('due',0)) for n in json.loads(names)
                     if n not in active and progress.get(n,{}).get('visits',0)<VISITS}
            if authors:
                self.jobs[owner]=dict(handle=handle,authors=authors,fallback=fallback,status='Ожидает проверки')
                restored.append(f'{owner}:{len(authors)}')
            else:
                self.persist(owner)
        if restored:
            log('Восстановлены расписания: '+', '.join(restored))

    def read_blocked(self):
        return self.pipeline.policy.reason() if self.managed else ''

    def read_limit(self,handle,exc,stage):
        if not self.managed:
            self.limit(handle,exc)
            return
        self.pipeline.policy.limit(exc,stage)
        # Discard scheduled writes. Never replay a reaction after a pause.
        self.jobs.clear()
        if self.discovery.get('sender'):
            self.discovery.put('sender','')
        self.next_probe[handle]=time.monotonic()+self.pipeline.policy.remaining()+90

    async def check_link(self,handle):
        """Check the existing session only. Never start a new login or replay a write."""
        now=time.monotonic()
        if self.read_blocked() or handle not in self.clients or handle in self.paused or now<self.next_probe.get(handle,0):
            return
        async with self.lock:
            if self.read_blocked() or handle not in self.clients or handle in self.paused:
                return
            uid,client=self.clients[handle]
            try:
                if not client.is_connected():
                    await asyncio.wait_for(client.connect(),20)
                me=await asyncio.wait_for(client.get_me(),12)
                if not me:
                    await self.lost(handle,client)
                    return
                if me.id!=uid or username(me)!=handle:
                    self.pause(handle,'Имя или владелец аккаунта изменились')
                    self.link_status[handle]='Нужен повторный вход. Проверьте аккаунт.'
                    return
            except (errors.FloodWaitError,errors.PeerFloodError) as exc:
                self.read_limit(handle,exc,'Проверка соединения')
                if not self.managed:
                    self.link_status[handle]='Пауза по ограничению Telegram'
                return
            except (errors.UnauthorizedError,errors.AuthKeyNotFound,errors.AuthKeyDuplicatedError):
                self.revoked(handle)
                return
            except (*NET_ERRORS,errors.RPCError):
                attempts=min(self.failures.get(handle,0)+1,6)
                self.failures[handle]=attempts
                delay=min(300,10*2**(attempts-1))
                self.next_probe[handle]=time.monotonic()+delay
                self.link_status[handle]=f'Восстанавливаю связь. Проверка через {delay} с'
                if client.is_connected() and attempts>=2:
                    try:
                        await asyncio.wait_for(client.disconnect(),10)
                    except (OSError,asyncio.TimeoutError,errors.RPCError):
                        pass
                return
            self.next_probe[handle]=time.monotonic()+90
            if self.failures.pop(handle,None):
                log(f'@{handle}: связь восстановлена')
            if self.held.get(handle,0)<=time.monotonic():
                self.link_status.pop(handle,None)
            self.last_seen[handle]=int(time.time())

    async def maintain_links(self):
        while True:
            for handle in list(self.clients):
                try:
                    await self.check_link(handle)
                except Exception:
                    self.link_status[handle]='Ошибка проверки связи. Следующая попытка через минуту'
                    self.next_probe[handle]=time.monotonic()+60
            await asyncio.sleep(10)

    async def supervise(self,name,run,*args):
        while True:
            try:
                await run(*args)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            self.interruptions[name]=int(time.time())
            await asyncio.sleep(30)

    async def run(self, action, data):
        if action == 'accounts':
            return dict(handles=list(self.clients),paused=list(self.clients) if self.read_blocked() else list(self.paused),version=3,
                        recovery=1,policy=self.pipeline.policy.snapshot(),
                        managed=self.managed,startup=self.read_blocked() or self.startup,links=dict(self.link_status),lastSeen=dict(self.last_seen),
                        interruptions=dict(self.interruptions),discovery=True,research=True,
                        assigned=self.load(),pace={h:self.pace(h) for h in self.clients},warm=self.warm.view(),
                        uids={h:uid for h,(uid,_) in self.clients.items()},
                        jobs={k:{'handle':j['handle'],'total':len(j['authors']),
                                 'status':j['status'],'selected':list(j['authors']),'next':int(min(j['authors'].values()))}
                              for k,j in self.jobs.items()})
        # A stop can interrupt a running series after its current request.
        if action=='retry-read' and self.managed:
            async with self.lock:
                policy=self.pipeline.policy
                if data.get('confirmed') is not True or not policy.manual() or policy.remaining():
                    raise Problem('Повтор сейчас недоступен.')
                policy.save(code='',until=0,stage='',seconds=0)
                self.pipeline.status='Проверяю подключение'
                if not self.clients:
                    self.retry_login.set()
                else:
                    self.next_probe.clear()
                return {'retry':True}
        if action=='research':
            return dict(self.pipeline.view(),startup=self.read_blocked() or self.startup)
        if action=='research-sources':
            items=data.get('items')
            if not isinstance(items,list) or len(items)>500:
                raise Problem('Укажите до 500 открытых площадок.')
            if self.discovery.get('research') in self.clients:
                self.discovery.add(items)
            return dict(self.pipeline.view(),startup=self.read_blocked() or self.startup)
        if action=='research-stop':
            self.discovery.put('research','')
            self.pipeline.policy.save(installed=True)
            self.pipeline.status='Выключен'
            return {'stopped':True}
        if action=='discovery-stop':
            self.discovery.put('sender','')
            self.discovery.status='Остановлено'
            return {'stopped':True}
        if action=='sources':
            return self.discovery.view()
        if action=='stop-author':
            author=data.get('author')
            if not isinstance(author,str) or not re.fullmatch(NAME,author):
                raise Problem('Укажите имя контакта.')
            self.update_due(author,0)
            return {'stopped':True}
        if action=='stop':
            self.jobs.pop(data.get('owner'),None)
            with self.ledger.db:
                self.ledger.db.execute('DELETE FROM jobs WHERE owner=?',(data.get('owner'),))
            return {'stopped':True}
        if action=='chats':
            return self.chats.view()
        if action=='candidates':
            return self.candidates.view()
        if action in ('candidates-approve','candidates-reject'):
            if data.get('confirmed') is not True:
                raise Problem('Подтвердите решение.')
            try:
                result=self.candidates.decide(data.get('names'),action=='candidates-approve')
            except ValueError as exc:
                raise Problem(str(exc))
            log(f"Кандидаты: {'одобрено' if action=='candidates-approve' else 'отклонено'} {result['decided']}, в расписание {result['scheduled']}")
            return result
        if action=='candidates-add':
            items=data.get('items')
            if (not isinstance(items,list) or len(items)>20000 or not isinstance(data.get('source'),str)
                    or any(not isinstance(i,list) or len(i)!=2 or not all(isinstance(x,str) for x in i) for i in items)):
                raise Problem('Ошибка формата кандидатов.')
            return {'added':self.candidates.add(items,data['source'][:40])}
        if action=='resume':
            handle=data.get('handle')
            if data.get('confirmed') is not True or handle not in self.paused:
                raise Problem('Укажите приостановленный аккаунт и подтвердите.')
            self.paused.discard(handle)
            self.held.pop(handle,None)
            self.link_status.pop(handle,None)
            self.next_probe.pop(handle,None)
            with self.ledger.db:
                self.ledger.db.execute('DELETE FROM account_pauses WHERE handle=?',(handle,))
            log(f'@{handle}: пауза снята вручную')
            self.restore_jobs(handle)
            return {'resumed':True}
        async with self.lock:
            handle = data.get('handle')
            if action=='cycles':
                return dict(progress=self.ledger.progress(),found=self.ledger.found())
            if action=='history':
                return {'events':self.ledger.history()}
            if self.read_blocked():
                raise Problem(self.read_blocked())
            if self.managed and action in ('start','discovery-start','react','review','series'):
                raise Problem('На этом Mac включён режим поиска без реакций и просмотров историй.')
            if not isinstance(handle, str) or handle not in self.clients or handle in self.paused:
                raise Problem('Этот рабочий профиль не подключён или приостановлен.')
            uid, client = self.clients[handle]
            try:
                me = await client.get_me()
                if not me or me.id != uid or (me.username or '').lower() != handle:
                    raise Problem('Имя или владелец аккаунта изменились. Подключите его заново.')
                if action=='research-start':
                    self.discovery.put('research',handle)
                    return {'started':True}
                if action=='discovery-start':
                    if data.get('confirmed') is not True:
                        raise Problem('Подтвердите запуск поиска.')
                    self.discovery.put('sender',handle)
                    self.discovery.status='Ожидает проверки в течение пяти минут'
                    return {'started':True}
                if action=='people':
                    q=data.get('query')
                    if not isinstance(q,str) or not 3<=len(q.strip())<=60:
                        raise Problem('Укажите от 3 до 60 символов.')
                    result=await client(functions.contacts.SearchRequest(q=q.strip(),limit=15))
                    ids={u.user_id for u in result.results if isinstance(u,types.PeerUser)}
                    return {'items':[dict(name=username(u),title=' '.join(filter(None,[u.first_name,u.last_name]))[:100] or username(u))
                          for u in result.users if isinstance(u,types.User) and u.id in ids and u.id!=uid
                          and username(u) and not (u.scam or u.bot or u.deleted or u.fake or u.restricted)][:15]}
                if action=='search':
                    q=data.get('query')
                    if not isinstance(q,str): raise Problem('Укажите тему поиска.')
                    key=(uid,q.strip().casefold())
                    self.cache={k:v for k,v in self.cache.items() if v[0]>time.monotonic()}
                    if key not in self.cache:
                        items=await search_public(client,q,CHANNEL)
                        self.cache[key]=(time.monotonic()+900,items)
                    return {'items':self.cache[key][1]}
                if action=='match':
                    return {'names':await match_contacts(client,data.get('numbers'))}
                if action=='start':
                    owner,names=data.get('owner'),data.get('names')
                    if (owner not in ('anton','valeria','business','expert','specialist','found') or data.get('confirmed') is not True
                        or not isinstance(names,list) or not names or len(names)>10000
                        or any(not isinstance(n,str) or not re.fullmatch(NAME,n)
                               or n==CHANNEL or n in self.clients for n in names)
                        or data.get('fallback') not in (None,*EMOJI)):
                        raise Problem('Сверьте владельца списка, контакты и подтверждение.')
                    if owner in self.jobs:
                        raise Problem('Сначала остановите действующее расписание.')
                    if owner=='found' and not set(names).issubset(self.ledger.found()):
                        raise Problem('Проверьте список найденных авторов.')
                    progress=self.ledger.progress()
                    now=time.time()
                    active={n for j in self.jobs.values() for n in j['authors']}
                    authors={n:max(now,progress.get(n,{}).get('due',0)) for n in names
                             if n not in active and progress.get(n,{}).get('visits',0)<VISITS}
                    if not authors:
                        raise Problem('Все выбранные контакты уже в расписании или завершили цикл.')
                    target=POOL if data.get('pool') is True else handle
                    self.jobs[owner]=dict(handle=target,authors=authors,
                                          fallback=data.get('fallback'),status='Ожидает проверки')
                    self.persist(owner)
                    log(f'Запущено расписание {owner}: {len(authors)} чел. на '+('все аккаунты' if target==POOL else '@'+target))
                    other=0 if target==POOL else sum(1 for n in authors if self.assign.get(n,target)!=target)
                    return {'started':True,'otherAccount':other} if other else {'started':True}
                if action=='series':
                    author,anchor=parse_story(data.get('url'))
                    person=await self.person(client,author,uid)
                    items,read=await active_stories(client,person,self.ledger,self.sent)
                    return dict(peer=str(person.id),stories=[dict(id=i.id,read=i.id<=read,
                                emoji=suggestion(i.caption)) for i in items])
                if action == 'apply':
                    return await self.apply(client, data, uid)
                if action == 'count':
                    response = await client(functions.channels.GetFullChannelRequest(await self.channel(client,uid)))
                    n = response.full_chat.participants_count
                    if n is None:
                        raise Problem('Число подписчиков недоступно.')
                    return {'total': n}
                if action in ('review','react'):
                    return await self.story(client, data, action, uid)
                raise Problem('Неизвестная операция.')
            except (errors.FloodWaitError, errors.PeerFloodError) as exc:
                self.read_limit(handle,exc,'Запрос из панели')
                raise Problem(self.read_blocked() or 'Профиль приостановлен. Проверьте подключение.')

    def limit(self,handle,exc):
        """Ограничение Telegram. Короткое (до 5 минут) выдерживаем в 10 раз дольше и продолжаем сами;
        долгое и PeerFlood — пауза до решения владельца."""
        secs=getattr(exc,'seconds',0) or 0
        if isinstance(exc,errors.FloodWaitError) and 0<secs<=SHORT_FLOOD:
            self.hold(handle,max(SHORT_HOLD,secs*10),f'Telegram попросил паузу {secs} с — продолжу сам')
            return
        self.pause(handle,f'Ограничение Telegram {type(exc).__name__} {secs or ""}'.strip())

    def pause(self,handle,reason='Проверьте журнал'):
        self.paused.add(handle)
        self.link_status[handle]='Аккаунт приостановлен. Проверьте журнал.'
        with self.ledger.db:
            self.ledger.db.execute('INSERT OR IGNORE INTO account_pauses VALUES(?,?,?)',
                                   (handle,reason,int(time.time())))
        log(f'@{handle}: ПАУЗА — {reason}. Расписания сохранены, возобновление — действие resume.')
        if self.discovery.get('research')==handle:
            self.discovery.put('research','')
        if self.discovery.get('sender')==handle:
            self.discovery.put('sender','')
            self.discovery.status='Аккаунт приостановлен'
        # Расписание конкретного аккаунта снимается; общее (POOL) остаётся — его люди
        # у этого аккаунта ждут, к другим аккаунтам они не переходят.
        self.jobs={k:j for k,j in self.jobs.items() if j['handle']!=handle}

    async def person(self,client,author,uid):
        # Resolve a username once per account, then reuse the saved id (no ResolveUsername on every visit).
        db=self.ledger.db
        db.execute('CREATE TABLE IF NOT EXISTS user_peers(author TEXT, owner INTEGER, id INTEGER, hash INTEGER, PRIMARY KEY(author,owner))')
        row=db.execute('SELECT id,hash FROM user_peers WHERE author=? AND owner=?',(author,uid)).fetchone()
        person=None
        if row:
            try:
                person=await client.get_entity(types.InputPeerUser(row[0],row[1]))
            except (ValueError,TypeError,errors.UserIdInvalidError,errors.PeerIdInvalidError):
                person=None
            if person is not None and username(person)!=author:
                person=None
            if person is None:
                with db:
                    db.execute('DELETE FROM user_peers WHERE author=? AND owner=?',(author,uid))
        if person is None:
            if self.resolves_left(uid)<=0:
                raise NoResolve('Лимит поиска новых людей на сегодня исчерпан')
            self.spend_resolve(uid)   # Telegram считает и неудачные поиски
            try:
                person=await client.get_entity('@'+author)
            except errors.FloodWaitError as exc:
                self.spend_resolve(uid,blocked=int(time.time())+exc.seconds+300)
                log(f'Поиск по @имени ограничен Telegram на {exc.seconds} с (аккаунт {uid}). '
                    'Реакции найденным людям продолжаются, новые ждут.')
                raise NoResolve('Поиск новых людей временно ограничен Telegram') from exc
            except (ValueError,errors.UsernameInvalidError,errors.UsernameNotOccupiedError) as exc:
                raise Missing('Такого @имени больше нет') from exc
            if isinstance(person,types.User) and username(person)==author and person.access_hash is not None:
                with db:
                    db.execute('INSERT OR REPLACE INTO user_peers VALUES(?,?,?,?)',(author,uid,person.id,person.access_hash))
        if (not isinstance(person,types.User) or person.bot or person.deleted or person.id==uid
                or username(person)!=author or author==CHANNEL):
            raise Problem('Подходит только личная история другого пользователя.')
        return person

    async def deliver(self,client,handle,author,person,sid,emoji,origin,first=False):
        if self.ledger.blocked(person.id,sid) or (person.id,sid) in self.sent:
            raise Problem('Эта история уже обработана.')
        row=self.ledger.begin(handle,author,person.id,sid,emoji,origin)
        self.sent.add((person.id,sid))
        try:
            await client(functions.stories.SendReactionRequest(person,sid,types.ReactionEmoji(emoji)))
        except (errors.FloodWaitError,errors.PeerFloodError):
            self.ledger.finish(row,'error','Ограничение Telegram')
            raise
        except errors.RPCError as exc:
            self.ledger.finish(row,'error','Telegram отклонил реакцию')
            raise Problem('Telegram отклонил реакцию.') from exc
        if first:
            step,due=self.ledger.confirm_visit(person.id,row)
            return dict(sent=True,step=step,due=due)
        self.ledger.finish(row,'sent')
        return {'sent':True}

    def update_due(self,author,due):
        for owner,job in list(self.jobs.items()):
            if author not in job['authors']:
                continue
            if due:
                job['authors'][author]=due
            else:
                job['authors'].pop(author)
                if not job['authors']:
                    self.jobs.pop(owner)
                self.persist(owner)

    def choose(self,handle,now):
        load=self.load()
        uid=self.clients[handle][0] if handle in self.clients else None
        known=None if uid is None or self.resolves_left(uid,handle)>0 else self.known(uid)
        choices=[]
        for job in self.jobs.values():
            pool=self.pool(job)
            if handle not in pool:
                continue
            # Новых людей берёт наименее загруженный из готовых аккаунтов этого расписания.
            # Вес учитывает скорость: аккаунт на прогреве получает вдвое меньше новых людей.
            weight=lambda h:load.get(h,0)*self.pace(h)/PACE
            ready=[h for h in pool if self.ready(h)]
            lightest=min((weight(h) for h in ready),default=0)
            for n,t in job['authors'].items():
                owner=self.assign.get(n)
                if known is not None and n not in known:
                    continue
                if t<=now and (owner==handle or (owner is None and weight(handle)<=lightest)):
                    choices.append((job,n))
        # У кого пакетная проверка нашла свежую историю — первыми, по порядку находки (история живёт сутки).
        hot=[c for c in choices if self.hot.get(c[1],0)>now-20*3600]
        if hot:
            return min(hot,key=lambda c:self.hot[c[1]])
        return random.choice(choices) if choices else (None,None)

    async def tick(self,handle):
        async with self.lock:
            now=time.time()
            if not self.ready(handle):
                return
            job,author=self.choose(handle,now)
            if job is None: return
            self.hot.pop(author,None)
            uid,client=self.clients[handle]
            if not client.is_connected():
                job['authors'][author]=now+60
                self.hold(handle,60,'Нет связи с Telegram. Переподключаюсь.')
                return
            job['authors'][author]=now+6*3600
            step=0
            sending=False
            try:
                me=await client.get_me()
                if not me:
                    await self.lost(handle,client)
                    return
                if me.id!=uid or username(me)!=handle:
                    self.pause(handle,'Имя или владелец аккаунта изменились')
                    return
                person=await self.person(client,author,uid)
                if author not in self.assign:
                    self.bind(author,handle)
                try:
                    self.ledger.bind_author(author,person.id)
                except Problem:
                    self.update_due(author,0)
                    return
                if self.ledger.step(person.id)>=VISITS:
                    self.update_due(author,0)
                    return
                due=self.ledger.due(person.id)
                if due>now:
                    self.update_due(author,due)
                    job['status']='@'+author+' · пауза между визитами'
                    return
                items,_=await active_stories(client,person,self.ledger,self.sent)
                self.scan_check(person.id,bool(items))
                if author not in job['authors'] or not any(j is job for j in self.jobs.values()):
                    return
                items.sort(key=lambda i:i.id,reverse=True)
                count=skipped=0
                for item in items:
                    if count>=PER_VISIT:break
                    if author not in job['authors'] or not any(j is job for j in self.jobs.values()):return
                    if item.expire_date<=datetime.now(timezone.utc):continue
                    emoji=suggestion(item.caption,job['fallback'])
                    if not emoji:
                        if not self.ledger.db.execute(
                            "SELECT 1 FROM reactions WHERE peer=? AND story=? AND status='review' AND handle=?",
                            (person.id,item.id,handle)).fetchone():
                            row=self.ledger.begin(handle,author,person.id,item.id,'','schedule')
                            self.ledger.finish(row,'review','Проверьте сюжет вручную')
                        skipped+=1
                        continue
                    try:
                        sending=True
                        result=await self.deliver(client,handle,author,person,item.id,emoji,'schedule',first=count==0)
                        sending=False
                        if not count:
                            step=result['step']
                            if result['due']:
                                self.update_due(author,result['due'])
                    except Problem:
                        job['status']='@'+author+' · серия остановлена, проверьте журнал'
                        return
                    count+=1
                if not count:
                    self.ledger.wait_for_story(person.id)
                    due=now+self.story_wait(handle,person.id,now)   # пакетная проверка позовёт раньше, если история появится
                    self.update_due(author,due)
                    job['status']=f'@{author} · ждём новую историю · проверить вручную {skipped}'
                    return
                job['status']=f'@{author} · визит {step} · отправлено {count} · проверить {skipped}'
            except (errors.FloodWaitError,errors.PeerFloodError) as exc:
                self.limit(handle,exc)
            except Missing:
                log(f'@{author}: такого @имени больше нет — убран из расписания')
                self.update_due(author,0)
            except NoResolve as exc:
                if author in job['authors']:
                    job['authors'][author]=time.time()+3600
                job['status']=f'{exc} · новые люди ждут, найденные продолжают'
            except (ValueError,Problem):
                job['status']='@'+author+' · проверьте автора или историю'
            except NET_ERRORS:
                # Неясная отправка уже записана как 'unknown' и повторно не отправляется,
                # поэтому достаточно короткой паузы без остановки расписаний.
                if author in job['authors']:
                    job['authors'][author]=time.time()+300
                job['status']='Нет связи. Проверим через пять минут.'
                self.hold(handle,120,'Обрыв связи'+(' во время отправки' if sending else ''))
            except Exception:
                log('Непредвиденная ошибка при визите @'+author+':\n'+traceback.format_exc())
                if author in job['authors']:
                    job['authors'][author]=time.time()+1800
                self.oddities=[t for t in self.oddities if t>time.time()-3600]+[time.time()]
                if len(self.oddities)>=3:
                    self.oddities=[]
                    self.hold(handle,ODD_HOLD,'Три непредвиденные ошибки за час. Продолжу через 2 часа')
                else:
                    self.hold(handle,600,'Непредвиденная ошибка. Повтор через 10 минут.')
            finally:
                if step==VISITS:
                    self.update_due(author,0)

    async def worker(self):
        while True:
            await asyncio.sleep(10)
            handles=[h for h in self.clients if self.ready(h) and self.next_tick.get(h,0)<=time.monotonic()]
            random.shuffle(handles)
            for h in handles:
                self.next_tick[h]=time.monotonic()+self.pace(h)
                try:
                    await asyncio.wait_for(self.tick(h),45)
                except asyncio.TimeoutError:
                    self.hold(h,120,'Telegram не ответил за 45 секунд')

    async def apply(self, client, data, uid=None):
        name, about = data.get('name'), data.get('text')
        if data.get('confirmed') is not True:
            raise Problem('Оформление требует подтверждения.')
        if not isinstance(name,str) or not name.strip() or len(name)>64 or not isinstance(about,str):
            raise Problem('Проверьте имя и описание.')
        invite = data.get('invite','')
        if invite:
            if not isinstance(invite,str) or not re.fullmatch(r'https://t\.me/\+[A-Za-z0-9_-]{8,40}',invite):
                raise Problem('Используйте дополнительную ссылку от администратора канала.')
            target = await self.channel(client,uid)
            info = await client(functions.messages.CheckChatInviteRequest(invite.split('+')[1]))
            chat = getattr(info,'chat',None)
            if not isinstance(chat,types.Channel) or chat.id != target.id or not chat.broadcast:
                raise Problem('Адрес канала не подтверждён. Уберите ссылку или проверьте её после подписки рабочего профиля.')
        bio = about.strip()+'\n'+(invite or '@'+CHANNEL)
        if not about.strip() or len(bio.encode('utf-16-le'))//2 > 70 or re.search(r'[@\n\r]|https?://|t\.me/', about, re.I):
            raise Problem('Введите короткое описание без ссылок и переносов.')
        photo = photo_bytes(data.get('photo'))
        await client(functions.account.UpdateProfileRequest(first_name=name.strip(), last_name='', about=bio))
        if photo:
            try:
                uploaded = await client.upload_file(photo, file_name='avatar.jpg')
                await client(functions.photos.UploadProfilePhotoRequest(file=uploaded))
            except (errors.FloodWaitError, errors.PeerFloodError):
                self.pause(data['handle'])
                raise Problem('Текст сохранён. Telegram ограничил загрузку фото. Профиль приостановлен.')
            except Exception:
                raise Problem('Текст сохранён. Загрузку фото подтвердить не удалось, проверьте Telegram.')
        return {'applied':True}

    async def story(self, client, data, action, uid):
        handle, sid = parse_story(data.get('url'))
        emoji = data.get('emoji')
        if emoji not in ('❤️','🔥','👏','👍') or handle in (CHANNEL, data['handle']):
            raise Problem('Проверьте автора и реакцию.')
        now = time.monotonic()
        self.tickets = {k:v for k,v in self.tickets.items() if v[0] > now}
        ticket = None
        if action == 'react':
            ticket = self.tickets.pop(str(data.get('ticket')), None)
            if not ticket or ticket[1:5] != (uid,handle,sid,emoji):
                raise Problem('Сначала подтвердите выбранную историю и реакцию заново.')
        person=await self.person(client,handle,uid)
        if data.get('peer') and data['peer']!=str(person.id):
            raise Problem('Автор изменился. Проверьте ссылку.')
        key = (person.id,sid)
        if key in self.sent or self.ledger.blocked(*key) or (ticket and ticket[5] != person.id):
            raise Problem('Автор изменился или история уже обработана.')
        found = await client(functions.stories.GetStoriesByIDRequest(person,[sid]))
        item = next((s for s in found.stories if isinstance(s, types.StoryItem) and s.id == sid),None)
        if not item or not item.public or item.expire_date <= datetime.now(timezone.utc) or item.sent_reaction:
            raise Problem('История закрыта, истекла или реакция уже поставлена.')
        if action == 'review':
            token = secrets.token_urlsafe(24)
            self.tickets[token] = (now+120,uid,handle,sid,emoji,person.id)
            return {'ticket':token,'peer':str(person.id)}
        return await self.deliver(client,data['handle'],handle,person,sid,emoji,'panel')


class LocalHandler(BaseHTTPRequestHandler):
    timeout=12
    def log_message(self, *args):
        pass

    def reply(self,code,body,kind='application/json'):
        self.send_response(code)
        self.send_header('Content-Type',kind+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src data: blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body.encode('utf-8'))

    def do_GET(self):
        if self.path != '/' or self.headers.get('Host') not in PANEL_HOSTS:
            return self.reply(404,'{}')
        page = Path(__file__).with_name('index.html').read_text('utf-8')
        self.reply(200,page.replace('__LOCAL_KEY__',self.server.token),'text/html')

    def do_POST(self):
        if (not valid_origin(self.headers.get('Host'),self.headers.get('Origin'),PORT)
                or self.headers.get('X-TSM') != self.server.token
                or self.headers.get_content_type() != 'application/json'):
            return self.reply(403,'{}')
        try:
            n=int(self.headers.get('Content-Length',0))
            if not 0 < n <= 600000:
                raise Problem('Запрос слишком большой.')
            data=json.loads(self.rfile.read(n))
            if not isinstance(data,dict):
                raise Problem('Ошибка формата.')
            job=self.server.gateway.run(self.path[1:],data)
            result=asyncio.run_coroutine_threadsafe(asyncio.wait_for(job,35),self.server.loop).result(40)
            return self.reply(200,json.dumps(result))
        except Problem as ex:
            message=str(ex)
        except Exception:
            message='Нет подтверждения от Telegram. Проверьте сеть и результат в приложении перед повтором.'
        self.reply(400,json.dumps({'error':message}))


def read_credentials():
    print('Ввод скрыт. Вставляйте каждое значение один раз, затем нажимайте Enter.')
    while True:
        raw=getpass.getpass('App api_id с my.telegram.org (только цифры) ').strip()
        # Telegram передаёт api_id как положительное 32-битное знаковое число.
        if re.fullmatch(r'[0-9]{1,10}',raw) and 0 < int(raw) <= 2147483647:
            api_id=int(raw)
            break
        half=len(raw)//2
        if raw and raw[:half]==raw[half:]:
            print('Похоже, api_id вставлен дважды. Скопируйте App api_id и вставьте один раз.')
        else:
            print('Проверьте App api_id. Нужен номер приложения из верхней строки Credentials.')
    while True:
        key=getpass.getpass('App api_hash с my.telegram.org (скрыт) ').strip()
        if re.fullmatch(r'[a-fA-F0-9]{32}',key):
            return api_id,key
        print('Проверьте App api_hash. Скопируйте все 32 символа второй кнопкой Copy и вставьте один раз.')


def make_client(session,api_id,api_hash):
    return TelegramClient(session,api_id,api_hash,device_model='TSM local pilot',
                          flood_sleep_threshold=0,request_retries=0,connection_retries=5,retry_delay=5,
                          auto_reconnect=True)

async def login(gateway, api_id, api_hash, fixed_handle=None, session=None):
    username=fixed_handle or input('Имя специального рабочего аккаунта @').strip().lstrip('@').lower()
    if not re.fullmatch(NAME,username) or username in gateway.clients or username==CHANNEL:
        print('Укажите уникальное имя рабочего пользователя Telegram.')
        return
    if not fixed_handle and input('Подтвердите, что это выделенный рабочий аккаунт без прав на канал (да/нет) ').strip().lower()!='да':
        return
    client=make_client(session(username) if session else MemorySession(),api_id,api_hash)
    try:
        phone=getpass.getpass('Номер рабочего аккаунта с кодом страны (скрыт) ')
        await client.connect()
        await client.send_code_request(phone)
        try:
            await client.sign_in(phone,code=getpass.getpass('Код Telegram (скрыт) ').strip())
        except errors.SessionPasswordNeededError:
            await client.sign_in(password=getpass.getpass('Пароль двухэтапной проверки (скрыт) '))
        me=await client.get_me()
        if not me or me.bot or (me.username or '').lower()!=username:
            raise Problem('Имя не совпало. Аккаунт не добавлен.')
        try:
            target=await gateway.channel(client,me.id)
        except errors.FloodWaitError as exc:
            raise Problem(f'Telegram ограничил поиск по имени ещё на {exc.seconds//3600} ч {exc.seconds%3600//60} мин. '
                          'Сохранённого номера канала для этого аккаунта нет — войдите позже.') from exc
        if not isinstance(target,types.Channel) or not target.broadcast or target.creator or target.admin_rights:
            raise Problem('Нужен аккаунт без прав владельца или администратора канала.')
        gateway.clients[username]=(me.id, client)
        gateway.mark_login(username)
        print('Подключён @'+username)
        if await gateway.check_sessions(username)=='conflict':
            print('Внимание: программа уже работает с этого аккаунта на другом устройстве. Остановите её там.')
    finally:
        if username not in gateway.clients:
            await logout(client)
            if session:
                session_file(username).unlink(missing_ok=True)


async def logout(client):
    try:
        if client.is_connected() and await client.is_user_authorized():
            if not await asyncio.wait_for(client.log_out(),10):
                print('Проверьте сеанс TSM local pilot в разделе «Устройства» Telegram.')
    except Exception:
        print('Не удалось подтвердить выход. Проверьте раздел «Устройства» Telegram.')
    finally:
        await client.disconnect()


async def serve(g,server,stop=None):
    server.gateway=g
    server.loop=asyncio.get_running_loop()
    server.token=secrets.token_urlsafe(32)
    import threading
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    loops=[('network',g.maintain_links,()),('research',g.pipeline.loop,(g,))]
    if not g.managed:
        loops.extend([('worker',g.worker,()),('discovery',g.discovery.loop,(g,CHANNEL)),('warm',g.warm.loop,()),
                      ('subscribers',g.subscribers_loop,()),('stories',g.scan_loop,()),
                      ('sessions',g.sessions_loop,()),('hide',g.hide_loop,()),
                      ('chats',g.chats.loop,())])
    for handle in g.clients:
        g.register(handle)
    g.restore_jobs()
    tasks=[asyncio.create_task(g.supervise(name,run,*args)) for name,run,args in loops]
    if sys.platform=='darwin' and (g.clients or g.managed):
        try:
            subprocess.Popen(['/usr/bin/caffeinate','-s','-w',str(os.getpid())],
                             stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        except OSError:
            print('Не удалось включить защиту от сна при питании от сети.')
    url=f'http://127.0.0.1:{PORT}/'
    try:
        if stop is None:
            print('Панель',url)
            webbrowser.open(url)
            await asyncio.get_running_loop().run_in_executor(None,input,'Для выхода из всех подключённых аккаунтов и остановки нажмите Enter.\n')
        else:
            await stop.wait()
    finally:
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        await asyncio.to_thread(server.shutdown)

async def main():
    g=Gateway(Ledger.personal())
    try:
        with ThreadingHTTPServer(('127.0.0.1',PORT),LocalHandler) as server:
            print('При открытии без входа работают оформление, журнал и расчёт. Данные входа в панели не запрашиваются.')
            if input('Подключить готовые рабочие аккаунты Telegram? [да/нет] ').strip().lower()=='да':
                api_id,api_hash=read_credentials()
                while True:
                    try:
                        await login(g,api_id,api_hash)
                    except Problem as err:
                        print(err)
                    except errors.ApiIdInvalidError:
                        print('Telegram отклонил параметры приложения. Скопируйте оба значения из одного приложения.')
                        api_id,api_hash=read_credentials()
                        continue
                    except (errors.FloodWaitError,errors.PeerFloodError) as exc:
                        print(f'Telegram запросил паузу {getattr(exc,"seconds","?")} с ({type(exc).__name__}). Вход остановлен.')
                        break
                    except Exception:
                        print('Не удалось войти. Проверьте доступность Telegram и данные входа.')
                    if input('Подключить ещё один рабочий аккаунт? [да/нет] ').strip().lower()!='да':
                        break
            config=Path(__file__).with_name('discovery.local.json')
            if config.exists() and not g.discovery.get('initialized'):
                sender=json.loads(config.read_text('utf-8')).get('handle')
                if sender in g.clients:
                    g.discovery.put('sender',sender)
                    g.discovery.put('initialized',1)
            if g.discovery.get('sender') in g.clients:
                print('Поиск публичных приглашений и отправка сердечек по просьбе авторов включены. Остановка в разделе «Аудитория».')
            if not g.discovery.get('research_initialized') and config.exists():
                sender=json.loads(config.read_text('utf-8')).get('handle')
                if sender in g.clients and sender==g.discovery.get('sender'):
                    g.discovery.put('research',sender)
                    g.discovery.put('research_initialized',1)
            await serve(g,server)
    finally:
        await asyncio.gather(*(logout(c) for _,c in g.clients.values()))


# ---------- Работа на сервере: вход один раз, сеанс в файле, служба без Терминала ----------

def session_file(handle):
    return data_dir()/'sessions'/(handle+'.session')


def file_session(handle):
    folder=data_dir()/'sessions'
    folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    return str(folder/handle)   # Telethon добавит .session


def load_env():
    path=data_dir()/'telegram.env'
    if not path.exists():
        return None
    values=dict(line.split('=',1) for line in path.read_text('utf-8').split() if '=' in line)
    try:
        return int(values['API_ID']),values['API_HASH']
    except (KeyError,ValueError):
        return None


def save_env(api_id,api_hash):
    path=data_dir()/'telegram.env'
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(fd,'w') as f:
        f.write(f'API_ID={api_id}\nAPI_HASH={api_hash}\n')


async def cmd_login():
    """Интерактивный вход рабочего аккаунта. Сеанс сохраняется в файл, выхода в конце нет."""
    os.umask(0o077)
    creds=load_env()
    if creds is None:
        creds=read_credentials()
        save_env(*creds)
        print('Данные приложения сохранены в', data_dir()/'telegram.env')
    g=Gateway(Ledger.personal())
    try:
        await login(g,*creds,session=file_session)
    except Problem as err:
        print(err)
    except errors.ApiIdInvalidError:
        (data_dir()/'telegram.env').unlink(missing_ok=True)
        print('Telegram отклонил api_id/api_hash. Запустите login заново и введите их ещё раз.')
    except (errors.FloodWaitError,errors.PeerFloodError):
        print('Telegram запросил паузу. Вход остановлен, попробуйте позже.')
    for handle,(_,client) in g.clients.items():
        await client.disconnect()
        os.chmod(session_file(handle),0o600)
        print(f'Сеанс @{handle} сохранён. Теперь перезапустите службу: systemctl restart vzriv-gateway')


async def cmd_logout(handle):
    creds=load_env()
    path=session_file(handle)
    if creds is None or not path.exists():
        print('Сеанс не найден.')
        return
    client=make_client(file_session(handle),*creds)
    try:
        await client.connect()
    except NET_ERRORS:
        print('Нет связи с Telegram. Сеанс не удалён.')
        return
    await logout(client)
    path.unlink(missing_ok=True)
    print(f'Выход @{handle} выполнен, сеанс удалён.')


async def connect_saved(g,creds):
    for path in sorted((data_dir()/'sessions').glob('*.session')):
        handle=path.stem
        client=make_client(file_session(handle),*creds)
        for attempt in range(3):
            try:
                await asyncio.wait_for(client.connect(),30)
                if not await client.is_user_authorized():
                    log(f'@{handle}: сеанс недействителен. Нужен login.')
                    await client.disconnect()
                    break
                me=await client.get_me()
                if not me or username(me)!=handle:
                    log(f'@{handle}: имя аккаунта изменилось ({username(me) if me else "?"}). Нужен login.')
                    await client.disconnect()
                    break
                g.clients[handle]=(me.id,client)
                log(f'Подключён @{handle}')
                break
            except NET_ERRORS as exc:
                log(f'@{handle}: нет связи ({type(exc).__name__}), попытка {attempt+1} из 3')
                await asyncio.sleep(10*(attempt+1))
            except (errors.UnauthorizedError,errors.AuthKeyNotFound,errors.AuthKeyDuplicatedError):
                log(f'@{handle}: сеанс недействителен. Нужен login.')
                break


async def cmd_serve():
    """Служба: без вопросов в Терминале, без выхода из аккаунтов при остановке."""
    creds=load_env()
    g=Gateway(Ledger.personal())
    if creds:
        await connect_saved(g,creds)
    has_sessions=any((data_dir()/'sessions').glob('*.session'))
    if has_sessions and not g.clients:
        log('Ни один сохранённый аккаунт не подключился. Служба перезапустится и попробует снова.')
        sys.exit(1)
    if not g.clients:
        log('Нет подключённых аккаунтов. Выполните: gateway.py login')
    stop=asyncio.Event()
    loop=asyncio.get_running_loop()
    for sig in (signal.SIGTERM,signal.SIGINT):
        loop.add_signal_handler(sig,stop.set)
    try:
        with ThreadingHTTPServer(('127.0.0.1',PORT),LocalHandler) as server:
            log(f'Панель на 127.0.0.1:{PORT}, адреса: {", ".join(sorted(PANEL_HOSTS))}')
            await serve(g,server,stop)
    finally:
        for _,client in g.clients.values():
            await client.disconnect()
        log('Служба остановлена. Сеансы сохранены.')


def cli():
    args=sys.argv[1:]
    if args[:1]==['login']:
        return asyncio.run(cmd_login())
    if args[:1]==['logout'] and len(args)==2:
        return asyncio.run(cmd_logout(args[1].lstrip('@').lower()))
    if args[:1]==['serve']:
        return asyncio.run(cmd_serve())
    if args:
        print('Команды: login | logout <аккаунт> | serve --headless. Без команды — режим для Mac.')
        sys.exit(2)
    asyncio.run(main())


if __name__=='__main__':
    try: cli()
    except (KeyboardInterrupt,EOFError): print('\nПанель остановлена.')
    except sqlite3.Error: print('Не удалось открыть журнал реакций. Проверьте доступ к домашней папке.')
    except OSError: print('Не удалось запустить панель. Проверьте, не занято ли локальное подключение.')
    except ValueError: print('Проверьте числовой api_id.')
