// Solo SQLite en memoria. Nunca abre bases, tokens ni clientes de producción.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const {DatabaseSync} = require('node:sqlite');
const db = new DatabaseSync(':memory:');
let checks = 0;
const check = fn => { fn(); checks++; };
try {
  db.exec('PRAGMA foreign_keys=ON');
  for (const name of ['schema','restock','notifications','operational_chats','legacy_recipients','catalog_cache',
                       'storefront','wallet','payment_attempts','checkout','purchase_jobs','personal_pay_reviews']) {
    db.exec(fs.readFileSync(`jv_supply/db/${name}.sql`, 'utf8'));
  }
  db.exec("INSERT INTO users(telegram_id,first_name) VALUES(101,'Synthetic'),(202,'Synthetic'),(999,'Synthetic admin')");
  const a='a'.repeat(32), b='b'.repeat(32), scope='c'.repeat(64), hash='d'.repeat(64);
  const insert=db.prepare("INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at) VALUES(?,?,'binance_pay',?,?,1300,2,'USD',?,1000,1600)");
  insert.run(a,101,'checkout','f'.repeat(24),'checkout');
  insert.run(b,202,'topup','synthetic-topup','topup');
  db.exec("INSERT INTO providers(id,name) VALUES('bite_store','Synthetic'); INSERT INTO products(id,provider_id,external_id,name,original_cost,currency) VALUES(1,'bite_store','synthetic','Synthetic','10','USD')");
  db.prepare('INSERT INTO checkout_items VALUES(?,?,?,?,?,?,?,?,?,?)').run(a,'f'.repeat(24),'bite_store','synthetic','Synthetic',1,'13','10','USD','account');
  for (const [id, owner] of [[a,101],[b,202]]) {
    db.prepare('INSERT INTO payment_claims VALUES(?,?,?,1001)').run(id,owner,'SYNTHETIC-'+id);
    db.prepare("INSERT INTO payment_bindings VALUES(?,'binance_pay',?,'USDT','binance_pay','70000001','','1300',2)").run(id,id);
    db.prepare("UPDATE payment_attempts SET status='verifying' WHERE id=?").run(id);
  }
  const review=db.prepare("INSERT INTO personal_pay_reviews VALUES(?,?,?,'verifying','personal_review_started',1001)");
  check(()=>assert.throws(()=>review.run(a,202,hash)));
  review.run(a,101,hash);
  check(()=>assert.throws(()=>review.run(a,101,hash)));
  check(()=>assert.throws(()=>db.exec("UPDATE personal_pay_reviews SET state='paid'")));
  check(()=>assert.throws(()=>db.exec("UPDATE personal_pay_reviews SET user_id=202")));
  check(()=>assert.throws(()=>db.exec("UPDATE personal_pay_reviews SET claim_hash='"+'e'.repeat(64)+"'")));
  check(()=>assert.throws(()=>db.exec('DELETE FROM personal_pay_reviews')));
  db.exec("UPDATE personal_pay_reviews SET state='pending_verification',reason='receipt_equivalence_not_documented'");
  db.prepare('INSERT INTO personal_pay_read_gates VALUES(?,1301,1061,?)').run(scope,a);
  check(()=>assert.throws(()=>db.prepare('INSERT INTO personal_pay_read_gates VALUES(?,0,0,NULL)').run(scope)));
  check(()=>assert.equal(db.prepare('UPDATE personal_pay_read_gates SET owner_token=NULL WHERE account_scope=? AND owner_token=?').run(scope,b).changes,0));
  const meta=fs.readFileSync('jv_supply/db/personal_pay_reviews.sql','utf8');
  db.exec(meta);
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM personal_pay_reviews').get().n,1));
  check(()=>assert.equal(db.prepare('SELECT next_allowed_at FROM personal_pay_read_gates').get().next_allowed_at,1301));
  const receipt=db.prepare("INSERT INTO payment_receipts VALUES(?,'binance_pay','SYNTHETIC_CANONICAL_TX',?,1001,999,'simulation')");
  db.exec('BEGIN IMMEDIATE');
  receipt.run(a,hash);
  db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(a);
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM purchase_jobs').get().n,1));
  db.exec('ROLLBACK');
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM payment_receipts').get().n,0));
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM purchase_jobs').get().n,0));
  check(()=>assert.equal(db.prepare('SELECT status FROM payment_attempts WHERE id=?').get(a).status,'verifying'));
  db.exec('BEGIN IMMEDIATE');
  receipt.run(a,hash);
  db.prepare("UPDATE payment_attempts SET status='paid' WHERE id=?").run(a);
  db.exec('COMMIT');
  check(()=>assert.throws(()=>receipt.run(b,hash))); // Un recibo de compra tampoco puede acreditar una recarga.
  check(()=>assert.equal(db.prepare('SELECT status FROM payment_attempts WHERE id=?').get(b).status,'verifying'));
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM wallet_movements').get().n,0));
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM purchase_jobs').get().n,1));
  check(()=>assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(),[]));
  console.log(JSON.stringify({sqlite_in_memory_checks_passed:checks, python_tests_executed:0}));
} finally { db.close(); }
