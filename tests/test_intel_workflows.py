"""V2.2 synthetic acceptance scenarios. All databases are disposable."""
import copy,hashlib,json,sqlite3,tempfile,unittest
from unittest.mock import patch
import app,report_ingest,report_validation,mcp_reports,intel_workflows as flow,report_v2
from test_position_reports import full_positions

AT='2026-11-03T10:00:00Z'
def decision(status='AFVENT',at=AT):
 return {'status':status,'decided_at':at,'reason':'SYNTHETISK beslutning, ikke et råd','next_trigger':'Dokumenteret ny meddelelse','deadline':'2099-11-03T11:00:00Z','data_as_of':at,'source_ids':['synthetic-source'],'reactivation_reason':None,'buy_plan':None}
def merc_report(mode=False):
 d=full_positions('SYNTHETIC-MERC-BASE',AT);d['is_test']=mode;c=d['candidates'][0];c.update(ticker='MERC',company_name='SYNTHETISK MERC-ACCEPTTEST',decision=decision());p=d['positions'][0];p.update(ticker='MERC',candidate_id=c['candidate_id'],asset_id='synthetic-MERC',quantity='10',cost_basis={'amount':'70','currency':'USD'})
 d['orders']=[{'order_id':'synthetic-merc-stop','portfolio_id':p['portfolio_id'],'candidate_id':c['candidate_id'],'ticker':'MERC','status':'ACCEPTED','lifecycle':'pending','requested_quantity':'10','filled_quantity':'0','allocated':None,'as_of':AT,'source_ids':['synthetic-source'],'note':'SYNTHETISK; ingen ordre sendt','side':'SELL','order_type':'STOP','stop_price':{'amount':'6','currency':'USD'},'execution_source':'pluto','average_fill_price':None}]
 return d

def observation(report=None,oid='SYNTHETIC-MERC-OBS-1',at='2026-11-03T10:05:00Z'):
 r=report or merc_report();return {'observation_id':oid,'report_id':r['report_id'],'candidate_id':r['candidates'][0]['candidate_id'],'is_test':r['is_test'],'observed_at':at,'deadline':'2099-11-03T11:00:00Z','instrument':{'ticker':'MERC','exchange':'NASDAQ','asset_id':'synthetic-MERC'},'market':{'price':{'amount':'7.5','currency':'USD'},'price_at':at,'bid':{'amount':'7.4','currency':'USD'},'bid_at':at,'ask':{'amount':'7.6','currency':'USD'},'ask_at':at,'spread':{'amount':'0.2','currency':'USD'},'spread_percent':'2.6667','volume':'1000','volume_at':at,'volume_basis':'session cumulative · synthetic','intraday_percent':'1.5','momentum':'unknown','venue':'SYNTHETIC','feed_type':'synthetic fixture','delay_seconds':None,'verification':'verified','price_source':'pluto','source_ids':['synthetic-source']},'recent_trades':[],'decision':None,'next_trigger':'Syntetisk nyhedskontrol','position_ref':{'portfolio_id':'test-main','position_id':'test-main.TSLA'},'order_ids':['synthetic-merc-stop'],'position_action':None,'sources':copy.deepcopy(r['sources']),'note':'KUN SYNTETISK ACCEPTTEST I MIDLERTIDIG DATABASE. Ingen reel MERC-kurs eller handel.'}

class CandidateReportReads(unittest.TestCase):
    @staticmethod
    def measure(db, read):
        # Count actual UTF-8 text crossing SQLite's result boundary and the input
        # to Python's real JSON decoder. No timing or estimated report sizes.
        transferred = decoded = 0
        loads = json.loads

        def transfer(raw):
            nonlocal transferred
            transferred += len(raw)
            return raw.decode()

        def decode(raw):
            nonlocal decoded
            decoded += len(raw.encode())
            return loads(raw)

        factory = db.text_factory
        try:
            db.text_factory = transfer
            with patch.object(json, 'loads', decode):
                rows = read()
            return rows, transferred, decoded
        finally:
            db.text_factory = factory

    @staticmethod
    def original_endpoints(db, owner, mode, ids):
        query = ('SELECT r.payload,r.received FROM report_candidate_links l '
                 'JOIN ingested_reports r ON r.id=l.report_row_id '
                 'WHERE l.user_id=? AND l.is_test=? AND l.candidate_id=? ')
        rows = {}
        for cid in ids:
            args = (owner, mode, cid)
            latest = db.execute(query + 'ORDER BY l.generated DESC,r.id DESC LIMIT 1', args).fetchone()
            oldest = db.execute(query + 'ORDER BY l.generated,r.id LIMIT 1', args).fetchone()
            last, first = json.loads(latest['payload']), json.loads(oldest['payload'])
            candidate = next(x for x in last['candidates'] if x['candidate_id'] == cid)
            initial = next(x for x in first['candidates'] if x['candidate_id'] == cid)
            rows[cid] = (candidate, first['generated_at'], initial['market']['price'],
                         last['report_id'], latest['received'], last['generated_at'],
                         last.get('data_quality', {}).get('status', 'unknown'))
        return rows

    def setUp(self):
        db = sqlite3.connect(':memory:')
        self.db = db
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('CREATE TABLE users(id INTEGER PRIMARY KEY)')
        report_ingest.init(db)
        self.ids = [f'candidate-{i:02d}' for i in range(60)]
        for owner in range(1, 101):
            db.execute('INSERT INTO users VALUES(?)', (owner,))
            for mode in (False, True):
                # Interleaved insertion order exercises both timestamp and row-ID ties.
                for version, hour in enumerate((11, 10, 11, 10)):
                    at = f'2026-11-03T{hour}:00:00Z'
                    rid = f'shared-{int(mode)}-{version}'
                    members = self.ids if version == 2 else self.ids[:-1]
                    candidates = [
                        dict(candidate_id=cid, ticker=cid, market=dict(
                            verification='verified', as_of=at, price=dict(
                                amount=f'{owner}.{int(mode)}{version}{i:02d}', currency='DKK')))
                        for i, cid in enumerate(members)]
                    report = dict(report_id=rid, generated_at=at, candidates=candidates)
                    if mode:
                        report['data_quality'] = {'status': 'mixed'}
                    payload = flow.canonical(report)
                    epoch = flow.stamp(at).timestamp()
                    row_id = db.execute(
                        'INSERT INTO ingested_reports(user_id,is_test,report_id,received,payload,digest,generated_epoch,report_type) '
                        'VALUES(?,?,?,?,?,?,?,?)',
                        (owner, mode, rid, at, payload, hashlib.sha256(payload.encode()).hexdigest(),
                         epoch, 'radar')).lastrowid
                    db.executemany('INSERT INTO report_candidate_links VALUES(?,?,?,?,?)',
                                   ((owner, mode, cid, row_id, epoch) for cid in members))

    def test_shared_reports_reduce_transfer_and_decode_with_identical_endpoints(self):
        db, ids = self.db, self.ids
        fields = ('candidate', 'first_seen', 'first_price', 'report_id', 'received', 'generated_at', 'quality')
        for owner in range(1, 101):
            for mode in (False, True):
                with self.subTest(owner=owner, mode=mode):
                    expected, old_transfer, old_decode = self.measure(
                        db, lambda: self.original_endpoints(db, owner, mode, ids))
                    rows, transfer, decode = self.measure(
                        db, lambda: flow.candidates(db, owner, mode, include_history_market=False))
                    self.assertEqual([row['candidate']['candidate_id'] for row in rows], ids)
                    for cid, row in zip(ids, rows):
                        self.assertEqual(tuple(row[field] for field in fields), expected[cid])
                    self.assertLess(transfer, old_transfer)
                    self.assertLess(decode, old_decode)
                    # The last candidate has only one snapshot. Its opening price
                    # remains independent of its current price in the returned view.
                    self.assertIsNot(rows[-1]['first_price'], rows[-1]['candidate']['market']['price'])
                    self.assertEqual(flow.candidates(db, owner, mode, 'absent'), [])

    def test_inconsistent_link_cannot_supply_history_fallback_or_reset_membership(self):
        db = self.db
        def add_report(owner, mode, rid, cid, at, amount):
            market = dict(verification='verified', as_of=at,
                          price=dict(amount=amount, currency='DKK'))
            payload = flow.canonical(dict(report_id=rid, generated_at=at,
                                          candidates=[dict(candidate_id=cid, ticker=cid, market=market)]))
            epoch = flow.stamp(at).timestamp()
            row_id = db.execute(
                'INSERT INTO ingested_reports(user_id,is_test,report_id,received,payload,digest,generated_epoch,report_type) '
                'VALUES(?,?,?,?,?,?,?,?)',
                (owner, int(mode), rid, at, payload, hashlib.sha256(payload.encode()).hexdigest(),
                 epoch, 'radar')).lastrowid
            return row_id, epoch

        for mode in (False, True):
            with self.subTest(mode=mode):
                cid = 'candidate-00'
                expected = flow.candidates(db, 1, mode, cid)[0]['latest_verified_market']
                seen = flow.candidate_currentness(db, 1, mode, cid,
                    at=flow.stamp('2026-11-04T00:00:00Z'), report_fallback=True)
                for owner, foreign_mode in ((2, mode), (1, not mode)):
                    rid = f'bad-{int(mode)}-{owner}-{int(foreign_mode)}'
                    row_id, epoch = add_report(owner, foreign_mode, rid, cid,
                                               '2026-11-03T23:00:00Z', '999')
                    db.execute('INSERT INTO report_candidate_links VALUES(?,?,?,?,?)',
                               (1, int(mode), cid, row_id, epoch))
                self.assertEqual(flow.candidates(db, 1, mode, cid)[0]['latest_verified_market'], expected)
                self.assertEqual(flow.candidate_currentness(db, 1, mode, cid,
                    at=flow.stamp('2026-11-04T00:00:00Z'), report_fallback=True), seen)

        cid = 'new-after-reset'
        bad_id, bad_epoch = add_report(2, False, 'foreign-old', cid,
                                      '2026-11-03T09:00:00Z', '999')
        db.execute('INSERT INTO report_candidate_links VALUES(?,?,?,?,?)',
                   (1, 0, cid, bad_id, bad_epoch))
        self.assertEqual(flow.candidates(db, 1, False, cid), [])
        self.assertEqual(flow.candidate_currentness(db, 1, False, cid,
            at=flow.stamp('2026-11-04T00:00:00Z'), report_fallback=True)['status'], 'UNKNOWN')
        db.execute('INSERT INTO radar_resets VALUES(?,?,?)',
                   (1, bad_id, '2026-11-03T12:00:00Z'))
        own_id, own_epoch = add_report(1, False, 'own-new', cid,
                                      '2026-11-03T13:00:00Z', '10')
        db.execute('INSERT INTO report_candidate_links VALUES(?,?,?,?,?)',
                   (1, 0, cid, own_id, own_epoch))
        rows = flow.candidates(db, 1, False)
        self.assertIn(cid, [row['candidate']['candidate_id'] for row in rows])
        self.assertEqual([row for row in rows if row['candidate']['candidate_id'] == cid][0]['first_price']['amount'], '10')
        self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])


class Workflows(unittest.TestCase):
 def setUp(self):
  self.old=app.DB;self.temp=tempfile.TemporaryDirectory();app.DB=self.temp.name+'/db';app.init();app.create_user('test-password-long-enough');self.r=merc_report();report_ingest.save(app.connect,1,self.r)
 def tearDown(self):app.DB=self.old;self.temp.cleanup()
 def check(self,d):
  with app.connect() as c:return flow.validate_observation(d,c,1)
 def snapshot(self):
  with app.connect() as c:return list(c.iterdump())
 def test_radar_reset_hides_old_candidates_but_preserves_reports_and_new_ids(self):
  before=report_ingest.desk(app.connect,1);self.assertGreater(len(before['candidates']),0)
  result=report_ingest.reset_radar(app.connect,1);self.assertIn('reset_at',result)
  self.assertEqual(report_ingest.desk(app.connect,1)['candidates'],[])
  self.assertIsNotNone(report_ingest.item(app.connect,1,self.r['report_id'])['report'])
  newer=copy.deepcopy(self.r);newer['report_id']='SYNTHETIC-NEW-GENERATION';newer['candidates'][-1]['candidate_id']='synthetic-brand-new-candidate'
  report_ingest.save(app.connect,1,newer)
  candidates=report_ingest.desk(app.connect,1)['candidates']
  self.assertEqual([x['candidate']['candidate_id'] for x in candidates],['synthetic-brand-new-candidate'])
 def test_radar_marks_ticker_match_as_possible_position_without_claiming_identity(self):
  import portfolios,portfolio_data
  with app.connect() as c:
   portfolios.replace_pluto(c,1,[{'id':'portfolios:test-root','name':'Root','kind':'portfolio','can_trade':False}])
   pid=c.execute("SELECT id FROM portfolios WHERE external_id='portfolios:test-root'").fetchone()[0]
   payload={'source':'synthetic','observed':AT,'positions_complete':True,'positions':[{'kind':'holding','asset_id':'different-asset','ticker':'VRTX','quantity':'1'}],'accounts':[],'errors':[]}
   portfolio_data.save(c,1,pid,payload)
  matches=[x for x in report_ingest.desk(app.connect,1)['candidates'] if x['candidate']['ticker']=='VRTX']
  self.assertEqual(len(matches),1);self.assertTrue(matches[0]['possible_own_position']);self.assertFalse(matches[0]['has_confirmed_position'])
 def test_old_v1_v2_and_production_check_immutable(self):
  from test_report_delivery import synthetic
  d=synthetic(True);d['report_id']='escape-v2-production-check-001';report_ingest.save(app.connect,1,d)
  with app.connect() as c:before=tuple(c.execute('SELECT payload,digest FROM ingested_reports WHERE report_id=?',(d['report_id'],)).fetchone())
  app.init();flow.record(app.connect,1,observation(self.r))
  with app.connect() as c:self.assertEqual(before,tuple(c.execute('SELECT payload,digest FROM ingested_reports WHERE report_id=?',(d['report_id'],)).fetchone()))
  self.assertEqual(report_ingest.item(app.connect,1,d['report_id'],True)['report']['data'],d)
 def test_wait_is_active_reject_dormant_reactivation_requires_reason(self):
  self.assertTrue(any(x['candidate']['ticker']=='MERC' for x in report_ingest.desk(app.connect,1)['candidates']))
  rejected=copy.deepcopy(self.r);rejected.update(report_id='synthetic-rejected',generated_at='2026-11-03T10:10:00Z');rejected['candidates'][0]['decision']=decision('FRAVÆLG',rejected['generated_at']);report_ingest.save(app.connect,1,rejected)
  desk=report_ingest.desk(app.connect,1);self.assertFalse(any(x['candidate']['ticker']=='MERC' for x in desk['candidates']));self.assertEqual(desk['dormant_candidates'][0]['candidate']['candidate_id'],self.r['candidates'][0]['candidate_id'])
  again=copy.deepcopy(rejected);again.update(report_id='synthetic-reactivated',generated_at='2026-11-03T10:20:00Z');again['candidates'][0]['decision']=decision('AFVENT',again['generated_at']);self.assertIn('reactivation_evidence_required',{e['code'] for e in report_ingest.validation(app.connect,1,again)['errors']})
  again['candidates'][0]['decision']['reactivation_reason']='Syntetisk ny officiel katalysator';report_ingest.save(app.connect,1,again);self.assertEqual(len(report_ingest.desk(app.connect,1)['dormant_candidates']),0)
 def test_legacy_signal_does_not_override_documented_wait(self):
  new=copy.deepcopy(self.r);new.update(report_id='new-legacy-buy',generated_at='2026-11-03T10:30:00Z');del new['candidates'][0]['decision'];new['candidates'][0]['signal']='KØB';report_ingest.save(app.connect,1,new)
  c=next(x for x in report_ingest.desk(app.connect,1)['candidates'] if x['candidate']['ticker']=='MERC');self.assertEqual(c['decision']['status'],'AFVENT')
 def test_malformed_buy_plan_returns_diagnostics_without_crashing(self):
  d=copy.deepcopy(self.r);d['candidates'][0]['decision']['buy_plan']={'amount_dkk':['bad']};checked=report_ingest.validation(app.connect,1,d);self.assertFalse(checked['valid']);self.assertIn('candidates[0].decision.buy_plan.amount_dkk',{e['path'] for e in checked['errors']})
 def test_buy_requires_complete_plan_and_dkk(self):
  d=copy.deepcopy(self.r);d['report_id']='buy';d['candidates'][0]['decision']['status']='KØB';self.assertFalse(report_ingest.validation(app.connect,1,d)['valid'])
  plan={'max_limit_price':{'amount':'7','currency':'USD'},'amount_dkk':{'amount':'500','currency':'DKK'},'horizon':'2 dage','expires_at':'2026-11-03T11:00:00Z','risk_budget':{'amount':'50','currency':'DKK'},'upside':'10% syntetisk','downside':'5% syntetisk','exit_method':'Syntetisk exitregel','approval':'awaiting_approval'};d['candidates'][0]['decision'].update(buy_plan=plan,decided_at='2026-11-03T10:01:00Z');d['generated_at']='2026-11-03T10:01:00Z';self.assertTrue(report_ingest.validation(app.connect,1,d)['valid']);plan['amount_dkk']['currency']='USD';self.assertFalse(report_ingest.validation(app.connect,1,d)['valid'])
 def test_same_decision_time_conflicts_and_identical_events_deduplicate(self):
  d=copy.deepcopy(self.r);d['report_id']='repeat-decision';report_ingest.save(app.connect,1,d)
  with app.connect() as c:self.assertEqual(c.execute('SELECT count(*) FROM candidate_decision_events').fetchone()[0],1)
  d['report_id']='conflict-decision';d['candidates'][0]['decision']['reason']='changed';self.assertIn('decision_conflict',{e['code'] for e in report_ingest.validation(app.connect,1,d)['errors']})
 def test_candidate_omitted_from_new_report_remains_active(self):
  new=copy.deepcopy(self.r);new.update(report_id='omitted',generated_at='2026-11-03T10:30:00Z');new['candidates']=[]
  report_ingest.save(app.connect,1,new);self.assertTrue(any(x['candidate']['ticker']=='MERC' for x in report_ingest.desk(app.connect,1)['candidates']))
 def test_review_queue_exposes_expired_assessments_without_creating_decisions(self):
  cid=self.r['candidates'][0]['candidate_id'];d=copy.deepcopy(self.r)
  d['report_id']='synthetic-overdue';d['generated_at']='2026-11-03T10:10:00Z'
  d['candidates'][0]['decision']=decision(at=d['generated_at']);d['candidates'][0]['decision']['deadline']='2026-11-03T11:00:00Z'
  report_ingest.save(app.connect,1,d)
  with app.connect() as c:
   before=c.execute('SELECT count(*) FROM candidate_decision_events').fetchone()[0]
  queue=flow.watch(app.connect,1)['review_queue'];item=next(x for x in queue if x['candidate_id']==cid)
  self.assertEqual(item['status'],'COLD');self.assertEqual(item['assessed_at'],'2026-11-03T10:10:00+00:00')
  with app.connect() as c:self.assertEqual(c.execute('SELECT count(*) FROM candidate_decision_events').fetchone()[0],before)
  fresh=copy.deepcopy(d);fresh['report_id']='synthetic-new-review';fresh['generated_at']='2026-11-03T10:20:00Z';fresh['candidates'][0]['decision']=decision(at=fresh['generated_at'])
  report_ingest.save(app.connect,1,fresh)
  self.assertNotIn(cid,[x['candidate_id'] for x in flow.watch(app.connect,1)['review_queue']])
 def test_review_queue_excludes_explicit_rejection_and_keeps_missing_data_distinct(self):
  def row(cid,status,reason=None,decision_status='AFVENT',life='WAITING_TRIGGER'):
   return {'candidate':{'candidate_id':cid,'ticker':cid},'currentness':{'status':status,'reason':reason,'deadline':None,'assessed_at':None},'decision':{'status':decision_status},'lifecycle':{'status':life}}
  overdue=row('overdue','COLD','Udgået vurdering');overdue['currentness']['deadline']='2026-11-03T11:00:00Z'
  registry=[row('missing','REPORT_ONLY','Tidsstemplet vurdering mangler'),row('rejected','COLD','fravalgt','FRAVÆLG'),row('archived','COLD','frist udløbet · revurdering mangler',life='ARCHIVED'),row('current','CURRENT'),overdue]
  self.assertEqual([x['candidate_id'] for x in flow.review_queue(registry)],['overdue','missing'])
 def test_review_queue_orders_actual_times_across_offsets_and_stable_ties(self):
  def item(cid,deadline,status='REVIEW_DUE'):
   return {'candidate':{'candidate_id':cid,'ticker':cid},'currentness':{'status':status,'deadline':deadline},'decision':{'status':'AFVENT'},'lifecycle':{}}
  registry=[item('later','2026-11-12T09:00:00+00:00'),item('tie-b','2026-11-12T10:00:00+02:00'),item('tie-a','2026-11-12T08:00:00Z'),item('missing',None,'REPORT_ONLY')]
  self.assertEqual([r['candidate_id'] for r in flow.review_queue(registry)],['tie-a','tie-b','later','missing'])
 def test_hot_watch_merc_timeline_no_duplicate_candidates_or_mutated_reports(self):
  before=copy.deepcopy(self.r);a=observation(self.r);self.assertEqual(flow.record(app.connect,1,a)[0],201);self.assertTrue(flow.record(app.connect,1,a)[1]['duplicate'])
  b=observation(self.r,'SYNTHETIC-MERC-OBS-2','2026-11-03T10:10:00Z');b['market']['price']['amount']='8';b['market']['spread']['amount']='0.1';b['market']['ask']['amount']='7.5';b['market']['volume']='1400';b['market']['momentum']='accelerating';b['position_action']={'action':'SÆLG','reason':'Syntetisk salgsbeslutning; ikke udført','assessed_at':b['observed_at'],'source_ids':['synthetic-source']};flow.record(app.connect,1,b)
  groups=flow.watch(app.connect,1)['groups'];self.assertEqual(len(groups),1);g=groups[0];self.assertEqual(len(g['observations']),2);self.assertEqual(g['observations'][0]['changes']['price']['amount'],'0.5');self.assertEqual(g['observations'][0]['changes']['volume'],'400');self.assertEqual(g['orders'][0]['filled_quantity'],'0');self.assertIn('ingen bekræftet fyldning',g['orders'][0]['display_status']);self.assertEqual(g['positions'][0]['quantity'],'10');self.assertEqual(report_ingest.latest(app.connect,1)['report']['data'],before)
  with app.connect() as c:self.assertEqual(c.execute('SELECT count(DISTINCT candidate_id) FROM report_candidate_links').fetchone()[0],12)
 def test_observation_conflict_atomic_and_account_mode_isolated(self):
  d=observation(self.r);flow.record(app.connect,1,d);before=self.snapshot();d['note']='changed';self.assertEqual(flow.record(app.connect,1,d)[0],409);self.assertEqual(before,self.snapshot());self.assertEqual(flow.watch(app.connect,1,True)['groups'],[]);self.assertEqual(flow.watch(app.connect,2)['groups'],[])
  d['is_test']=True;self.assertIn('unknown_reference',{e['code'] for e in self.check(d)['errors']})
 def test_validation_is_select_only_all_structural_errors(self):
  d=observation(self.r);del d['market']['price_at'];d['market']['volume']=3;d['market']['delay_seconds']=-1;before=self.snapshot();v=self.check(d);self.assertFalse(v['valid']);self.assertGreaterEqual(len(v['errors']),3);self.assertEqual(before,self.snapshot())
 def test_invalid_references_and_unknown_data(self):
  d=observation(self.r);d['order_ids']=['missing'];d['position_ref']['portfolio_id']='other';d['market']['source_ids']=['missing'];self.assertGreaterEqual(len(self.check(d)['errors']),3)
  d=observation(self.r);m=d['market'];m.update({k:None for k in ['price','price_at','bid','bid_at','ask','ask_at','spread','spread_percent','volume','volume_at','intraday_percent']});m.update(verification='unknown',source_ids=[]);self.assertTrue(self.check(d)['valid']);flow.record(app.connect,1,d);self.assertIsNone(flow.watch(app.connect,1)['groups'][0]['observations'][0]['changes']['price'])
 def test_quantity_authority_and_order_lifecycle(self):
  o=copy.deepcopy(self.r['orders'][0]);self.assertIn('ingen bekræftet fyldning',flow.order_state(o));o.update(lifecycle='filled',filled_quantity='0');self.assertNotEqual(flow.order_state(o),'Fuldt udført');o.update(lifecycle='partial',filled_quantity='4');self.assertEqual(flow.order_state(o),'Delvist udført');o.update(lifecycle='filled',filled_quantity='10',status='FILLED');self.assertEqual(flow.order_state(o),'Fuldt udført');o.update(filled_quantity='0',status='EXPIRED');self.assertEqual(flow.order_state(o),'Udløbet')
 def test_consolidation_requires_identical_times_currency_and_method(self):
  r=copy.deepcopy(self.r);root,ai=r['portfolios'];root.update(value={'amount':'1000','currency':'DKK'},includes_collections=True,valuation_method='same-provider');ai.update(value={'amount':'200','currency':'DKK'},valuation_method='same-provider');p=flow.account_projection({'data':r});self.assertEqual(p['main_ex_ai']['amount'],'800');self.assertEqual(p['root']['value']['amount'],'1000')
  for field,value in [('valuation_method',None),('as_of','2026-11-03T09:59:00Z'),('value',{'amount':'200','currency':'USD'})]:
   bad=copy.deepcopy(r);bad['portfolios'][1][field]=value;self.assertIsNone(flow.account_projection({'data':bad})['main_ex_ai'])
 def test_delivery_requires_actual_readback_and_payload_unchanged(self):
  with app.connect() as c:
   row=c.execute('SELECT * FROM ingested_reports').fetchone();self.assertEqual(flow.delivery(c,row['id'])['status'],'stored');before=(row['payload'],row['digest'])
  report_ingest.item(app.connect,1,self.r['report_id'],record_readback=True)
  with app.connect() as c:self.assertEqual(flow.delivery(c,row['id'])['status'],'readback_verified');self.assertEqual(before,tuple(c.execute('SELECT payload,digest FROM ingested_reports').fetchone()))
 def test_coverage_and_schema_match(self):
  d=copy.deepcopy(self.r);d['report_id']='coverage';d['summary']['regions']=[{'region':r,'summary':'SYNTHETISK','source_ids':['synthetic-source'],'coverage':{'exchanges':[],'status':'IKKE KØRT','screening_count':None,'data_at':None,'news_checked_at':None,'new_signals':None,'pluto_verified':None,'excluded':None,'gaps':['Syntetisk dækningshul'],'basis':'unknown'}} for r in ['Europa / Norden','USA / Canada','Asien / Stillehav','Råvarer / Metaller']];self.assertTrue(report_ingest.validation(app.connect,1,d)['valid']);d['summary']['regions'][0]['coverage']['screening_count']=-1;self.assertFalse(report_ingest.validation(app.connect,1,d)['valid'])
 def test_verified_price_retained_when_later_observation_is_unknown(self):
  flow.record(app.connect,1,observation(self.r));unknown=observation(self.r,'synthetic-unknown','2026-11-03T10:10:00Z');m=unknown['market'];m.update({k:None for k in ['price','price_at','bid','bid_at','ask','ask_at','spread','spread_percent','volume','volume_at','intraday_percent']});m.update(verification='unknown',source_ids=[]);flow.record(app.connect,1,unknown)
  with app.connect() as c:record=flow.candidates(c,1,False,self.r['candidates'][0]['candidate_id'])[0]
  self.assertEqual(record['last_seen'],unknown['observed_at']);self.assertEqual(record['latest_verified_market']['price']['amount'],'7.5');self.assertEqual(record['latest_verified_market']['as_of'],'2026-11-03T10:05:00Z')
 def test_asset_identity_spread_and_future_evidence_rejected(self):
  d=observation(self.r);d['instrument']['asset_id']='wrong-asset';d['market']['spread']['amount']='0.1';d['market']['price_at']='2026-11-03T12:00:00Z';codes={e['code'] for e in self.check(d)['errors']};self.assertTrue({'identity_mismatch','inconsistent_spread','future_evidence'}<=codes)
 def test_mcp_contracts_scopes_and_no_broker_access(self):
  identity={'user_id':1,'scope':'reports:read reports:write'};args=observation(self.r)
  with patch('mcp_client.MCP',side_effect=AssertionError('Broker must not be accessed')):
   result=mcp_reports.rpc(app.connect,identity,{'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'record_hot_watch','arguments':args}})[1]['result'];self.assertFalse(result['isError']);self.assertTrue(result['structuredContent']['ok'])
  names={t['name'] for t in mcp_reports.tools('reports:read')};self.assertIn('get_hot_watch',names);self.assertNotIn('record_hot_watch',names)

class OrderQuantities(unittest.TestCase):
 def test_order_state_requires_report_quantity_format(self):
  order = dict(status='FILLED', lifecycle='filled', filled_quantity='1', requested_quantity='1')
  for field in ('filled_quantity', 'requested_quantity'):
   for value in ('NaN', 'sNaN', 'Infinity', '-Infinity', '-1', '1e0', ' 1', '1_0',
                 '9' * 19, '0.' + '1' * 13, True, 1, 1.0, [], {}):
    with self.subTest(field=field, value=value):
     expected = 'Ukendt status' if field == 'filled_quantity' else 'Fyldning oplyst · slutstatus ukendt'
     self.assertEqual(flow.order_state({**order, field: value}), expected)
  for filled, requested, status, expected in (
      (None, '1', 'CANCELLED', 'Annulleret'),
      ('0', '1', 'EXPIRED', 'Udløbet'),
      ('NaN', '1', 'REJECTED', 'Afvist'),
      ('1', None, 'FILLED', 'Fyldning oplyst · slutstatus ukendt'),
      ('0.5', 'NaN', 'ACCEPTED', 'Fyldning oplyst · slutstatus ukendt'),
      ('0.5', True, 'CANCELLED', 'Fyldning oplyst · slutstatus ukendt'),
      ('0.5', '1e0', 'EXPIRED', 'Fyldning oplyst · slutstatus ukendt'),
      ('999999999999999999.000000000001', '999999999999999999.000000000002', 'CANCELLED', 'Delvist udført'),
      ('1.000000000000', '1', 'FILLED', 'Fuldt udført')):
   with self.subTest(filled=filled, requested=requested, status=status):
    self.assertEqual(flow.order_state(dict(order, filled_quantity=filled, requested_quantity=requested,
                                           status=status)), expected)

 def test_watch_projects_archived_order_quantities_without_changing_evidence(self):
  report = merc_report(mode=True)
  template = report['orders'][0]
  cases = [
      ('nan', 'NaN', '1', 'EXPIRED', 'Udløbet'),
      ('infinite', 'Infinity', 'Infinity', 'FILLED', 'Ukendt status'),
      ('boolean', True, '1', 'ACCEPTED', 'Accepteret / aktiv · ingen bekræftet fyldning'),
      ('partial', '0.5', '1', 'CANCELLED', 'Delvist udført'),
      ('unknown_requested', '0.5', 'NaN', 'ACCEPTED', 'Fyldning oplyst · slutstatus ukendt'),
      ('full', '1.00', '1', 'FILLED', 'Fuldt udført'),
  ]
  report['orders'] = [dict(template, order_id=oid, filled_quantity=filled, requested_quantity=requested,
                           status=status, lifecycle='filled') for oid, filled, requested, status, _ in cases]
  # Seed a historical payload directly in the disposable DB, bypassing current ingest validation.
  payload = flow.canonical(report)
  c = sqlite3.connect(':memory:')
  self.addCleanup(c.close)
  c.row_factory = sqlite3.Row
  report_ingest.init(c)
  with c:
   c.execute('INSERT INTO ingested_reports(user_id,report_id,received,payload,digest,is_test,generated_epoch,report_type) '
             'VALUES(?,?,?,?,?,?,?,?)', (1, report['report_id'], AT, payload, hashlib.sha256(payload.encode()).hexdigest(),
                                         1, flow.stamp(AT).timestamp(), report['report_type']))
  observed = observation(report)
  observed['order_ids'] = [order['order_id'] for order in report['orders']]
  self.assertEqual(flow.record(lambda: c, 1, observed)[0], 201)
  before = c.total_changes
  orders = flow.watch(lambda: c, 1, is_test=True)['groups'][0]['orders']
  displayed = {o['order_id']: o for o in orders}
  for order, case in zip(report['orders'], cases):
   self.assertEqual(displayed[order['order_id']], dict(order, display_status=case[-1], report_id=report['report_id']))
  self.assertEqual(c.total_changes, before)

class HotWatchHTTP(unittest.TestCase):
 def setUp(self):
  import test_mcp_reports
  self.http=test_mcp_reports.McpReports();self.http.setUp();self.r=merc_report();report_ingest.save(app.connect,1,self.r)
 def tearDown(self):self.http.tearDown()
 def test_http_auth_csrf_owner_and_category(self):
  d=observation(self.r);self.assertEqual(self.http.request('/api/reports/hot-watch',d)[0],401);auth=self.http.login();self.assertEqual(self.http.request('/api/reports/hot-watch',d,{'Cookie':auth['Cookie']})[0],403);status,receipt,_=self.http.request('/api/reports/hot-watch',d,auth);self.assertEqual(status,201);self.assertTrue(receipt['ok'])
  self.assertEqual(self.http.request('/api/reports/hot-watch',None)[0],401)
  status,result,_=self.http.request('/api/reports/hot-watch?is_test=false',None,auth);self.assertEqual(status,200);self.assertEqual(len(result['groups']),1)
  self.assertEqual(self.http.request('/api/reports/hot-watch?is_test=true',None,auth)[1]['groups'],[]);self.assertEqual(self.http.request('/api/reports/hot-watch?is_test=bad',None,auth)[0],400)
 def test_hotwatch_error_is_safe_and_visible_in_existing_engine_status(self):
  import hotwatch_engine
  auth=self.http.login()
  with patch('intel_workflows.watch',side_effect=RuntimeError('private-token-never-log')):
   status,body,_=self.http.request('/api/reports/hot-watch?is_test=false',None,auth)
  self.assertEqual(status,500);self.assertNotIn('private-token',str(body))
  data=hotwatch_engine.sync(app.connect,1,False,summary_only=True)
  events=data['supervisor_events'];self.assertTrue(any(x['event']=='site_hotwatch' for x in events));self.assertNotIn('private-token',str(events))
 def test_radar_reset_requires_session_csrf_and_explicit_action(self):
  path='/api/reports/reset-radar';self.assertEqual(self.http.request(path,{'confirm':True})[0],401)
  auth=self.http.login();self.assertEqual(self.http.request(path,{'confirm':True},{'Cookie':auth['Cookie']})[0],403)
  self.assertEqual(self.http.request(path,{},auth)[0],400);self.assertGreater(len(report_ingest.desk(app.connect,1)['candidates']),0)
  self.assertEqual(self.http.request(path,{'confirm':True},auth)[0],200);self.assertEqual(report_ingest.desk(app.connect,1)['candidates'],[])
 def test_mcp_receive_readback_and_immutable_conflict(self):
  _,tokens,_=self.http.granted();d=observation(self.r);result=self.http.call(tokens['access_token'],'record_hot_watch',d)[1]['result'];self.assertFalse(result['isError']);self.assertEqual(self.http.call(tokens['access_token'],'get_hot_watch',{'is_test':False})[1]['result']['structuredContent']['groups'][0]['observations'][0]['data'],d)
  before=self.snapshot();d['note']='Changed';result=self.http.call(tokens['access_token'],'record_hot_watch',d)[1]['result'];self.assertTrue(result['isError']);self.assertIn('observation_id_conflict',{e['code'] for e in result['structuredContent']['errors']})
  with app.connect() as c:self.assertEqual(c.execute('SELECT count(*) FROM hot_watch_observations').fetchone()[0],1)
 def test_mcp_candidate_journal_without_observations_survives_omission(self):
  _,tokens,_=self.http.granted();token=tokens['access_token'];d=merc_report(True);d['report_id']='journal-only-report-1';d['candidates']=d['candidates'][:2];d['positions']=[];d['orders']=[];d['journal']=[]
  for index,candidate in enumerate(d['candidates']):candidate['candidate_id']='journal-only-candidate-'+str(index)
  a,b=[x['candidate_id'] for x in d['candidates']]
  for index,candidate in enumerate(d['candidates']):candidate['lifecycle']={'status':'HOT_WATCH' if index==0 else 'WAITING_TRIGGER','changed_at':d['generated_at'],'reason':'Syntetisk journaltest','source_ids':['synthetic-source'],'trade_cycle_id':'synthetic-cycle-'+str(index)}
  def call(name,args):return self.http.call(token,name,args)[1]['result']
  self.assertTrue(call('validate_report',d)['structuredContent']['valid']);self.assertFalse(call('send_report',d)['isError'])
  newer=copy.deepcopy(d);newer.update(report_id='journal-only-report-2',generated_at='2026-11-03T10:01:00Z');newer['candidates']=newer['candidates'][:1];newer['candidates'][0]['lifecycle'].update(status='WAITING_TRIGGER',changed_at=newer['generated_at'],reason='Syntetisk ændring')
  self.assertFalse(call('send_report',newer)['isError']);self.assertTrue(call('send_report',newer)['structuredContent']['duplicate'])
  read=call('get_hot_watch',{'candidate_id':a,'is_test':True})['structuredContent'];self.assertEqual(read['groups'],[]);self.assertEqual(read['candidate']['lifecycle']['status'],'WAITING_TRIGGER');self.assertEqual(read['candidate']['candidate']['candidate_id'],a)
  self.assertTrue({'HOT_WATCH','WAITING_TRIGGER'}<={e['status'] for e in read['lifecycle_history']['events']})
  omitted=call('get_hot_watch',{'candidate_id':b,'is_test':True})['structuredContent'];self.assertIsNotNone(omitted['candidate']);self.assertEqual(omitted['candidate']['lifecycle']['status'],'WAITING_TRIGGER');self.assertTrue(omitted['lifecycle_history']['events'])
  first=call('get_hot_watch',{'candidate_id':a,'is_test':True,'limit':1})['structuredContent']['lifecycle_history'];self.assertIsNotNone(first['next_cursor'])
  second=call('get_hot_watch',{'candidate_id':a,'is_test':True,'limit':1,'before':first['next_cursor']})['structuredContent']['lifecycle_history'];self.assertNotEqual(first['events'][0]['event_id'],second['events'][0]['event_id'])
  wrong_mode=call('get_hot_watch',{'candidate_id':a,'is_test':False})['structuredContent'];self.assertIsNone(wrong_mode['candidate']);self.assertEqual(wrong_mode['lifecycle_history']['events'],[])
  for args in [{'candidate_id':a,'limit':True},{'candidate_id':a,'before':'invalid'},{'candidate_id':a,'limit':101},{'candidate_id':''},{'limit':1}]:self.assertTrue(call('get_hot_watch',args)['isError'])
  _,read_tokens,_=self.http.granted('reports:read');readonly=self.http.call(read_tokens['access_token'],'get_hot_watch',{'candidate_id':b,'is_test':True})[1]['result'];self.assertEqual(readonly['structuredContent']['candidate']['candidate']['candidate_id'],b)
  other=mcp_reports.rpc(app.connect,{'user_id':999,'scope':'reports:read'},{'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':'get_hot_watch','arguments':{'candidate_id':a,'is_test':True}}})[1]['result']['structuredContent'];self.assertIsNone(other['candidate']);self.assertEqual(other['lifecycle_history']['events'],[])
 def snapshot(self):
  with app.connect() as c:return list(c.iterdump())
