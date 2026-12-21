"""Optional per-user macOS service for VzrivProdazh. Never accepts secrets as arguments."""
import asyncio
import ctypes as c
import json
import os
from pathlib import Path
import plistlib
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import webbrowser

from telethon import types,errors
from telethon.sessions import StringSession
from gateway import (CHANNEL,PORT,Gateway,Ledger,LocalHandler,ThreadingHTTPServer,Problem,
                     NAME,make_client,login,logout,read_credentials,serve,username)

LABEL='ru.thestartmachine.vzrivprodazh'
DOMAIN='gui/'+str(os.getuid()) if hasattr(os,'getuid') else ''
APP=Path.home()/'Library'/'Application Support'/'VzrivProdazh'
PLIST=Path.home()/'Library'/'LaunchAgents'/(LABEL+'.plist')
HERE=Path(__file__).resolve().parent
FILES=('gateway.py','growth.py','discovery.py','pipeline.py','mac_service.py','catalog.json','index.html')
STATUS=APP/'service-status.json'
URL=f'http://127.0.0.1:{PORT}/#contacts'

class Vault:
    """Only our specific generic password in the signed-in user's login keychain."""
    def __init__(self,interactive):
        self.lib=c.CDLL('/System/Library/Frameworks/Security.framework/Security')
        self.cf=c.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        ptr=c.c_void_p
        uint=c.c_uint32
        self.cf.CFRelease.argtypes=[ptr]
        self.cf.CFRelease.restype=None
        base=[ptr,uint,c.c_char_p,uint,c.c_char_p]
        self.lib.SecKeychainFindGenericPassword.argtypes=base+[c.POINTER(uint),c.POINTER(ptr),c.POINTER(ptr)]
        self.lib.SecKeychainAddGenericPassword.argtypes=base+[uint,c.c_char_p,c.POINTER(ptr)]
        self.lib.SecKeychainItemFreeContent.argtypes=[ptr,ptr]
        self.lib.SecKeychainItemDelete.argtypes=[ptr]
        self.lib.SecKeychainSetUserInteractionAllowed.argtypes=[c.c_ubyte]
        if not interactive:self.check(self.lib.SecKeychainSetUserInteractionAllowed(0))
        service=LABEL.encode()
        account=b'work-telegram-v1'
        self.args=(None,len(service),service,len(account),account)

    @staticmethod
    def check(code):
        if code:raise Problem(f'Связка ключей macOS недоступна ({code}). Проверьте разблокировку и доступ.')

    def save(self,record):
        raw=json.dumps(record).encode()
        self.check(self.lib.SecKeychainAddGenericPassword(*self.args,len(raw),raw,None))

    def item(self,delete=False):
        data=c.c_void_p()
        length=c.c_uint32()
        ref=c.c_void_p()
        rc=self.lib.SecKeychainFindGenericPassword(*self.args,c.byref(length),c.byref(data),c.byref(ref))
        if rc==-25300:return None
        self.check(rc)
        try:
            if delete:
                self.check(self.lib.SecKeychainItemDelete(ref))
                return None
            return json.loads(c.string_at(data,length.value))
        finally:
            if data.value:self.lib.SecKeychainItemFreeContent(None,data)
            if ref.value:self.cf.CFRelease(ref)

def atomic(path,content):
    fd,tmp=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as out:
            out.write(content)
        os.replace(tmp,path)
    finally:
        Path(tmp).unlink(missing_ok=True)

def job():
    return dict(Label=LABEL,ProgramArguments=[sys.executable,'-B',str(APP/'mac_service.py'),'serve'],
                WorkingDirectory=str(APP),KeepAlive=True,RunAtLoad=True,ThrottleInterval=60,
                ProcessType='Background',Umask=63,ExitTimeOut=20)

def ctl(*args):
    return subprocess.run(['/bin/launchctl',*args],stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL,timeout=25,check=False).returncode

def bound():
    with socket.socket() as test:
        test.settimeout(1)
        return test.connect_ex(('127.0.0.1',PORT))==0

def check_plist():
    if PLIST.is_symlink() or APP.is_symlink():
        raise Problem('Проверьте папку службы и файл автозапуска.')
    if PLIST.exists():
        spec=plistlib.loads(PLIST.read_bytes())
        if spec.get('Label')!=LABEL or spec.get('ProgramArguments',[])[-2:]!=[str(APP/'mac_service.py'),'serve']:
            raise Problem('Файл автозапуска занят другой программой.')

def set_state(state):
    atomic(STATUS,json.dumps(dict(state=state,pid=os.getpid(),at=int(time.time()))).encode())

CHANNEL_KEY='channel_peer_v1'

def is_channel(channel):
    names={(channel.username or '').lower()}|{u.username.lower() for u in (getattr(channel,'usernames',None) or [])}
    return isinstance(channel,types.Channel) and CHANNEL in names

async def channel_entity(g,client,uid):
    """Resolve @CHANNEL by username once per account, then reuse the saved id (no ResolveUsername)."""
    try:
        saved=json.loads(g.discovery.get(CHANNEL_KEY) or '{}')
    except ValueError:
        saved={}
    if saved.get('uid')==uid and isinstance(saved.get('id'),int) and isinstance(saved.get('hash'),int):
        try:
            channel=await client.get_entity(types.InputPeerChannel(saved['id'],saved['hash']))
            if is_channel(channel):
                return channel
        except (ValueError,errors.ChannelInvalidError,errors.ChannelPrivateError):
            pass
    channel=await client.get_entity('@'+CHANNEL)
    if is_channel(channel) and channel.access_hash is not None:
        g.discovery.put(CHANNEL_KEY,json.dumps(dict(uid=uid,id=channel.id,hash=channel.access_hash)))
    return channel

async def restore(g,record):
    g.login_stage='Сверка рабочего аккаунта'
    name=record['handle']
    if not re.fullmatch(NAME,name) or name==CHANNEL:
        raise Problem('Недопустимый профиль службы.')
    client=make_client(StringSession(record['session']),record['id'],record['hash'])
    try:
        await client.connect()
        me=await client.get_me()
        if not me or me.id!=record['uid'] or username(me)!=name or me.bot:
            raise Problem('Сеанс отозван или рабочий профиль изменён.')
        g.login_stage='Проверка прав на канал'
        channel=await channel_entity(g,client,me.id)
        if not isinstance(channel,types.Channel) or not channel.broadcast or channel.creator or channel.admin_rights:
            raise Problem('Проверьте права рабочего профиля.')
        g.clients[name]=(me.id,client)
        g.last_seen[name]=int(time.time())
        g.next_probe[name]=time.monotonic()+90
    finally:
        if name not in g.clients:
            await client.disconnect()

async def load_when_ready(g):
    delay=10
    policy=g.pipeline.policy
    while True:
        if policy.manual():
            g.startup=policy.reason()
            set_state('manual_check')
            await g.retry_login.wait()
            g.retry_login.clear()
            continue
        if policy.remaining():
            g.startup=policy.reason()
            set_state('waiting')
            await asyncio.sleep(min(60,policy.remaining()))
            continue
        g.startup='Проверяю подключение'
        g.login_stage='Восстановление входа'
        try:
            record=await asyncio.to_thread(lambda:Vault(False).item())
        except (Problem,OSError):
            g.startup='Ожидаю разблокировки связки ключей'
            set_state('locked')
        else:
            try:
                if not record:raise Problem('Для службы требуется вход')
                await asyncio.wait_for(restore(g,record),45)
                policy.arm_once(record['handle'])
                g.startup=''
                set_state('connected')
                return
            except (errors.PeerFloodError,errors.FloodWaitError) as exc:
                policy.limit(exc,g.login_stage)
                continue
            except (Problem,errors.UnauthorizedError,errors.AuthKeyNotFound,errors.AuthKeyDuplicatedError,ValueError,KeyError):
                g.startup='Нужна проверка рабочего сеанса Telegram'
                set_state('login')
                return
            except (OSError,asyncio.TimeoutError,errors.RPCError):
                g.startup='Ожидаю восстановления сети'
                set_state('network')
        await asyncio.sleep(delay)
        delay=min(delay*2,300)

async def daemon():
    g=Gateway(Ledger.personal())
    g.managed=True
    # Never restart invitation scans or scheduled interactions with this update.
    if g.discovery.get('sender'):
        g.discovery.put('sender','')
    g.startup='Проверяю подключение'
    stop=asyncio.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig,stop.set)
    with ThreadingHTTPServer(('127.0.0.1',PORT),LocalHandler) as server:
        set_state('starting')
        async def watch_login():
            try:
                await load_when_ready(g)
            except Exception:
                g.startup='Ошибка подключения. Проверьте авторизацию.'
                set_state('login')
        task=asyncio.create_task(watch_login())
        try:
            await serve(g,server,stop)
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            await asyncio.gather(*(client.disconnect() for _,client in g.clients.values()),return_exceptions=True)
            set_state('stopped')
            g.ledger.db.close()

async def enroll(vault):
    config=HERE/'discovery.local.json'
    name=json.loads(config.read_text('utf-8')).get('handle') if config.is_file() else None
    if not name:
        name=input('Выделенный аккаунт без прав на канал @').strip().lower().lstrip('@')
    if not isinstance(name,str) or not re.fullmatch(NAME,name) or name==CHANNEL:
        raise Problem('Проверьте имя выделенного аккаунта.')
    print('Вход для @'+name+'. Сеанс и ключи приложения сохранятся в связке ключей macOS.')
    g=Gateway()
    try:
        app_id,app_hash=read_credentials()
        await login(g,app_id,app_hash,fixed_handle=name)
        uid,client=g.clients[name]
        try:
            vault.save(dict(handle=name,uid=uid,id=app_id,hash=app_hash,session=StringSession.save(client.session)))
        except BaseException:
            await logout(client)
            raise
        await client.disconnect()
        # Verify the same program can reopen the saved session, without exposing it.
        if not vault.item():raise Problem('Связка ключей не подтвердила сохранение.')
        # First setup only. Never reactivate a previously stopped search.
        ledger=Ledger.personal()
        try:
            from discovery import Discovery
            d=Discovery(ledger)
            if not d.get('research_initialized'):
                d.put('research',name)
                d.put('research_initialized',1)
        finally:
            ledger.db.close()
    finally:
        g.ledger.db.close()

def stop_job():
    if not ctl('print',DOMAIN+'/'+LABEL):
        if ctl('bootout',DOMAIN+'/'+LABEL):
            raise Problem('Не удалось остановить службу macOS. Настройки сохранены.')
        for _ in range(40):
            if not bound():return
            time.sleep(.25)
        raise Problem('Служба ещё завершает работу. Повторите команду немного позже.')

def install():
    check_plist()
    if bound() and (not PLIST.exists() or ctl('print',DOMAIN+'/'+LABEL)):
        raise Problem('В окне ранее запущенного Start.command нажмите Enter для выхода. Затем повторите запуск AutoStart.command.')
    APP.mkdir(mode=0o700,parents=True,exist_ok=True)
    PLIST.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    vault=Vault(True)
    if not vault.item():asyncio.run(enroll(vault))
    if PLIST.exists():stop_job()
    for filename in FILES:
        atomic(APP/filename,(HERE/filename).read_bytes())
    atomic(PLIST,plistlib.dumps(job()))
    STATUS.unlink(missing_ok=True)
    if ctl('bootstrap',DOMAIN,str(PLIST)):
        raise Problem('macOS не запустила службу. Проверьте разрешение фоновой работы в настройках входа.')
    for _ in range(90):
        if STATUS.exists() and bound():
            state=json.loads(STATUS.read_text())['state']
            if state!='starting':
                webbrowser.open(URL)
                if state=='connected':
                    print('Автозапуск включён. Telegram подключён. Можно закрыть Терминал.')
                    return
                print('Служба запущена. Проверьте состояние подключения в панели.')
                return
        time.sleep(.5)
    raise Problem('Автозапуск зарегистрирован. Подключение пока не подтверждено.')

async def revoke(record):
    client=make_client(StringSession(record['session']),record['id'],record['hash'])
    try:
        await client.connect()
        return await client.log_out()
    finally:
        await client.disconnect()

def uninstall():
    check_plist()
    if PLIST.exists():
        stop_job()
        PLIST.unlink()
    vault=Vault(True)
    record=vault.item()
    if record:
        async def signout():
            return await asyncio.wait_for(revoke(record),20)
        try:
            if not asyncio.run(signout()):raise Problem('Не подтверждено')
        except Exception:
            print('Проверьте и завершите сеанс TSM local pilot в разделе «Устройства» Telegram.')
        vault.item(delete=True)
    print('Автозапуск отключён. Сохранённый сеанс удалён. Журнал и подборка оставлены.')

if __name__=='__main__':
    os.umask(0o077)
    try:
        if sys.platform!='darwin':raise Problem('Этот режим работает только на macOS.')
        command=sys.argv[1:]
        if command==['serve']:asyncio.run(daemon())
        elif command==['install']:install()
        elif command==['uninstall']:uninstall()
        else:raise Problem('Откройте AutoStart.command или StopAuto.command.')
    except Problem as ex:
        print(str(ex));sys.exit(1)
    except (KeyboardInterrupt,EOFError):
        sys.exit(1)
    except Exception:
        print('Не удалось завершить подключение. Проверьте сеть, доступ к связке ключей и вход в Telegram.')
        sys.exit(1)
