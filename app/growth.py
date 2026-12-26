"""Local reaction ledger and read-only Telegram discovery. No session or media on disk."""
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import sqlite3
import time

from telethon import functions, types

NAME = r'[a-z][a-z0-9_]{3,30}[a-z0-9]'
EMOJI = ('❤️','🔥','👏','👍')


GAPS=(1,2,5,5,5)   # первые шесть визитов: перерывы в днях
KEEP_GAP=2         # дальше — визит раз в 2 дня, пока человек выкладывает истории (визит = поставленная реакция)
RECHECK=30*60
VISITS=10**6       # предела визитов нет: тех, кто выкладывает истории, не отпускаем


def gap(step):
    """Перерыв в днях после визита номер step."""
    return GAPS[step-1] if step<=len(GAPS) else KEEP_GAP


class Problem(Exception):
    pass


def data_dir():
    """Папка данных: VZRIV_DATA на сервере, ~/.tsm-telegram-growth на Mac."""
    return Path(os.environ.get('VZRIV_DATA') or Path.home()/'.tsm-telegram-growth')


class Ledger:
    def __init__(self, path=':memory:'):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS reactions(
          id INTEGER PRIMARY KEY, ts INTEGER, handle TEXT, author TEXT, peer INTEGER,
          story INTEGER, emoji TEXT, status TEXT, detail TEXT, origin TEXT);
        CREATE INDEX IF NOT EXISTS seen ON reactions(peer,story,status);
        CREATE TABLE IF NOT EXISTS identities(author TEXT PRIMARY KEY, peer INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS waiting(peer INTEGER PRIMARY KEY, checked INTEGER);
        CREATE TABLE IF NOT EXISTS visits(peer INTEGER, step INTEGER, ts INTEGER, PRIMARY KEY(peer,step));
        CREATE TABLE IF NOT EXISTS schedule(
          peer INTEGER PRIMARY KEY, due INTEGER, last INTEGER);
        """)

    @classmethod
    def personal(cls):
        folder = data_dir()
        folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        return cls(folder/'activity.sqlite3')

    def history(self):
        return [dict(row) for row in self.db.execute(
            "SELECT id,ts,handle,author,story,emoji,status,detail,origin FROM reactions ORDER BY id DESC")]

    def blocked(self, peer, sid):
        return self.db.execute("""SELECT 1 FROM reactions WHERE peer=? AND story=?
            AND status IN ('sent','unknown') LIMIT 1""",(peer,sid)).fetchone() is not None

    def begin(self, handle, author, peer, sid, emoji, origin):
        # A crash during send leaves an uncertain record, never a successful one.
        with self.db:
            return self.db.execute("""INSERT INTO reactions
                (ts,handle,author,peer,story,emoji,status,detail,origin)
                VALUES(?,?,?,?,?,?,'unknown','Проверьте в Telegram',?)""",
                (int(time.time()),handle,author,peer,sid,emoji,origin)).lastrowid

    def finish(self, row, status, detail=''):
        with self.db:
            self.db.execute('UPDATE reactions SET status=?,detail=? WHERE id=?',(status,detail,row))

    def bind_author(self,author,peer):
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO identities VALUES(?,?)',(author,peer))
            if self.db.execute('SELECT peer FROM identities WHERE author=?',(author,)).fetchone()[0]!=peer:
                raise Problem('У имени сменился владелец. Расписание остановлено для этого имени.')

    def found(self):
        return [r[0] for r in self.db.execute("""SELECT author FROM reactions
            WHERE origin='invite' AND status='sent' GROUP BY author ORDER BY MAX(id) DESC""")]

    def progress(self):
        return {r['author']:dict(visits=r['visits'] or 0,last=r['last'],due=r['due'] or 0,
                                  waiting=bool(r['checked']),sent=r['sent'] or 0)
                for r in self.db.execute("""SELECT author, visits, v.last, due, sent, checked
                FROM identities LEFT JOIN schedule USING(peer) LEFT JOIN waiting USING(peer)
                LEFT JOIN (SELECT peer,MAX(step) visits,MAX(ts) last FROM visits GROUP BY peer) v USING(peer)
                LEFT JOIN (SELECT peer,COUNT(*) sent FROM reactions WHERE status='sent'
                  AND origin='schedule' GROUP BY peer) USING(peer)""")}

    def step(self,peer):
        return self.db.execute('SELECT COALESCE(MAX(step),0) FROM visits WHERE peer=?',(peer,)).fetchone()[0]

    def wait_for_story(self,peer):
        now=int(time.time())
        with self.db:
            # checked — с какого времени ждём историю; повторная проверка его не сдвигает
            self.db.execute('INSERT OR IGNORE INTO waiting VALUES(?,?)',(peer,now))
            self.db.execute('INSERT OR REPLACE INTO schedule VALUES(?,?,?)',(peer,now+RECHECK,now))
        return now+RECHECK

    def confirm_visit(self,peer,row):
        # Record the first confirmed reaction and the new interval in one transaction.
        now=int(time.time())
        with self.db:
            step=self.step(peer)+1
            if step>VISITS or self.due(peer)>now:
                raise Problem('Визит уже выполнен.')
            due=now+gap(step)*86400
            self.db.execute("UPDATE reactions SET status='sent',detail='' WHERE id=?",(row,))
            self.db.execute('DELETE FROM waiting WHERE peer=?',(peer,))
            self.db.execute('INSERT INTO visits VALUES(?,?,?)',(peer,step,now))
            self.db.execute('INSERT OR REPLACE INTO schedule VALUES(?,?,?)',(peer,due,now))
            return step,due

    def quiet_since(self,peer):
        """С какого времени у человека нет историй для нас: последний визит или начало ожидания."""
        row=self.db.execute("""SELECT (SELECT MAX(ts) FROM visits WHERE peer=?),
            (SELECT checked FROM waiting WHERE peer=?)""",(peer,peer)).fetchone()
        return row[0] or row[1] or int(time.time())

    def due(self,peer):
        row=self.db.execute('SELECT due FROM schedule WHERE peer=?',(peer,)).fetchone()
        return row[0] if row else 0

    def postpone(self,peer,seconds):
        now=int(time.time())
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO schedule VALUES(?,?,?)',(peer,now+seconds,now))


def username(user):
    value=(getattr(user,'username',None) or '').lower()
    return value if re.fullmatch(NAME,value) else None


def clean_number(raw):
    return re.sub(r'[^0-9]', '', str(raw))


async def match_contacts(client, numbers):
    if not isinstance(numbers,list) or len(numbers)>10000:
        raise Problem('Проверьте список телефонов.')
    wanted={clean_number(n) for n in numbers if 7<=len(clean_number(n))<=15}
    if not wanted:
        return []
    contacts=await client(functions.contacts.GetContactsRequest(hash=0))
    return sorted({username(u) for u in getattr(contacts,'users',[])
                   if isinstance(u,types.User) and u.contact and not (u.bot or u.deleted or u.is_self)
                   and username(u) and clean_number(u.phone or '') in wanted})


async def search_public(client, query, channel):
    if not isinstance(query,str) or not 3<=len(query.strip())<=60:
        raise Problem('Длина запроса от 3 до 60 символов.')
    result=await client(functions.contacts.SearchRequest(q=query.strip(),limit=30))
    public={p.channel_id for p in result.results if isinstance(p,types.PeerChannel)}
    found={}
    for c in result.chats:
        if not isinstance(c,types.Channel) or c.id not in public or not (c.megagroup or c.broadcast):
            continue
        name=username(c)
        if not name or name==channel or c.scam or c.fake or c.restricted:
            continue
        found[name]=dict(name=name,title=c.title[:140],kind='group' if c.megagroup else 'channel',
                         size=c.participants_count)
    return list(found.values())


# Rules use the caption transiently. Never retain story text, photos or videos.
CAUTION=re.compile(r'смерт|умер|погиб|утрат|траур|прощани|боле|боль|болит|болен|лечени|врач|диагноз|операци|пожар|авари|дтп|трагед|войн|помог|помощ|сбор|соболез|скорб|горе\b|опасн|катастроф|горю|похорон|развод|печал|увол|обман|😢|😭|💔|🙏|🕯|\b(?:не|нет|без)\b')
RULES=[
    (r'побед|поздрав|наград|достиж|успех|чемпион|получил|рекорд|🏆|🥇|🎉','👏'),
    (r'день рождения|семья|семейн|счаст|любим|свадьб|спасибо|благодар|❤️|😍','❤️'),
    (r'запуск|премьер|релиз|новый проект|трениров|концерт|выступ|запуст|🔥|🚀','🔥'),
    (r'совет|урок|инструкц|подборк|показываю|делюсь|как сделать|чек-лист|лайфхак|👍','👍')]


def suggestion(caption, fallback=None):
    text=(caption or '').casefold()
    if CAUTION.search(text):
        return None
    for pattern,emoji in RULES:
        if re.search(pattern,text):
            return emoji
    return fallback if fallback in EMOJI else None


async def active_stories(client,person,ledger,sent):
    result=(await client(functions.stories.GetPeerStoriesRequest(person))).stories
    if not isinstance(result.peer,types.PeerUser) or result.peer.user_id!=person.id:
        raise Problem('Telegram вернул другого автора.')
    now=datetime.now(timezone.utc)
    return [s for s in result.stories if isinstance(s,types.StoryItem) and s.public
            and s.expire_date>now and not s.sent_reaction and (person.id,s.id) not in sent
            and not ledger.blocked(person.id,s.id)], result.max_read_id or 0
