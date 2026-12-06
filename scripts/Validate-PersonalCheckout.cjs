// Solo restricciones/proyecciones SQLite en memoria. Nunca Python ni datos reales.
const fs=require('node:fs'), assert=require('node:assert/strict');
const {DatabaseSync}=require('node:sqlite');
const db=new DatabaseSync(':memory:');let checks=0;
const check=fn=>{fn();checks++;};
try {
 db.exec('PRAGMA foreign_keys=ON; BEGIN IMMEDIATE');
 for(const name of ['schema','restock','notifications','operational_chats','legacy_recipients','catalog_cache','storefront',
                   'wallet','payment_attempts','checkout','purchase_jobs','personal_pay_reviews','personal_pay_amounts'])
   db.exec(fs.readFileSync(`jv_supply/db/${name}.sql`,'utf8'));
 db.exec("INSERT INTO users(telegram_id,first_name) VALUES(101,'Synthetic'),(202,'Synthetic'),(999,'Synthetic admin')");
 const a='a'.repeat(32),b='b'.repeat(32),c='c'.repeat(32),scope='d'.repeat(64);
 function create(id,owner,units){
   db.prepare("INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at) VALUES(?,?,'binance_pay','checkout',?,800,2,'USD',?,1000,1900)").run(id,owner,'f'.repeat(24),id);
   db.prepare('INSERT INTO checkout_items VALUES(?,?,?,?,?,?,?,?,?,?)').run(id,'f'.repeat(24),'canboso','synthetic','Synthetic',1,'8','6.15','USD','account');
   db.prepare('INSERT INTO personal_pay_amounts(attempt_id,user_id,account_scope,amount_micros,base_micros,precision,created_at,expires_at) VALUES(?,?,?,?,8000000,6,1000,1900)').run(id,owner,scope,units);
   db.prepare("INSERT INTO payment_bindings VALUES(?,'binance_pay',?,'USDT','binance_pay','70000001','',?,6)").run(id,id,''+units);
 }
 create(a,101,8000000);create(b,202,8000001);create(c,101,8000002);
 const snapshot=()=>Object.fromEntries(['users','payment_attempts','payment_bindings','personal_pay_amounts','orders','wallet_movements'].map(t=>[t,db.prepare('SELECT * FROM '+t).all()]));
 const before=snapshot(),ddl=fs.readFileSync('jv_supply/db/personal_pay_state.sql','utf8');
 db.exec(ddl);
 check(()=>assert.deepEqual(before,snapshot()));
 check(()=>db.exec(ddl));
 const state=id=>db.prepare('SELECT state FROM personal_pay_state WHERE attempt_id=?').get(id).state;
 check(()=>assert.equal(state(a),'PENDING'));
 check(()=>assert.throws(()=>db.exec("UPDATE personal_pay_state SET state='VERIFIED'")));
 db.prepare("UPDATE payment_attempts SET status='verifying' WHERE id=?").run(a);
 check(()=>assert.equal(state(a),'CHECKING'));
 check(()=>assert.throws(()=>db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(a)));
 const evidence=db.prepare('INSERT INTO personal_pay_candidate_evidence VALUES(?,?,?,?,?,?)');
 check(()=>assert.throws(()=>evidence.run(b,'SYNTHETIC_TX','e'.repeat(64),1001000,'official_field',1001)));
 db.prepare("UPDATE personal_pay_amounts SET state='observed',reason='buyer_attribution_not_proven',transaction_key='SYNTHETIC_TX' WHERE attempt_id=?").run(a);
 evidence.run(a,'SYNTHETIC_TX','e'.repeat(64),1001000,'official_field',1001);
 check(()=>assert.equal(db.prepare('SELECT COUNT(*) n FROM payment_receipts').get().n,0));
 check(()=>assert.equal(db.prepare('SELECT COUNT(*) n FROM purchase_jobs').get().n,0));
 check(()=>assert.throws(()=>db.exec("UPDATE personal_pay_candidate_evidence SET received_at_ms=1002000")));
 check(()=>assert.throws(()=>db.exec('DELETE FROM personal_pay_candidate_evidence')));
 db.prepare("UPDATE payment_attempts SET status='pending' WHERE id=?").run(a);
 check(()=>assert.equal(state(a),'PENDING'));
 db.prepare("UPDATE personal_pay_amounts SET state='review',reason='candidate_evidence_changed' WHERE attempt_id=?").run(a);
 check(()=>assert.equal(state(a),'AMBIGUOUS'));
 db.prepare("UPDATE payment_attempts SET status='verifying' WHERE id=?").run(a);
 check(()=>assert.equal(state(a),'CHECKING'));
 db.prepare("UPDATE personal_pay_amounts SET state='observed',reason='buyer_attribution_not_proven' WHERE attempt_id=?").run(a);
 db.exec('SAVEPOINT authorize');
 db.prepare("INSERT INTO payment_receipts VALUES(?,'binance_pay','SYNTHETIC_TX',?,1002,999,'simulation')").run(a,'f'.repeat(64));
 db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(a);
 check(()=>assert.equal(state(a),'VERIFIED'));
 check(()=>assert.equal(db.prepare('SELECT COUNT(*) n FROM purchase_jobs').get().n,1));
 db.exec('ROLLBACK TO authorize; RELEASE authorize');
 check(()=>assert.equal(state(a),'CHECKING'));
 check(()=>assert.equal(db.prepare('SELECT COUNT(*) n FROM purchase_jobs').get().n,0));
 db.prepare("UPDATE payment_attempts SET status='expired' WHERE id=?").run(b);
 check(()=>assert.equal(state(b),'EXPIRED'));
 db.prepare("UPDATE payment_attempts SET status='cancelled' WHERE id=?").run(c);
 check(()=>assert.equal(state(c),'FAILED'));
 check(()=>assert.equal(db.prepare('SELECT COUNT(*) n FROM wallet_movements').get().n,0));
 check(()=>assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(),[]));
 // Compatibilidad con los fixtures anteriores que recrean el DDL de importes.
 db.exec('SAVEPOINT legacy_fixture; DROP TABLE personal_pay_candidate_evidence; DROP TABLE personal_pay_amounts');
 check(()=>db.exec(fs.readFileSync('jv_supply/db/personal_pay_amounts.sql','utf8')));
 db.exec('ROLLBACK TO legacy_fixture; RELEASE legacy_fixture');
 db.exec('COMMIT');
 console.log(JSON.stringify({sqlite_in_memory_checks_passed:checks,python_tests_executed:0}));
}finally{db.close();}
