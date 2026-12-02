"""Paper-only Bot direction tests: execution must follow the exact Binary signal."""
import asyncio, os, sys, tempfile
sys.path.insert(0,os.path.join(os.path.dirname(__file__),'..','backend'))
import cloud_engine as e

class Paper:
    def __init__(self,results):self.results=list(results);self.orders=[]
    async def payout(self,*args):return .85
    async def order_and_result(self,**kwargs):
        self.orders.append(kwargs['direction'])
        r=self.results.pop(0)
        if isinstance(r,Exception):raise r
        return {'win':r=='W','draw':r=='D','profit':1.7 if r=='W' else 0}
async def authorized():return True
async def balance():return 100
async def run(st,results,market='OTC',tf='M1',direction='CALL',gale=0):
    st.enabled=True;st.config=e.BotConfig(gale_level=gale);st.executor=Paper(results)
    s=e.Signal(pair='EUR/USD'+('-OTC' if market=='OTC' else ''),direction=direction,time='12:00',expiry=tf,market=market)
    await e._run_signal({'signal':s})
    assert s.direction==direction,'Bot must never mutate the Binary signal direction'
    return st.executor.orders
async def checks():
    e._authorized_to_trade=authorized;e._broker_balance=balance
    with tempfile.TemporaryDirectory() as d:
        e.USERS_DIR=d;e.user_states.clear()
        with e.use_user('one') as st:
            assert await run(st,['L'])==['call']
            assert await run(st,['W'],direction='PUT')==['put']
            assert await run(st,['D'])==['call']
            assert await run(st,['L','W'],gale=1)==['call','call'],'G1 repeats the exact signal direction'
            try:e.BotConfig(gale_level=2)
            except ValueError:pass
            else:raise AssertionError('G2 must be rejected; only Sem Gale/G1 are allowed')
            assert await run(st,['L'],market='MERCADO')==['call']
            assert await run(st,['L'],tf='M5')==['call']
            try:await run(st,[RuntimeError('unknown broker result')],market='MERCADO')
            except RuntimeError:pass
            else:raise AssertionError('expected unknown order result')
            assert all(row.get('direction_inverted') is False for row in st.history)
        e.user_states.pop('one')
        with e.use_user('one') as st:
            assert all(row.get('direction_inverted') is False for row in st.history),'restart preserves exact-direction history'
        with e.use_user('two') as st:
            assert await run(st,['W'])==['call']
            assert not any(row.get('direction_inverted') for row in st.history),'user isolation'
    print('PASS: Bot executes exact Binary directions, G1 only, M1/M5 and Mercado/OTC remain independent')
asyncio.run(checks())
