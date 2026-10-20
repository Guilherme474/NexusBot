"""Paper-only sequence execution tests; no real broker calls."""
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
    assert s.direction==direction,'fanout source signal must never mutate'
    return st.executor.orders
async def checks():
    e._authorized_to_trade=authorized;e._broker_balance=balance
    with tempfile.TemporaryDirectory() as d:
        e.USERS_DIR=d;e.user_states.clear()
        with e.use_user('one') as st:
            assert await run(st,['L'])==['call']
            assert st.m1_direction_inverted=={'OTC':True}
            assert await run(st,['W'],direction='PUT')==['call']
            assert st.m1_direction_inverted['OTC'] is True
            assert await run(st,['D'])==['put']
            assert st.m1_direction_inverted['OTC'] is True
            assert await run(st,['L','W'],gale=1)==['put','put']
            assert st.m1_direction_inverted['OTC'] is True
            assert await run(st,['L','L','L'],gale=2)==['put','put','put']
            assert st.m1_direction_inverted['OTC'] is False
            assert await run(st,['L'],market='MERCADO')==['call']
            assert st.m1_direction_inverted=={'OTC':False,'MERCADO':True}
            assert await run(st,['L'],tf='M5')==['call']
            assert st.m1_direction_inverted=={'OTC':False,'MERCADO':True}
            try:await run(st,[RuntimeError('unknown broker result')],market='MERCADO')
            except RuntimeError:pass
            else:raise AssertionError('expected unknown order result')
            assert st.m1_direction_inverted['MERCADO'] is True
        e.user_states.pop('one')
        with e.use_user('one') as st:
            assert st.m1_direction_inverted=={'OTC':False,'MERCADO':True},'restart persistence'
        with e.use_user('two') as st:
            assert await run(st,['W'])==['call']
            assert st.m1_direction_inverted=={},'user isolation'
    print('PASS: alternating losses, wins/draws retain state, fixed G1/G2, separate markets/users, M5 unchanged, restart, unknown order result')
asyncio.run(checks())
