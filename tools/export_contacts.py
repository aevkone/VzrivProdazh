"""Read-only export of @usernames from a personal Telegram account.

Collects people from personal chats (and, separately, from the address book),
removes everyone in "Hide my stories from", and writes files to ~/Downloads.
Optional extra exclusions: ~/Downloads/telegram-<account>-exclusions-extra.txt,
one @username per line. The final list for reactions is telegram-<account>-ready-<date>.txt.
Sends nothing. Logs out at the end. Keeps no session on disk.
"""
import asyncio
import csv
import getpass
import os
import re
from datetime import date
from pathlib import Path

from telethon import TelegramClient, errors, functions, types
from telethon.sessions import MemorySession

NAME = re.compile(r'[a-z][a-z0-9_]{3,30}[a-z0-9]')
OUT = Path.home() / 'Downloads'


class Stop(Exception):
    pass


def handle(user):
    value = (getattr(user, 'username', None) or '').lower()
    if not value and getattr(user, 'usernames', None):
        active = [u.username for u in user.usernames if u.active]
        value = (active[0] if active else '').lower()
    return value if NAME.fullmatch(value) else ''


def full_name(user):
    return ' '.join(filter(None, [user.first_name, user.last_name])).strip()


def usable(user, me_id):
    return (isinstance(user, types.User) and user.id != me_id and user.id != 777000
            and not (user.bot or user.deleted or user.scam or user.fake or user.support))


def ask_credentials():
    print('Ввод скрыт. Вставьте значение один раз и нажмите Enter.')
    while True:
        raw = getpass.getpass('App api_id (только цифры): ').strip()
        if re.fullmatch(r'[0-9]{1,10}', raw) and 0 < int(raw) <= 2147483647:
            break
        print('Нужен App api_id — только цифры.')
    while True:
        key = getpass.getpass('App api_hash (32 символа): ').strip()
        if re.fullmatch(r'[a-fA-F0-9]{32}', key):
            return int(raw), key
        print('Нужны все 32 символа App api_hash.')


async def hidden_from_stories(client):
    ids, offset = set(), 0
    while True:
        res = await client(functions.contacts.GetBlockedRequest(offset=offset, limit=100, my_stories_from=True))
        batch = [b.peer_id.user_id for b in res.blocked if isinstance(b.peer_id, types.PeerUser)]
        ids.update(batch)
        users = {u.id: u for u in res.users}
        hidden_from_stories.users.update(users)
        if len(res.blocked) < 100:
            return ids
        offset += len(res.blocked)
hidden_from_stories.users = {}


def write_txt(path, names):
    path.write_text(''.join('@' + n + '\n' for n in names), 'utf-8')
    os.chmod(path, 0o600)


def read_exclusions(acct):
    path = OUT / f'telegram-{acct}-exclusions-extra.txt'
    if not path.exists():
        return path, set()
    found = set()
    for line in path.read_text('utf-8').splitlines():
        line = re.sub(r'(?i)(https?://)?(www\.)?(t|telegram)\.me/', '@', line)
        names = re.findall(r'(?<![A-Za-z0-9_])@?([A-Za-z][A-Za-z0-9_]{3,30}[A-Za-z0-9])(?![A-Za-z0-9_])', line)
        if names:
            found.add(names[-1].lower())
    return path, found


async def main():
    acct = input('Ваш личный аккаунт без @ (например ivanova): ').strip().lstrip('@').lower()
    if not NAME.fullmatch(acct):
        raise Stop('Проверьте имя аккаунта.')
    api_id, api_hash = ask_credentials()
    client = TelegramClient(MemorySession(), api_id, api_hash, device_model='VzrivProdazh export',
                            flood_sleep_threshold=60, request_retries=2)
    await client.connect()
    try:
        phone = getpass.getpass('Номер личного аккаунта с кодом страны (скрыт): ').strip()
        await client.send_code_request(phone)
        try:
            await client.sign_in(phone, code=getpass.getpass('Код из Telegram (скрыт): ').strip())
        except errors.SessionPasswordNeededError:
            await client.sign_in(password=getpass.getpass('Пароль двухэтапной проверки (скрыт): '))
        me = await client.get_me()
        if not me or (me.username or '').lower() != acct:
            raise Stop('Вошли не в тот аккаунт (@%s). Ничего не сохранено.' % ((me.username or '?') if me else '?'))
        print('Вход выполнен: @%s. Читаю списки, это займёт до минуты…' % acct)
        f_extra, extra = read_exclusions(acct)
        print('Дополнительных исключений: %d (%s)' % (len(extra), f_extra.name if extra else 'файла нет'))

        hidden = await hidden_from_stories(client)

        chats = {}
        async for d in client.iter_dialogs():
            if d.is_user and usable(d.entity, me.id):
                chats[d.entity.id] = (d.entity, d.date)

        book = await client(functions.contacts.GetContactsRequest(hash=0))
        contacts = {u.id: u for u in book.users if usable(u, me.id)}

        today = date.today().isoformat()
        rows, chat_names, book_names = [], [], []
        no_handle_chats = 0
        for uid, (user, when) in sorted(chats.items(), key=lambda x: x[1][1] or 0, reverse=True):
            n = handle(user)
            excluded = uid in hidden
            rows.append(dict(username=('@' + n) if n else '', name=full_name(user), source='чат',
                             in_contacts='да' if uid in contacts else 'нет',
                             last_message=when.date().isoformat() if when else '',
                             hidden_from_stories='да' if excluded else 'нет'))
            if not n:
                no_handle_chats += 1
            elif not excluded and n not in chat_names:
                chat_names.append(n)
        for uid, user in contacts.items():
            if uid in chats:
                continue
            n = handle(user)
            excluded = uid in hidden
            rows.append(dict(username=('@' + n) if n else '', name=full_name(user), source='только контакты',
                             in_contacts='да', last_message='', hidden_from_stories='да' if excluded else 'нет'))
            if n and not excluded and n not in book_names and n not in chat_names:
                book_names.append(n)

        f_chats = OUT / f'telegram-{acct}-chats-{today}.txt'
        f_book = OUT / f'telegram-{acct}-contacts-only-{today}.txt'
        f_hidden = OUT / f'telegram-{acct}-hidden-stories-{today}.txt'
        f_review = OUT / f'telegram-{acct}-review-{today}.csv'
        write_txt(f_chats, chat_names)
        write_txt(f_book, book_names)
        ready = [n for n in chat_names + book_names if n not in extra and n != acct]
        f_ready = OUT / f'telegram-{acct}-ready-{today}.txt'
        write_txt(f_ready, ready)
        lines = []
        for i in sorted(hidden):
            u = hidden_from_stories.users.get(i)
            lines.append((('@' + handle(u)) if u and handle(u) else '(без @имени)') + ' — ' + (full_name(u) if u else str(i)) + '\n')
        f_hidden.write_text(''.join(lines), 'utf-8')
        os.chmod(f_hidden, 0o600)
        with f_review.open('w', newline='', encoding='utf-8-sig') as fp:
            w = csv.DictWriter(fp, fieldnames=list(rows[0]) if rows else ['username'], delimiter=';')
            w.writeheader()
            w.writerows(rows)
        os.chmod(f_review, 0o600)

        print()
        print('Личных чатов с людьми: %d (без @имени: %d)' % (len(chats), no_handle_chats))
        print('Скрыто от историй: %d' % len(hidden))
        print('Итог для списка — из чатов: %d @имён  → %s' % (len(chat_names), f_chats.name))
        print('Дополнительно — только из записной книжки: %d @имён → %s' % (len(book_names), f_book.name))
        print('Список исключений для проверки → %s' % f_hidden.name)
        print('Полная таблица для проверки → %s' % f_review.name)
        print('ГОТОВЫЙ СПИСОК для реакций: %d @имён (без скрытых от историй и доп. исключений) → %s'
              % (len(ready), f_ready.name))
        program = Path(os.environ.get('VZRIV_DATA') or Path.home() / '.tsm-telegram-growth')
        if (program / 'activity.sqlite3').exists() and input(
                'Передать список в программу реакций на этом компьютере? [да/нет] ').strip().lower() == 'да':
            inbox = program / 'incoming'
            inbox.mkdir(mode=0o700, exist_ok=True)
            target = inbox / f'anton-{today}.txt'
            write_txt(target, ready)
            print('Передано → %s. Сторож добавит только новых людей в течение 30 минут.' % target)
    finally:
        try:
            if await client.is_user_authorized():
                await asyncio.wait_for(client.log_out(), 15)
                print('Выход из аккаунта выполнен. Сеанс «VzrivProdazh export» удалён.')
        except Exception:
            print('Не удалось подтвердить выход. Завершите сеанс «VzrivProdazh export» в Настройки → Устройства.')
        finally:
            await client.disconnect()


if __name__ == '__main__':
    os.umask(0o077)
    try:
        asyncio.run(main())
    except Stop as e:
        print(e)
    except errors.FloodWaitError as e:
        print('Telegram просит подождать %d с. Ничего не сохранено, попробуйте позже.' % e.seconds)
    except (errors.PhoneCodeInvalidError, errors.PhoneCodeExpiredError):
        print('Код не подошёл или устарел. Запустите программу заново.')
    except errors.ApiIdInvalidError:
        print('Telegram отклонил api_id/api_hash. Скопируйте их заново с my.telegram.org.')
    except (KeyboardInterrupt, EOFError):
        print('\nОстановлено.')
