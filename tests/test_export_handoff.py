"""export_contacts: готовый список и передача в программу."""
import asyncio, builtins, os, sys, tempfile, sqlite3
from pathlib import Path

DATA = Path(tempfile.mkdtemp()); OUT = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(DATA)
sqlite3.connect(DATA / 'activity.sqlite3').close()
sys.path.insert(0, sys.argv[1])
import export_contacts as ec
from telethon import types, functions
ec.OUT = OUT
(OUT / 'telegram-myacc-exclusions-extra.txt').write_text('@extra_guy\n')


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


U = lambda i, n, **k: types.User(id=i, username=n, access_hash=i, first_name='x', **k)


class D:
    def __init__(self, e): self.entity, self.is_user, self.date = e, isinstance(e, types.User), None


class FakeClient:
    def __init__(self, *a, **k): pass
    async def connect(self): pass
    async def send_code_request(self, p): pass
    async def sign_in(self, *a, **k): pass
    async def get_me(self): return U(1, 'myacc')
    async def is_user_authorized(self): return True
    async def log_out(self): return True
    async def disconnect(self): pass
    async def iter_dialogs(self):
        for u in (U(2, 'chat_friend'), U(3, 'hidden_guy'), U(4, 'extra_guy'), U(5, 'some_bot', bot=True)):
            yield D(u)
    async def __call__(self, req):
        if isinstance(req, functions.contacts.GetBlockedRequest):
            return types.contacts.Blocked(blocked=[types.PeerBlocked(peer_id=types.PeerUser(3), date=None)], chats=[], users=[U(3, 'hidden_guy')])
        if isinstance(req, functions.contacts.GetContactsRequest):
            return types.contacts.Contacts(contacts=[], saved_count=0, users=[U(6, 'book_only'), U(2, 'chat_friend')])
        raise AssertionError(req)


ec.TelegramClient = FakeClient
answers = iter(['myacc', 'да'])
builtins.input = lambda p='': next(answers)
secret = iter(['12345', 'a' * 32, '+70000000000', '11111'])
ec.getpass.getpass = lambda p='': next(secret)
asyncio.run(ec.main())
ready = list(OUT.glob('telegram-myacc-ready-*.txt'))
ok(len(ready) == 1 and ready[0].read_text() == '@chat_friend\n@book_only\n', f'готовый список без скрытых, доп. исключений и ботов: {ready[0].read_text()!r}')
inbox = list((DATA / 'incoming').glob('anton-*.txt'))
ok(len(inbox) == 1 and inbox[0].read_text() == ready[0].read_text() and oct(inbox[0].stat().st_mode)[-3:] == '600',
   'список передан в incoming программы, права 600')
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
