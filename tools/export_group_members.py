"""Выгрузка участников ваших групп в «Кандидаты на одобрение» (только чтение).

Входит в личный аккаунт во временном сеансе, показывает список групп, в которых вы
состоите (без открытия сообщений), и по выбранным номерам выгружает @имена участников.
Убирает ботов, вас самих, тех, от кого скрыты истории, и доп. исключения
(~/Downloads/telegram-<аккаунт>-exclusions-extra.txt).
Результат: ~/Downloads/candidates-groups-<аккаунт>-<дата>.txt, строки «@имя — Группа».
Этот файл кладётся в папку incoming программы; люди попадают в «Кандидаты на одобрение»,
в расписание — только после вашего одобрения. Ничего не отправляет. В конце выходит из аккаунта.
"""
import asyncio
import getpass
import os
from datetime import date

from telethon import TelegramClient, errors, types
from telethon.sessions import MemorySession

from export_contacts import (NAME, OUT, Stop, ask_credentials, handle, hidden_from_stories,
                             read_exclusions, usable)

PER_GROUP = 5000


async def main():
    acct = input('Ваш личный аккаунт без @: ').strip().lstrip('@').lower()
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
            raise Stop('Вошли не в тот аккаунт. Ничего не сохранено.')

        groups = []
        async for d in client.iter_dialogs():
            e = d.entity
            if isinstance(e, types.Chat) and not e.deactivated or isinstance(e, types.Channel) and e.megagroup:
                groups.append((e, getattr(e, 'participants_count', None)))
        if not groups:
            raise Stop('Групп не найдено.')
        print('\nВаши группы:')
        for i, (e, n) in enumerate(groups, 1):
            print('%3d. %s%s' % (i, e.title, ' · %d участников' % n if n else ''))
        raw = input('\nНомера групп через запятую (например 3,7,12): ')
        picked = []
        for part in raw.replace(' ', '').split(','):
            if part.isdigit() and 1 <= int(part) <= len(groups):
                picked.append(groups[int(part) - 1][0])
        if not picked:
            raise Stop('Группы не выбраны.')

        hidden = await hidden_from_stories(client)
        _, extra = read_exclusions(acct)
        rows, seen = [], set()
        for g in picked:
            try:
                count = 0
                async for u in client.iter_participants(g, limit=PER_GROUP):
                    n = handle(u)
                    if usable(u, me.id) and n and u.id not in hidden and n not in extra and n not in seen:
                        seen.add(n)
                        rows.append('@%s — %s\n' % (n, g.title.replace('\n', ' ')[:80]))
                        count += 1
                print('  %s: %d человек' % (g.title, count))
            except (errors.ChatAdminRequiredError, errors.ChannelPrivateError):
                print('  %s: список участников скрыт, пропущена' % g.title)

        path = OUT / f'candidates-groups-{acct}-{date.today().isoformat()}.txt'
        path.write_text(''.join(rows), 'utf-8')
        os.chmod(path, 0o600)
        print('\nКандидатов: %d → %s' % (len(rows), path.name))
        print('Дальше: положите файл в папку incoming программы — люди появятся в «Кандидатах на одобрение».')
    finally:
        try:
            if await client.is_user_authorized():
                await asyncio.wait_for(client.log_out(), 15)
                print('Выход из аккаунта выполнен.')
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
        print('Telegram просит подождать %d с. Попробуйте позже.' % e.seconds)
    except (errors.PhoneCodeInvalidError, errors.PhoneCodeExpiredError):
        print('Код не подошёл или устарел. Запустите заново.')
    except (KeyboardInterrupt, EOFError):
        print('\nОстановлено.')
