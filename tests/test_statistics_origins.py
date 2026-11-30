import json, sqlite3, tempfile, unittest
from pathlib import Path
from realized_statistics import signal_order_sides
from realized_statistics import project

class OriginTest(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.path=str(Path(self.tmp.name)/'db')
  with self.connect() as c:
   c.execute('CREATE TABLE broker_proposals(user_id INTEGER,portfolio_id INTEGER,kind TEXT,status TEXT,signal_event_id TEXT,intent_id TEXT,payload TEXT,response TEXT,report_id TEXT,candidate_id TEXT)')
   c.execute('CREATE TABLE hw_sessions(id INTEGER,user_id INTEGER,candidate_id TEXT,watch_id TEXT,is_test INTEGER,request TEXT)')
   c.execute('CREATE TABLE hw_events(event_id TEXT,watch_row_id INTEGER,event_type TEXT)')
   c.execute('INSERT INTO hw_sessions VALUES(1,1,?,?,0,?)',('different-report-candidate','watch',json.dumps({'asset_id':'asset-1','portfolio_ids':[1]})))
   c.execute('INSERT INTO hw_events VALUES(?,1,?)',('hw-'+'a'*24,'BUY_SIGNAL'))
 def tearDown(self):self.tmp.cleanup()
 def connect(self):return sqlite3.connect(self.path)
 def insert(self, *, uid=1, depot=1, event='hw-'+'a'*24, intent='intent-1', side='BUY', oid='broker-1', status='ACCEPTED', response_intent='intent-1', asset='asset-1', candidate='watch'):
  with self.connect() as c:c.execute('INSERT INTO broker_proposals VALUES(?,?,?,?,?,?,?,?,?,?)',(uid,depot,'direct','sent',event,intent,json.dumps({'orders':[{'side':side,'assetId':asset}]}),json.dumps({'orderIntentId':response_intent,'orderId':oid,'status':status}),'@hotwatch',candidate))
 def test_explicit_event_intent_asset_and_executed_order_required(self):
  self.insert(); evidence=signal_order_sides(self.connect,1,1);self.assertEqual(evidence,{'broker-1':('BUY','asset-1')})
  buy={'id':'broker-1','side':'BUY','status':'FILLED','filledQuantity':'1','filledAveragePrice':'10','createdAt':'2026-01-01T00:00:00Z','scope':'ROOT','asset':{'id':'asset-1','ticker':'A','name':'A','currency':'USD'}}
  sell=dict(buy,id='other',side='SELL',createdAt='2026-01-02T00:00:00Z')
  self.assertEqual((project([buy,sell],signal_order_sides=evidence)['items'][0]['buy_origin']),'signal')
  for bad_asset in ('asset-other',None):
   bad=dict(buy,asset={'id':bad_asset,'ticker':'A','name':'A','currency':'USD'})
   result=project([bad,sell],signal_order_sides=evidence)
   self.assertEqual(result['items'],[])
   self.assertEqual(result['unresolved_sales'][0]['sale_proceeds'],'10')
   self.assertEqual(result['unresolved_sales'][0]['buy_origin'],'unknown')
   matching_sell=dict(sell,asset=bad['asset'])
   self.assertEqual(project([bad,matching_sell],signal_order_sides=evidence)['items'][0]['buy_origin'],'unknown')
  self.assertEqual(project([buy,sell],signal_order_sides={'broker-1':('SELL','asset-1')})['items'][0]['buy_origin'],'unknown')
  cancelled=dict(buy,status='CANCELED',filledQuantity='0')
  self.assertEqual(project([cancelled,sell],signal_order_sides=evidence)['items'],[])
 def test_user_depot_event_conflict_pending_and_ambiguous_are_unknown(self):
  self.insert(uid=2,oid='foreign');self.insert(depot=2,oid='other');self.insert(oid='pending',status='PENDING');self.insert(oid='bad',response_intent='wrong');self.insert(oid='dup');self.insert(oid='dup');self.insert(oid='wrong-asset',asset='asset-2');self.insert(oid='wrong-watch',candidate='other');self.insert(oid='wrong-side',side='SELL')
  self.assertEqual(signal_order_sides(self.connect,1,1),{})
 def test_missing_schema_is_unknown(self):
  with self.connect() as c:c.execute('DROP TABLE broker_proposals')
  self.assertEqual(signal_order_sides(self.connect,1,1),{})

class ActualSchemaTest(unittest.TestCase):
 def test_watch_id_differs_from_report_candidate(self):
  import app
  with tempfile.TemporaryDirectory() as directory:
   previous=app.DB;app.DB=str(Path(directory)/'db')
   try:
    app.init()
    with sqlite3.connect(app.DB) as c:
     c.execute("INSERT INTO hw_sessions(id,user_id,watch_id,is_test,candidate_id,purpose,status,request,digest,strategy,state,created,updated,next_due) VALUES(1,1,'watch-id',0,'report-candidate','test','ACTIVE',?,'d','{}','{}','x','x',0)",(json.dumps({'asset_id':'asset-1','portfolio_ids':[1]}),))
     event='hw-'+'a'*24
     c.execute("INSERT INTO hw_events(event_id,watch_row_id,event_type,severity,created,payload) VALUES(?,1,'BUY_SIGNAL','info','x','{}')",(event,))
     c.execute("INSERT INTO broker_proposals(user_id,fingerprint,report_id,candidate_id,kind,portfolio_id,payload,status,created,signal_event_id,intent_id,response) VALUES(1,'fp','@hotwatch','watch-id','direct',1,?,'sent',0,?,'i',?)",(json.dumps({'orders':[{'assetId':'asset-1','side':'BUY'}]}),event,json.dumps({'orderIntentId':'i','orderId':'o','status':'ACCEPTED'})))
    self.assertEqual(signal_order_sides(lambda:sqlite3.connect(app.DB),1,1),{'o':('BUY','asset-1')})
   finally:app.DB=previous
