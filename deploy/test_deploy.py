"""Проверки на временной базе, без сети, реальных контактов и входа."""
import asyncio
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, AsyncMock

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'app'))
import backup
import check_link
import gateway


class Deploy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ('data', 'backup'):
            (self.root / folder).mkdir()
        settings = patch.dict(os.environ, VZRIV_DATA=str(self.root / 'data'))
        settings.start()
        self.addCleanup(settings.stop)

    def test_backup(self):
        ledger = gateway.Ledger.personal()
        with closing(ledger.db) as db:
            db.execute("INSERT INTO visits VALUES(1,2,3)")
            db.commit()
            extra = self.root / 'backup' / 'manual.sqlite3'
            extra.touch()
            for n in range(16):
                day = date(2026, 1, 1) + timedelta(days=n)
                saved = backup.snapshot(self.root, day)
            self.assertTrue(extra.exists())
            self.assertEqual(len(list(extra.parent.glob('activity-*'))), 14)
            self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
            with closing(sqlite3.connect(saved)) as restored:
                self.assertEqual(restored.execute('SELECT * FROM visits').fetchall(), [(1,2,3)])
            db.execute('DROP TABLE reactions')
            db.commit()
            previous = saved.read_bytes()
            with self.assertRaises(sqlite3.Error):
                backup.snapshot(self.root, day)
            self.assertEqual(previous, saved.read_bytes())

    async def test_day(self):
        g = gateway.Gateway(gateway.Ledger.personal())
        self.addCleanup(g.ledger.db.close)
        self.assertFalse(g.clients)
        c = SimpleNamespace(online=True, connect=AsyncMock(), disconnect=AsyncMock(),
                            get_me=AsyncMock(return_value=SimpleNamespace(id=1, username='sample')))
        c.is_connected = lambda: c.online
        g.clients['sample'] = (1, c)
        g.next_probe['sample'] = 90
        with patch.object(gateway, 'time', SimpleNamespace(monotonic=lambda: now, time=lambda: now)):
            for now in range(10, 86401, 10):
                await g.check_link('sample')
            self.assertEqual(c.get_me.await_count, 960)
            c.connect.assert_not_awaited()
            c.disconnect.assert_not_awaited()
            now += 90
            c.online = False
            await g.check_link('sample')
            c.connect.assert_awaited_once()
            g.paused.add('sample')
            now += 90
            await g.check_link('sample')
            c.connect.assert_awaited_once()

    async def test_probe(self):
        async def echo(request):
            return SimpleNamespace(ping_id=request.ping_id)
        with patch.object(check_link, 'MTProtoSender') as factory, patch.object(asyncio, 'sleep', AsyncMock()):
            client = factory.return_value
            client.connect = AsyncMock()
            client.disconnect = AsyncMock()
            client.send = AsyncMock(side_effect=echo)
            with patch('builtins.print'):
                await check_link.check()
            self.assertFalse(factory.call_args.kwargs['auto_reconnect'])
            client.connect.assert_awaited_once()
            self.assertEqual(client.send.await_count, 7)
            client.disconnect.assert_awaited_once()
            client.send.side_effect = OSError('обрыв')
            with self.assertRaises(OSError):
                await check_link.check()
            self.assertEqual(client.disconnect.await_count, 2)
            self.assertEqual(client.send.await_count, 8)

    def test_service(self):
        units = BASE / 'deploy' / 'systemd'
        gateway_unit = (units / 'vzriv-gateway.service').read_text()
        self.assertIn('flock -F -n -E 75', gateway_unit)
        self.assertIn('RestartPreventExitStatus=75', gateway_unit)
        self.assertIn('VZRIV_PANEL_PORTS=18764,18765', gateway_unit)
        self.assertIn('StartLimitIntervalSec=0', gateway_unit)
        self.assertIn('RestartMaxDelaySec=30min', gateway_unit)
        nr = (BASE / 'deploy' / 'needrestart' / 'vzriv.conf').read_text()
        self.assertIn('vzriv-gateway', nr)
        self.assertFalse((units / 'vzriv-gateway.timer').exists())
        self.assertEqual(len(list(units.glob('*.timer'))), 2)
        for name in ('backup', 'batches'):
            unit = (units / f'vzriv-{name}.service').read_text()
            self.assertNotIn('gateway.py', unit)
            self.assertIn('InaccessiblePaths=', unit)


if __name__ == '__main__':
    unittest.main(verbosity=2)
