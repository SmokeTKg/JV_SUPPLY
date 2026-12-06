// Controles SQLite EN MEMORIA. No sustituye a unittest ni abre datos reales.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const {DatabaseSync} = require('node:sqlite');
const db = new DatabaseSync(':memory:');
let checks = 0;
const check = fn => {fn(); checks++;};
try {
  db.exec('PRAGMA foreign_keys=ON; BEGIN IMMEDIATE');
  for (const name of ['schema','restock','notifications','operational_chats','legacy_recipients','catalog_cache','storefront',
                      'wallet','payment_attempts','checkout','purchase_jobs','personal_pay_reviews']) {
    db.exec(fs.readFileSync(`jv_supply/db/${name}.sql`, 'utf8'));
  }
  db.exec("INSERT INTO users(telegram_id,first_name) VALUES(101,'Synthetic'),(202,'Synthetic'),(999,'Synthetic admin')");
  const before=db.prepare('SELECT * FROM users').all();
  const ddl=fs.readFileSync('jv_supply/db/personal_pay_amounts.sql','utf8');
  db.exec(ddl);
  check(()=>assert.deepEqual(db.prepare('SELECT * FROM users').all(),before));
  check(()=>db.exec(ddl));
  const a='a'.repeat(32), b='b'.repeat(32), c='c'.repeat(32), d='d'.repeat(32), scope='e'.repeat(64);
  const create=(id,owner,purpose='checkout')=>{
    db.prepare("INSERT INTO payment_attempts(id,user_id,method,purpose,context_key,amount_minor,scale,currency,idempotency_key,created_at,expires_at) VALUES(?,?,'binance_pay',?,'ffffffffffffffffffffffff',800,2,'USD',?,1000,1900)").run(id,owner,purpose,id);
    if(purpose==='checkout') db.prepare('INSERT INTO checkout_items VALUES(?,?,?,?,?,?,?,?,?,?)').run(id,'f'.repeat(24),'canboso','synthetic','Synthetic',1,'8','6.15','USD','account');
  };
  create(a,101);create(b,202);create(c,202,'topup');
  const reserve=db.prepare('INSERT INTO personal_pay_amounts(attempt_id,user_id,account_scope,amount_micros,base_micros,precision,created_at,expires_at) VALUES(?,?,?,?,8000000,6,1000,1900)');
  reserve.run(a,101,scope,8000000);
  check(()=>assert.throws(()=>reserve.run(b,202,scope,8000000)));
  check(()=>assert.throws(()=>reserve.run(b,101,scope,8000001)));
  check(()=>assert.throws(()=>reserve.run(c,202,scope,8000001)));
  check(()=>assert.throws(()=>reserve.run(b,202,scope,7999999)));
  reserve.run(b,202,scope,8000001);
  check(()=>assert.equal(db.prepare('SELECT COUNT(DISTINCT amount_micros) AS n FROM personal_pay_amounts').get().n,2));
  check(()=>assert.throws(()=>db.exec('UPDATE personal_pay_amounts SET amount_micros=8000002')));
  check(()=>assert.throws(()=>db.exec('DELETE FROM personal_pay_amounts')));
  check(()=>assert.throws(()=>db.exec("UPDATE personal_pay_amounts SET state='paid'")));
  db.prepare("UPDATE personal_pay_amounts SET state='observed',transaction_key='SYNTHETIC_TX' WHERE attempt_id=?").run(a);
  check(()=>assert.throws(()=>db.prepare("UPDATE personal_pay_amounts SET transaction_key='SYNTHETIC_TX' WHERE attempt_id=?").run(b)));
  check(()=>assert.throws(()=>db.prepare("UPDATE personal_pay_amounts SET transaction_key='SYNTHETIC_REPLACEMENT' WHERE attempt_id=?").run(a)));
  const bind=id=>db.prepare("INSERT INTO payment_bindings VALUES(?,'binance_pay',?,'USDT','binance_pay','70000001','','8000000',6)").run(id,id);
  bind(c);
  db.prepare("UPDATE payment_attempts SET status='verifying' WHERE id=?").run(c);
  const receipt=(id,tx)=>db.prepare("INSERT INTO payment_receipts VALUES(?,'binance_pay',?, ?,1001,999,'simulation')").run(id,tx,'f'.repeat(64));
  check(()=>assert.throws(()=>receipt(c,'SYNTHETIC_TX'))); // Incluye recargas.
  receipt(c,'SYNTHETIC_USED');
  check(()=>assert.throws(()=>db.prepare("UPDATE personal_pay_amounts SET transaction_key='SYNTHETIC_USED' WHERE attempt_id=?").run(b)));
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM purchase_jobs').get().n,0));
  db.prepare("UPDATE personal_pay_amounts SET reminder_state='claimed' WHERE attempt_id=? AND reminder_state='none'").run(b);
  check(()=>assert.equal(db.prepare("UPDATE personal_pay_amounts SET reminder_state='claimed' WHERE attempt_id=? AND reminder_state='none'").run(b).changes,0));
  db.prepare("UPDATE personal_pay_amounts SET reminder_state='uncertain' WHERE attempt_id=?").run(b);
  check(()=>assert.throws(()=>db.prepare("UPDATE personal_pay_amounts SET reminder_state='none' WHERE attempt_id=?").run(b)));
  db.prepare("UPDATE payment_attempts SET status='cancelled' WHERE id=?").run(b);
  db.prepare("UPDATE personal_pay_amounts SET state='cancelled' WHERE attempt_id=?").run(b);
  create(d,101);
  check(()=>assert.throws(()=>reserve.run(d,101,scope,8000001))); // Cancelar no libera el valor.
  check(()=>assert.throws(()=>db.prepare("UPDATE personal_pay_amounts SET state='reserved' WHERE attempt_id=?").run(b)));
  db.prepare("UPDATE payment_attempts SET status='expired' WHERE id=?").run(a);
  db.prepare("UPDATE personal_pay_amounts SET state='expired' WHERE attempt_id=?").run(a);
  check(()=>assert.throws(()=>reserve.run(d,101,scope,8000000)));
  check(()=>assert.equal(db.prepare('SELECT COUNT(*) AS n FROM wallet_movements').get().n,0));
  check(()=>assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(),[]));
  db.exec('COMMIT');
  console.log(JSON.stringify({sqlite_in_memory_checks_passed:checks,python_tests_executed:0}));
} finally {db.close();}
