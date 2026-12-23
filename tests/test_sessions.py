"""Модельная проверка безопасности сеанса: второй экземпляр, старые сеансы, отключение Telegram, замедление после входа."""
import asyncio, os, sys, tempfile, time
from datetime import datetime, timezone, timedelta
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ['VZRIV_DATA'] = str(TMP)
sys.path.insert(0, sys.argv[1])
import gateway as gw
from growth import Ledger
from telethon import types, functions, errors


def ok(c, m):
    print(('OK   ' if c else 'FAIL ') + m)
    if not c:
        sys.exit(1)


def auth(h, api_id, active_min, current=False, official=False, platform='Desktop', app='Kzstorozh', country='Finland'):
    now = datetime.now(timezone.utc)
    return types.Authorization(hash=h, device_model='x', platform=platform, system_version='1', api_id=api_id,
                               app_name=app, app_version='1', date_created=now - timedelta(days=1),
                               date_active=now - timedelta(minutes=active_min), ip='0.0.0.0', country=country,
                               region='', current=current, official_app=official)


class Fake:
    api_id = 111

    def __init__(self):
        self.auths = []
        self.reset = []
        self.revoked = False
        self.me = types.User(id=1, username='main_acc', access_hash=1)

    def is_connected(self): return True

    async def get_me(self): return None if self.revoked else self.me

    async def __call__(self, req):
        if isinstance(req, functions.account.GetAuthorizationsRequest):
            if self.revoked:
                raise errors.AuthKeyUnregisteredError(request=None)
            return types.account.Authorizations(authorization_ttl_days=180, authorizations=self.auths)
        if isinstance(req, functions.account.ResetAuthorizationRequest):
            self.reset.append(req.hash); return True
        if isinstance(req, functions.updates.GetStateRequest):
            if self.revoked:
                raise errors.AuthKeyUnregisteredError(request=None)
            return types.updates.State(pts=1, qts=1, date=datetime.now(), seq=1, unread_count=0)
        raise AssertionError(req)


def fresh_gateway(c):
    g = gw.Gateway(Ledger(str(TMP / f'{time.time_ns()}.sqlite3')))
    g.clients = {'main_acc': (1, c)}
    g.register('main_acc')
    with g.ledger.db:
        g.ledger.db.execute('UPDATE accounts SET added=0')
    return g


async def main():
    # 1. Старый сеанс программы (неактивен 5 ч) закрывается, телефон не трогаем, Web — предупреждение.
    c = Fake()
    c.auths = [auth(1, 111, 0, current=True), auth(2, 111, 300), auth(3, 4, 1, official=True, platform='iOS', app='Telegram iOS'),
               auth(4, 2496, 10, official=True, platform='Web', app='Telegram Web', country='Poland')]
    g = fresh_gateway(c)
    r = await g.check_sessions('main_acc')
    ok(r == 'ok' and c.reset == [2] and 'main_acc' not in g.paused, 'старый сеанс программы закрыт, телефон и Web не тронуты')

    # 2. Второй экземпляр программы активен 20 мин назад — пауза, ничего не закрываем.
    c = Fake()
    c.auths = [auth(1, 111, 0, current=True), auth(2, 111, 20, country='Poland')]
    g = fresh_gateway(c)
    r = await g.check_sessions('main_acc')
    reason = g.ledger.db.execute('SELECT reason FROM account_pauses').fetchone()[0]
    ok(r == 'conflict' and 'main_acc' in g.paused and c.reset == [] and 'другом устройстве' in reason,
       'второй экземпляр программы — пауза с понятной причиной')

    # 3. Telegram отключил сеанс: get_me() пуст → пауза «Telegram отключил сеанс», а не «имя изменилось».
    c = Fake()
    g = fresh_gateway(c)
    await g.run('start', dict(handle='main_acc', owner='anton', names=['person_01'], confirmed=True, pool=True, fallback='🔥'))
    c.revoked = True
    await g.tick('main_acc')
    reason = g.ledger.db.execute('SELECT reason FROM account_pauses').fetchone()[0]
    ok('main_acc' in g.paused and reason == gw.REVOKED and g.discovery.get('revoked:main_acc'),
       'отключение сеанса распознано и записано')

    # 4. Временный сбой (get_me пуст, но сеанс жив и сети нет) — короткая пауза, не полная.
    class Flaky(Fake):
        async def __call__(self, req):
            if isinstance(req, functions.updates.GetStateRequest):
                raise ConnectionError()
            return await super().__call__(req)
        async def get_me(self): return None
    c = Flaky()
    g = fresh_gateway(c)
    await g.lost('main_acc', c)
    ok('main_acc' not in g.paused and g.held.get('main_acc', 0) > time.monotonic(), 'сбой связи — короткая пауза')

    # 5. После нового входа 3 суток — половинная скорость, потом обычная.
    g = fresh_gateway(Fake())
    ok(g.pace('main_acc') == gw.PACE, 'без нового входа — обычная скорость')
    g.mark_login('main_acc')
    ok(g.pace('main_acc') == gw.PACE * 2, 'после входа — половинная скорость')
    g.discovery.put('login_at:main_acc', str(int(time.time()) - gw.FRESH_HOURS * 3600 - 5))
    ok(g.pace('main_acc') == gw.PACE, 'через 3 суток — обычная скорость')

    # 6. Список устройств отдал ограничение — без паузы.
    class Flood(Fake):
        async def __call__(self, req):
            raise errors.FloodWaitError(request=None, capture=60)
    g = fresh_gateway(Flood())
    ok(await g.check_sessions('main_acc') is None and 'main_acc' not in g.paused, 'ограничение на список устройств — без паузы')
    print('ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ')


asyncio.run(main())
