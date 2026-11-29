import asyncio
import importlib.util
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

temporary=tempfile.TemporaryDirectory()
os.environ['NEXUS_STATE_FILE']=str(Path(temporary.name)/'state.json')
spec=importlib.util.spec_from_file_location('panel_engine',Path(__file__).resolve().parents[1]/'backend/cloud_engine.py')
engine=importlib.util.module_from_spec(spec)
import sys
sys.modules[spec.name]=engine
spec.loader.exec_module(engine)

class PanelRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user_token=engine._current_uid.set('panel-test')
        engine.user_states.clear()
        engine.user_states['panel-test']=engine.State(uid='panel-test',enabled=True,broker='Exnova',config=engine.BotConfig(mode='real'),broker_balance=100,broker_account_key='account-A')
        engine._persist_config=Mock()
        self.release=threading.Event()
        self.started=threading.Event()
        self.calls=0
        def balance():
            self.calls+=1
            self.started.set()
            self.release.wait(2)
            return 150
        self.executor=SimpleNamespace(api=SimpleNamespace(api=SimpleNamespace(get_balance=balance)),mode='real')
        engine.bind_executor(self.executor)

    async def asyncTearDown(self):
        self.release.set()
        if engine.state.balance_refresh_task:
            await engine.state.balance_refresh_task
        engine._current_uid.reset(self.user_token)

    async def wait_for_read(self):
        for _ in range(100):
            if self.started.is_set():return
            await asyncio.sleep(.001)
        self.fail('Background balance query did not start')

    async def test_state_returns_while_broker_is_blocked_and_polls_share_one_read(self):
        start=time.perf_counter()
        first=await asyncio.wait_for(engine.get_state(),.1)
        self.assertEqual(first['broker_balance'],100)
        await self.wait_for_read()
        for _ in range(30):await asyncio.wait_for(engine.get_state(),.1)
        self.assertEqual(self.calls,1)
        self.assertLess(time.perf_counter()-start,.5)
        self.release.set();await engine.state.balance_refresh_task
        self.assertEqual(engine.state.broker_balance,150)
        await engine.get_state();self.assertEqual(self.calls,1)

    async def test_previous_broker_cannot_replace_new_balance(self):
        await engine.get_state();await self.wait_for_read()
        engine.bind_executor(SimpleNamespace(api=SimpleNamespace(),mode='real'))
        engine.state.broker_balance=900
        self.release.set();await engine.state.balance_refresh_task
        self.assertEqual(engine.state.broker_balance,900)
        engine._persist_config.assert_not_called()

    async def test_account_switch_cannot_accept_previous_account_balance(self):
        await engine.get_state();await self.wait_for_read()
        engine.state.broker_account_key="account-B"
        self.release.set();await engine.state.balance_refresh_task
        self.assertEqual(engine.state.broker_balance,100)
        engine._persist_config.assert_not_called()

    async def test_old_read_cannot_replace_new_trade_balance(self):
        await engine.get_state();await self.wait_for_read()
        engine.state.broker_balance=120
        engine.state.execution={'stage':'FINALIZADO'}
        self.release.set();await engine.state.balance_refresh_task
        self.assertEqual(engine.state.broker_balance,120)

    async def test_active_entry_or_gale_does_not_start_panel_balance_read(self):
        for stage in ['PAYOUT','PAYOUT_OK','ENVIANDO_ORDEM','ORDEM_RESULTADO']:
            engine.state.execution={'stage':stage}
            await engine.get_state()
        await asyncio.sleep(0)
        self.assertIsNone(engine.state.balance_refresh_task)
        self.assertEqual(self.calls,0)

    async def test_demo_and_disabled_bot_do_not_query_real_balance(self):
        engine.state.config.mode='demo';await engine.get_state()
        engine.state.config.mode='real';engine.state.enabled=False;await engine.get_state()
        self.assertIsNone(engine.state.balance_refresh_task)

    async def test_mode_change_discards_inflight_real_balance(self):
        await engine.get_state();await self.wait_for_read()
        engine.state.config.mode='demo';self.executor.mode='demo'
        self.release.set();await engine.state.balance_refresh_task
        self.assertEqual(engine.state.broker_balance,100)

    async def test_order_balance_reads_still_wait_for_fresh_value(self):
        pending=asyncio.create_task(engine._broker_balance())
        await self.wait_for_read();self.assertFalse(pending.done())
        self.release.set();self.assertEqual(await pending,150)

if __name__=='__main__':unittest.main()

