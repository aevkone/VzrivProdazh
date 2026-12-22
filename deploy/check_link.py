"""Проверка соединения до переноса данных. Вход в Telegram не нужен."""
import asyncio
import logging
import secrets
from collections import defaultdict

from telethon.client import telegrambaseclient as defaults
from telethon.network import ConnectionTcpFull, MTProtoSender
from telethon.tl.functions import PingRequest


async def check():
    logs = defaultdict(lambda: logging.getLogger('probe'))
    connection = ConnectionTcpFull(defaults.DEFAULT_IPV4_IP, defaults.DEFAULT_PORT,
                                   defaults.DEFAULT_DC_ID, loggers=logs)
    sender = MTProtoSender(None, loggers=logs, retries=0, auto_reconnect=False)
    try:
        await asyncio.wait_for(sender.connect(connection), 25)
        for i in range(7):
            if i:
                await asyncio.sleep(30)
            ping = secrets.randbits(63)
            pong = await asyncio.wait_for(sender.send(PingRequest(ping)), 12)
            if pong.ping_id != ping:
                raise RuntimeError('Не совпал номер ответа')
        print('Семь ответов по одному соединению за три минуты. Аккаунт не использовался.')
    finally:
        await asyncio.wait_for(sender.disconnect(), 10)


if __name__ == '__main__':
    asyncio.run(check())
