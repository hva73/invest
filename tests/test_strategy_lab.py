"""Read-only, causal comparison on isolated synthetic HOT WATCH observations."""
import json,tempfile,unittest
from datetime import datetime,timedelta,timezone
import app,report_ingest,hotwatch_engine as engine,strategy_lab
from hotwatch_contract import checksum
from test_intel_workflows import merc_report
from test_hotwatch_engine import request,tick

class Lab(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.old=app.DB;app.DB=self.temp.name+'/db';app.init();app.create_user('test-password-long-enough')
  with app.connect() as c:c.execute("INSERT INTO users(username,salt,hash,role,active) VALUES('member','00','00','member',1)")
  self.now=datetime.now(timezone.utc).replace(microsecond=0);report_ingest.save(app.connect,1,merc_report(True));self.req=request();engine.create(app.connect,1,self.req,self.now)
  self.base=self.now-timedelta(hours=1)
  for i in range(38):
   at=self.base+timedelta(minutes=i);sample=tick(at,i,price=str(100+i/100));engine.ingest(app.connect,1,self.req['watch_id'],True,sample,at)
  self.data={'watch_id':self.req['watch_id'],'is_test':True,'strategies':[{'strategy_id':'escape_momentum','version':'1.0.0'},{'strategy_id':'escape_early_catalyst','version':'0.1.0'}]}
 def tearDown(self):app.DB=self.old;self.temp.cleanup()
 def snapshot(self):
  with app.connect() as c:return list(c.iterdump())
 def test_available_counts_only_the_latest_100_eligible_sessions(self):
  expected=[]
  created=self.now.isoformat()
  insert_calc="INSERT INTO hw_calculations(watch_row_id,calculated,payload,strategy_checksum) VALUES(?,?,'{}','')"
  with app.connect() as c:
   for i in reversed(range(103)):
    watch_id=f'watch-{i}'
    owner=2 if i==102 else 1
    updated=(self.now+timedelta(minutes=i+1)).isoformat()
    count=1+i%3
    if i==101:count=0
    if i==100:count=241
    row_id=c.execute('''INSERT INTO hw_sessions
     (user_id,watch_id,is_test,candidate_id,purpose,status,request,digest,strategy,state,created,updated,next_due)
     VALUES(?,?,?,?,'candidate','COMPLETED',?,'','{}','{}',?,?,0)''',
     (owner,watch_id,i%2,watch_id,json.dumps({'ticker':watch_id}),created,updated)).lastrowid
    c.executemany(insert_calc,[(row_id,updated)]*count)
    if i==0:oldest=row_id
    if 1<=i<=100:
     expected.append(dict(watch_id=watch_id,is_test=bool(i%2),ticker=watch_id,created=created,calculations=count))

  def read_with_work_count():
   # Count SQLite VM work in batches, independent of wall-clock timing.
   batches=0
   def progress():
    nonlocal batches
    batches+=1
    return 0
   def connect():
    c=app.connect()
    c.set_progress_handler(progress,100)
    return c
   result=strategy_lab.available(connect,1)
   self.assertEqual(result,{'sessions':expected,'limit':strategy_lab.MAX_CALCULATIONS})
   return batches

  before=read_with_work_count()
  with app.connect() as c:
   c.executemany(insert_calc,[(oldest,created)]*4096)
  self.assertLessEqual(read_with_work_count(),before+1,'Excluded history added counting work')
 def test_comparison_is_read_only_and_marks_missing_catalyst(self):
  before=self.snapshot();result=strategy_lab.compare(app.connect,1,self.data)
  self.assertEqual(before,self.snapshot());self.assertEqual(result['evaluated'],38);self.assertEqual(result['skipped'],0)
  self.assertEqual(sum(result['strategies'][0]['counts'].values()),38)
  self.assertIn('catalyst_verified',result['strategies'][1]['missing_indicators']);self.assertEqual(result['strategies'][1]['counts']['BUY'],0)
  self.assertEqual(strategy_lab.available(app.connect,1)['sessions'][0]['calculations'],38)
 def test_baseline_matches_simple_recorded_sequence(self):
  replay=strategy_lab.compare(app.connect,1,self.data)['strategies'][0]['timeline']
  with app.connect() as c:rows=c.execute('SELECT calculated,payload FROM hw_calculations ORDER BY id DESC LIMIT 12').fetchall()
  actual=[(r['calculated'],json.loads(r['payload'])['signal']) for r in reversed(rows)]
  self.assertEqual([(x['at'],x['signal']) for x in replay],actual)
 def test_no_lookahead_when_new_observation_arrives(self):
  first=strategy_lab.compare(app.connect,1,self.data)
  at=self.base+timedelta(minutes=38);engine.ingest(app.connect,1,self.req['watch_id'],True,tick(at,38,price='101.2'),at)
  second=strategy_lab.compare(app.connect,1,self.data)
  for a,b in zip(first['strategies'],second['strategies']):self.assertEqual(a['timeline'][1:],b['timeline'][:-1])
 def test_comparison_limits_and_discloses_truncation(self):
  from unittest.mock import patch
  with patch('strategy_lab.MAX_CALCULATIONS',2):result=strategy_lab.compare(app.connect,1,self.data)
  self.assertTrue(result['truncated']);self.assertEqual(result['limit'],2);self.assertEqual(result['evaluated'],2)
 def test_ownership_duplicates_and_context_gaps(self):
  with self.assertRaises(ValueError):strategy_lab.compare(app.connect,2,self.data)
  with self.assertRaises(ValueError):strategy_lab.compare(app.connect,1,{**self.data,'strategies':[self.data['strategies'][0]]*2})
  with app.connect() as c:
   row=c.execute('SELECT id,payload FROM hw_calculations ORDER BY id LIMIT 1').fetchone();x=json.loads(row['payload']);del x['risk_parameters'];c.execute('UPDATE hw_calculations SET payload=? WHERE id=?',(json.dumps(x),row['id']))
  result=strategy_lab.compare(app.connect,1,self.data);self.assertEqual(result['skipped'],1);self.assertEqual(result['evaluated'],37)
 def test_future_data_is_skipped_not_used(self):
  with app.connect() as c:
   row=c.execute('SELECT id,payload FROM hw_samples ORDER BY id LIMIT 1').fetchone();x=json.loads(row['payload']);x['event_time']=(self.now+timedelta(days=1)).isoformat();c.execute('UPDATE hw_samples SET payload=?,digest=? WHERE id=?',(json.dumps(x),checksum(x),row['id']))
  result=strategy_lab.compare(app.connect,1,self.data);self.assertEqual(result['skipped'],1);self.assertEqual(result['evaluated'],37)
 def test_chronology_survives_skips_and_advances_only_after_all_strategies(self):
  self.data['strategies'][1]={'strategy_id':'escape_early_catalyst','version':'1.0.0'}
  with app.connect() as c:
   resumed,older,gap,accepted=c.execute(
    'SELECT id,calculated,payload FROM hw_calculations ORDER BY id DESC LIMIT 4'
   ).fetchall()
   # In insertion order: accepted boundary, failed later attempt, older row, recovery.
   boundary=(datetime.fromisoformat(older['calculated'])+timedelta(seconds=1)).isoformat()
   failed_at=(datetime.fromisoformat(resumed['calculated'])+timedelta(seconds=1)).isoformat()
   c.execute('UPDATE hw_calculations SET calculated=? WHERE id=?',(boundary,accepted['id']))
  for failure in ('missing context','invalid second strategy input'):
   with self.subTest(failure=failure):
    payload=json.loads(gap['payload'])
    if failure=='missing context':
     del payload['position_context']
    else:
     payload.update(early_catalyst={},supporting_metrics=['invalid'])
    with app.connect() as c:
     c.execute('UPDATE hw_calculations SET calculated=?,payload=? WHERE id=?',
               (failed_at,json.dumps(payload),gap['id']))
    before=self.snapshot()
    result=strategy_lab.compare(app.connect,1,self.data)
    self.assertEqual(before,self.snapshot())
    self.assertEqual((result['skipped'],result['evaluated']),(2,36))
    for outcome in result['strategies']:
     times=[entry['at'] for entry in outcome['timeline']]
     self.assertEqual(times,sorted(times))
     self.assertEqual(times[-2:],[boundary,resumed['calculated']])
     self.assertEqual(sum(outcome['counts'].values()),36)
if __name__=='__main__':unittest.main()
