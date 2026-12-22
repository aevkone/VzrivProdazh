"""Скрипт выгрузки групп на поддельном Telegram."""
import asyncio, builtins, os, sys, tempfile
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import export_contacts as ec
import export_group_members as eg
from telethon import types, functions, errors

OUT = Path(tempfile.mkdtemp())
eg.OUT = ec.OUT = OUT
(OUT / 'telegram-myacc-exclusions-extra.txt').write_text('@extra_guy\n')


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


U = lambda i, n, **k: types.User(id=i, username=n, access_hash=i, **k)
G1 = types.Channel(id=100, title='Маркетинг', photo=types.ChatPhotoEmpty(), date=None, megagroup=True, access_hash=1, participants_count=4)
G2 = types.Channel(id=101, title='Закрытая', photo=types.ChatPhotoEmpty(), date=None, megagroup=True, access_hash=1)
CH = types.Channel(id=102, title='Канал', photo=types.ChatPhotoEmpty(), date=None, broadcast=True, access_hash=1)


class D:
    def __init__(self, e): self.entity = e


class FakeClient:
    logged_out = False
    def __init__(self, *a, **k): pass
    async def connect(self): pass
    async def send_code_request(self, phone): pass
    async def sign_in(self, *a, **k): pass
    async def get_me(self): return U(1, 'myacc')
    async def is_user_authorized(self): return True
    async def log_out(self): FakeClient.logged_out = True; return True
    async def disconnect(self): pass
    async def iter_dialogs(self):
        for e in (CH, G1, U(5, 'friend'), G2):
            yield D(e)
    async def iter_participants(self, g, limit):
        if g is G2:
            raise errors.ChatAdminRequiredError(request=None)
        for u in (U(1, 'myacc'), U(2, 'member_one'), U(3, 'hidden_guy'), U(4, 'some_bot', bot=True), U(6, None), U(7, 'extra_guy'), U(8, 'member_two')):
            yield u
    async def __call__(self, req):
        assert isinstance(req, functions.contacts.GetBlockedRequest)
        return types.contacts.Blocked(blocked=[types.PeerBlocked(peer_id=types.PeerUser(3), date=None)], chats=[], users=[U(3, 'hidden_guy')])


eg.TelegramClient = FakeClient
answers = iter(['myacc', '2,4,1'])
builtins.input = lambda prompt='': next(answers)
secret = iter(['12345', 'a' * 32, '+70000000000', '11111'])
eg.getpass.getpass = ec.getpass.getpass = lambda prompt='': next(secret)
asyncio.run(eg.main())
files = list(OUT.glob('candidates-groups-myacc-*.txt'))
ok(len(files) == 1 and oct(files[0].stat().st_mode)[-3:] == '600', 'файл создан, права только для владельца')
text = files[0].read_text()
ok(text == '@member_one — Маркетинг\n@member_two — Маркетинг\n', f'только нужные участники: {text!r}')
ok(FakeClient.logged_out, 'выход из аккаунта выполнен')
print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')
