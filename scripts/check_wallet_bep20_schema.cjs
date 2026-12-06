// Complemento SQLite en memoria. No abre la base comercial ni sustituye unittest.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { DatabaseSync } = require('node:sqlite');
const root = path.resolve(__dirname, '..', 'jv_supply', 'db');
const sql = name => fs.readFileSync(path.join(root,name+'.sql'),'utf8');
const payment = sql('payment_attempts');
const before = payment.replaceAll("('binance_pay','usdt_bep20','wallet')","('binance_pay','usdt_bep20')");
const db = new DatabaseSync(':memory:');
let checks=0;
function check(fn) { fn(); checks++; }
for(const name of ['schema','storefront','wallet']) db.exec(sql(name));
db.exec(before);
for(const name of ['checkout','purchase_jobs','personal_pay_reviews','personal_pay_amounts','personal_pay_state']) db.exec(sql(name));
db.exec("PRAGMA foreign_keys=ON; INSERT INTO users(telegram_id,first_name) VALUES(101,'Sintetico'),(202,'Sintetico'),(999,'Pruebas');");
function attempt(id,method='binance_pay',user=101) {
 db.prepare(`INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at)
 VALUES(?,?,?,'checkout',?,800,2,'USD',?,1000,1600)`).run(id,user,method,'a'.repeat(24),id);
}
const legacy='a'.repeat(32);
attempt(legacy);
db.prepare("INSERT INTO checkout_items VALUES(?,?,'canboso','original','Producto',1,'8.00','6.00','USD',NULL)").run(legacy,'a'.repeat(24));
db.prepare("INSERT INTO payment_bindings VALUES(?,'binance_pay',?,'USD','binance_pay','demo','', '800',2)").run(legacy,legacy);
db.prepare("UPDATE payment_attempts SET status='verifying' WHERE id=?").run(legacy);
db.prepare("INSERT INTO payment_receipts VALUES(?,'binance_pay','OLD-TX',?,1001,999,'simulation')").run(legacy,'f'.repeat(64));
db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(legacy);
const preserved=['payment_attempts','payment_bindings','payment_events','payment_receipts','checkout_items','purchase_jobs'];
const snapshot = () => Object.fromEntries(preserved.map(table=>[table,db.prepare('SELECT * FROM '+table).all()]));
const original=snapshot();
db.exec('PRAGMA foreign_keys=OFF; BEGIN IMMEDIATE;');
try {
 for(const table of ['payment_attempts','payment_bindings']) {
  const triggers=db.prepare("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=?").all(table);
  const start=payment.indexOf('CREATE TABLE IF NOT EXISTS '+table+' (');
  const end=payment.indexOf('\n);',start)+3;
  db.exec('CREATE TEMP TABLE migrate_wallet_rows AS SELECT * FROM '+table);
  db.exec('DROP TABLE '+table);
  db.exec(payment.slice(start,end));
  db.exec('INSERT INTO '+table+' SELECT * FROM temp.migrate_wallet_rows; DROP TABLE temp.migrate_wallet_rows;');
  for(const trigger of triggers) db.exec(trigger.sql);
 }
 db.exec(payment);
 db.exec(sql('wallet_bep20'));
 check(()=>assert.deepEqual(snapshot(),original));
 check(()=>assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(),[]));
 db.exec('PRAGMA user_version=16; COMMIT; PRAGMA foreign_keys=ON;');
} catch(error) {db.exec('ROLLBACK');throw error;}
check(()=>assert.equal(db.prepare('PRAGMA integrity_check').get().integrity_check,'ok'));
const wallet='b'.repeat(32), one='c'.repeat(32), two='d'.repeat(32);
check(()=>attempt(wallet,'wallet'));
check(()=>assert.throws(()=>db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(wallet)));
attempt(one,'usdt_bep20');attempt(two,'usdt_bep20',202);
const address='0x'+'1'.repeat(40), tx='0x'+'e'.repeat(64);
check(()=>db.prepare("INSERT INTO bep20_deposits VALUES(?,101,?,'8000000000000000000','simulation')").run(one,address));
check(()=>assert.throws(()=>db.prepare("INSERT INTO bep20_deposits VALUES(?,202,?,'8000000000000000000','simulation')").run(two,address)));
check(()=>assert.throws(()=>db.prepare('UPDATE bep20_deposits SET recipient=NULL WHERE attempt_id=?').run(one)));
check(()=>assert.throws(()=>db.prepare('DELETE FROM bep20_deposits WHERE attempt_id=?').run(one)));
check(()=>assert.throws(()=>db.prepare("INSERT INTO bep20_deposits VALUES(?,101,NULL,NULL,'unconfigured')").run(two)));
check(()=>db.prepare("INSERT INTO bep20_deposits VALUES(?,202,NULL,NULL,'unconfigured')").run(two));
check(()=>db.prepare('INSERT INTO bep20_tx_claims VALUES(?,?)').run(one,tx));
check(()=>assert.throws(()=>db.prepare('INSERT INTO bep20_tx_claims VALUES(?,?)').run(one,tx)));
check(()=>assert.throws(()=>db.prepare('INSERT INTO wallet_payment_links VALUES(?,?)').run(wallet,'f'.repeat(32))));
check(()=>assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(),[]));
check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM wallet_movements').get().n,0));
const debit='1'.repeat(32), credit='2'.repeat(32), refund='3'.repeat(32);
db.exec('BEGIN IMMEDIATE');
function operation(id,kind,key,amount) {
 const movement = db.prepare("INSERT INTO wallet_movements(user_id,currency,amount,kind,idempotency_key) VALUES(101,'USD',?,?,?)").run(amount,kind,'wallet:'+id);
 db.prepare("INSERT INTO wallet_operations(id,user_id,kind,amount_cents,status,idempotency_key,movement_id,actor_id,reason) VALUES(?,101,?,800,'confirmed',?,?,999,'simulation')")
  .run(id,'admin_'+kind,key,movement.lastInsertRowid);
}
operation(credit,'credit','seed','8.00');
operation(debit,'debit','wallet-purchase:'+wallet,'-8.00');
db.prepare("INSERT INTO checkout_items VALUES(?,?,'canboso','original','Producto',1,'8.00','6.00','USD',NULL)").run(wallet,'a'.repeat(24));
db.prepare("INSERT INTO payment_bindings VALUES(?,'wallet',?,'USD','wallet','user:101','','800',2)").run(wallet,wallet);
db.prepare("UPDATE payment_attempts SET status='verifying' WHERE id=?").run(wallet);
db.prepare("INSERT INTO payment_receipts VALUES(?,'wallet',?,?,1001,999,'simulation')").run(wallet,wallet,'f'.repeat(64));
db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(wallet);
check(()=>db.prepare('INSERT INTO wallet_payment_links VALUES(?,?)').run(wallet,debit));
check(()=>assert.throws(()=>db.prepare('INSERT INTO wallet_payment_links VALUES(?,?)').run(wallet,debit)));
operation(refund,'credit','wallet-refund:'+wallet,'8.00');
check(()=>db.prepare('INSERT INTO wallet_purchase_refunds VALUES(?,?)').run(wallet,refund));
check(()=>assert.throws(()=>db.prepare('INSERT INTO wallet_purchase_refunds VALUES(?,?)').run(wallet,refund)));
db.prepare("UPDATE purchase_jobs SET state='claimed' WHERE attempt_id=?").run(wallet);
db.prepare("UPDATE purchase_jobs SET state='review' WHERE attempt_id=?").run(wallet);
db.exec('COMMIT');
check(()=>assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(),[]));
check(()=>assert.equal(db.prepare('SELECT state FROM purchase_jobs WHERE attempt_id=?').get(wallet).state,'review'));
const before17=snapshot();
db.exec('BEGIN IMMEDIATE');
db.exec(sql('bep20_shared'));
db.exec('PRAGMA user_version=17; COMMIT;');
check(()=>assert.deepEqual(snapshot(),before17));
const shared='0x'+'9'.repeat(40), first='4'.repeat(32), second='5'.repeat(32), third='6'.repeat(32);
for(const [id,user] of [[first,101],[second,202]]) {
 attempt(id,'usdt_bep20',user);
 db.prepare("INSERT INTO bep20_deposits VALUES(?,?,NULL,NULL,'unconfigured')").run(id,user);
 check(()=>db.prepare("INSERT INTO bep20_shared_deposits VALUES(?,?,'8000000000000000000','simulation')").run(id,shared));
}
check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM bep20_shared_deposits WHERE recipient=?').get(shared).n,2));
check(()=>assert.throws(()=>db.prepare('UPDATE bep20_shared_deposits SET recipient=? WHERE attempt_id=?').run(address,first)));
check(()=>assert.throws(()=>db.prepare('DELETE FROM bep20_shared_deposits WHERE attempt_id=?').run(first)));
attempt(third,'usdt_bep20');
check(()=>assert.throws(()=>db.prepare("INSERT INTO bep20_deposits VALUES(?,101,?,'8000000000000000000','simulation')").run(third,shared)));
db.prepare("INSERT INTO bep20_deposits VALUES(?,101,NULL,NULL,'unconfigured')").run(third);
check(()=>assert.throws(()=>db.prepare("INSERT INTO bep20_shared_deposits VALUES(?,?,'8000000000000000000','simulation')").run(third,address)));
for(const id of [first,second]) {
 db.prepare('INSERT INTO bep20_tx_claims VALUES(?,?)').run(id,tx);
 check(()=>db.prepare('INSERT INTO bep20_shared_observations VALUES(?,?,?,1001)').run(id,tx,'e'.repeat(64)));
}
check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM bep20_shared_observations WHERE transaction_hash=?').get(tx).n,2));
check(()=>assert.throws(()=>db.prepare('INSERT INTO bep20_shared_observations VALUES(?,?,?,1001)').run(first,tx,'e'.repeat(64))));
db.exec('BEGIN IMMEDIATE');
try {
 db.prepare("INSERT INTO payment_bindings VALUES(?,'usdt_bep20',?,'USDT','bsc:56',?,?,'8000000000000000000',18)").run(first,tx,shared,'0x55d398326f99059ff775485246999027b3197955');
 db.prepare("UPDATE payment_attempts SET status='verifying' WHERE id=?").run(first);
 db.prepare("INSERT INTO payment_receipts VALUES(?,'usdt_bep20',?,?,1001,999,'simulation')").run(first,tx,'e'.repeat(64));
 check(()=>assert.throws(()=>db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(first),/Atribucion/));
} finally {db.exec('ROLLBACK');}
check(()=>assert.equal(db.prepare("SELECT COUNT(*) AS n FROM payment_receipts WHERE method='usdt_bep20'").get().n,0));
check(()=>assert.equal(db.prepare("SELECT status FROM payment_attempts WHERE id=?").get(first).status,'pending'));
check(()=>assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(),[]));
const expected=new DatabaseSync(':memory:');
for(const name of ['schema','storefront','payment_attempts','checkout','purchase_jobs','personal_pay_reviews','personal_pay_amounts','personal_pay_state','wallet_bep20','bep20_shared']) expected.exec(sql(name));
const financialNames=new Set(['payment_attempts','payment_events','payment_bindings','payment_receipts','payment_credits','payment_claims',
 'checkout_items','checkout_fulfillments','purchase_jobs','personal_pay_read_gates','personal_pay_reviews','personal_pay_amounts',
 'personal_pay_monitor_cache','personal_pay_state','personal_pay_candidate_evidence','wallet_payment_links','wallet_purchase_refunds',
 'bep20_deposits','bep20_tx_claims','bep20_shared_deposits','bep20_shared_observations']);
function objects(connection) {
 return connection.prepare('SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL').all()
  .filter(row=>financialNames.has(row.tbl_name)||['checkout_order_transition','checkout_delivery_immutable'].includes(row.name))
  .map(row=>[row.type+':'+row.name,row.sql.trim().replace(/\s+/g,' ')]).sort((a,b)=>a[0].localeCompare(b[0]));
}
check(()=>assert.deepEqual(objects(db),objects(expected)));
expected.close();
console.log(JSON.stringify({sqlite_memory_checks:checks,passed:checks,commercial_database_opened:false,python_tests_executed:0}));
db.close();
