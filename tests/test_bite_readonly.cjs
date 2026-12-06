'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const https=require('node:https');
const fs=require('node:fs');
const diag=require('../.runtime/inspect-bite.cjs');
const KEY='synthetic-readonly-key-not-commercial';
function spec(schema={}){return {openapi:'3.1.0',paths:{
  '/v1/balance':{get:{responses:{200:{content:{'application/json':{schema}}}}}},
  '/v1/orders':{post:{}},'/v1/orders/{order_id}':{get:{}}
}};}
function row(id='1',mode='automatic'){return {id,name:'Synthetic',currency:'USD',price:'EXACT_PRICE',
  tierAppliedAtQuantity:1,priceType:'normal',promotion:{},stock:3,inStock:true,deliveryType:mode};}
function page(rows=[row()],number=1,total=rows.length,per=100){return JSON.stringify({products:rows,count:rows.length,
  page:number,perPage:per,total}).replaceAll('"EXACT_PRICE"','0.770123');}
function fixture(t,{schema={},balance='{"untyped_balance":123}',catalog=page(),overrides={}}={}){
  t.mock.method(https,'get',()=>{throw new Error('Real network forbidden');});
  t.mock.method(fs,'writeFileSync',()=>{throw new Error('Writes forbidden');});
  const responses={'/openapi.json':{status:200,body:JSON.stringify(spec(schema))},
    '/v1/balance':{status:200,body:balance},'/v1/products':{status:200,body:catalog},...overrides};
  const calls=[];let now=0;
  const client=new diag.ReadOnlyClient(KEY,{now:()=>now,wait:async ms=>{now+=ms;},get:async(target,headers)=>{
    calls.push({target,headers});
    assert.equal(headers['X-API-Key'],target.startsWith('/v1/')?KEY:undefined);
    assert.equal(headers['Accept-Encoding'],'identity');
    assert.ok(Object.hasOwn(responses,target),'Unexpected GET');
    return responses[target];
  }});
  return {client,calls,run:()=>diag.diagnose({live:true,key:KEY,client})};
}

test('default does not query or read credentials',async t=>{
  t.mock.method(https,'get',()=>{throw new Error('No live default');});
  const report=await diag.diagnose();
  assert.equal(report.modo,'SIN_CONSULTAS');assert.equal(report.solicitudes_get,0);
  assert.equal(report.compras_ejecutadas,0);assert.equal(report.archivos_escritos,0);
});
test('unknown balance contract stays pending despite HTTP 200 and valid products',async t=>{
  const f=fixture(t);const report=await f.run();
  assert.equal(report.autenticacion.estado,'VERIFICADO');assert.equal(report.catalogo.productos,1);
  assert.equal(report.saldo.estado,'PENDIENTE');assert.match(report.saldo.motivo,/esquema vacio/);
  assert.equal(report.precio_stock_coste.precio_proveedor_minimo,'0.770123');
  assert.equal(report.automaticos_texto.candidatos_tecnicos_una_unidad,1);
  assert.equal(report.compra_coordinador.estado,'PREPARADO_EN_CODIGO');
  assert.equal(report.recuperacion_id.estado,'PREPARADO_EN_CODIGO');
  assert.equal(report.autorizacion_comercial.estado,'PENDIENTE');
  assert.equal(report.sqlite_abierta,false);assert.equal(report.archivos_escritos,0);
  assert.deepEqual(f.calls.map(c=>c.target),['/openapi.json','/v1/balance','/v1/products']);
});
test('typed official schema is checked without claiming spendable funds',async t=>{
  const schema={type:'object',properties:{available:{type:'number',minimum:0},currency:{type:'string',enum:['USD']}},
    required:['available','currency'],additionalProperties:false};
  const f=fixture(t,{schema,balance:'{"available":1.234567,"currency":"USD"}'});
  const report=await f.run();assert.equal(report.saldo.estado,'VERIFICADO');
  assert.match(report.saldo.saldo_disponible_para_compra,/PENDIENTE/);
  assert.ok(!JSON.stringify(report).includes('1.234567'));
});
test('typed schema never accepts a numeric string or undocumented field',async t=>{
  const schema={type:'object',properties:{available:{type:'number'}},required:['available'],additionalProperties:false};
  const f=fixture(t,{schema,balance:'{"available":"1.234567"}'});
  assert.equal((await f.run()).saldo.estado,'PENDIENTE');
});
test('401 stops further authenticated calls and does not expose response or key',async t=>{
  const f=fixture(t,{overrides:{'/v1/balance':{status:401,body:KEY}}});const report=await f.run();
  assert.equal(report.saldo.http,401);assert.equal(report.autenticacion.estado,'PENDIENTE');
  assert.deepEqual(f.calls.map(c=>c.target),['/openapi.json','/v1/balance']);
  assert.ok(!JSON.stringify(report).includes(KEY));
});
test('429 honors full Retry-After and stops instead of retrying or paging',async t=>{
  const f=fixture(t,{overrides:{'/v1/balance':{status:429,headers:{'retry-after':'172800'},body:KEY}}});
  const report=await f.run();assert.equal(report.retry_after_segundos,172800);
  assert.equal(report.saldo.motivo,'http_429');assert.equal(f.calls.length,2);
});
test('403 and 5xx remain pending with sanitized HTTP status',async t=>{
  for(const status of [403,503]){
    const f=fixture(t,{overrides:{'/v1/balance':{status,body:KEY}}});
    const report=await f.run();assert.equal(report.saldo.http,status);assert.equal(report.saldo.estado,'PENDIENTE');
    assert.ok(!JSON.stringify(report).includes(KEY));
    t.mock.restoreAll();
  }
});
test('redirects are rejected and never forwarded credentials',async t=>{
  const f=fixture(t,{overrides:{'/v1/balance':{status:302,headers:{location:'https://other.invalid/'},body:''}}});
  assert.equal((await f.run()).saldo.motivo,'redirect_rejected');
  assert.ok(f.calls.every(c=>c.target.startsWith('/')));
});
test('complete pagination preserves exact costs and excludes manual files and no stock',async t=>{
  const out=row('4');out.stock=0;out.inStock=false;
  const f=fixture(t,{catalog:page([row('1'),row('2','manual')],1,4,2),
    overrides:{'/v1/products?page=2':{status:200,body:page([row('3','file'),out],2,4,2)}}});
  const report=await f.run();assert.equal(report.catalogo.productos,4);assert.equal(report.catalogo.paginas,2);
  assert.equal(report.automaticos_texto.candidatos_tecnicos_una_unidad,1);
  assert.equal(report.productos_no_soportados.cantidad_modos_no_admitidos,2);
});
test('failed second page and changed totals never expose partial available inventory',async t=>{
  const f=fixture(t,{catalog:page([row('1')],1,2,1),
    overrides:{'/v1/products?page=2':{status:200,body:page([row('2')],2,3,1)}}});
  const report=await f.run();assert.equal(report.catalogo.estado,'PENDIENTE');
  assert.equal(report.automaticos_texto.estado,'PENDIENTE');
  assert.equal(report.precio_stock_coste.estado,'PENDIENTE');
});
test('invalid JSON timeout and sanitized network errors cannot be interpreted as balance',async t=>{
  for(const [response,cause] of [[{status:200,body:'{'},'invalid_json'],[{error:'timeout'},'timeout'],
    [{error:'EACCES'},'EACCES'],[{error:'CERT_HAS_EXPIRED'},'CERT_HAS_EXPIRED']]){
    const f=fixture(t,{overrides:{'/v1/balance':response}});
    const report=await f.run();assert.equal(report.saldo.estado,'PENDIENTE');
    assert.equal(report.saldo.motivo,cause);t.mock.restoreAll();
  }
});
test('all non-GET endpoints and arbitrary query or host routes are forbidden',async t=>{
  const f=fixture(t);
  for(const url of ['/v1/orders','/v1/orders/42','https://other.invalid/','/v1/products?key='+KEY,
    '/v1/products?page=1&page=2','/v1/products?page=6'])
    await assert.rejects(f.client.get(url,true),/request_not_allowed/);
  assert.equal(f.calls.length,0);
});
test('duplicate keys and number precision cannot be silently normalized',()=>{
  assert.throws(()=>diag.parseExact('{"price":1,"pr\u0069ce":2}'),/duplicate_json_field/);
  assert.equal(diag.parseExact('{"price":0.770123}').price.raw,'0.770123');
  assert.equal(diag.parseExact('{"price":123456789.123456}').price.raw,'123456789.123456');
});
test('configuration uses existing variable without writing or reading other files',()=>{
  let reads=0;
  const read=name=>{reads++;assert.ok(name.endsWith('.env'));return 'OTHER_SECRET=never-print\nBITE_STORE_API_KEY="'+KEY+'"\n';};
  assert.equal(diag.keyFrom({},read),KEY);assert.equal(reads,1);
  assert.equal(diag.keyFrom({BITE_STORE_API_KEY:KEY},()=>{throw new Error('No file read');}),KEY);
  assert.throws(()=>diag.keyFrom({},()=>('BITE_STORE_API_KEY='+KEY+'\nBITE_STORE_API_KEY=another-key')),/duplicate_key_configuration/);
});
test('missing key never contacts provider',async t=>{
  t.mock.method(https,'get',()=>{throw new Error('No unauthenticated diagnostic');});
  const report=await diag.diagnose({live:true});
  assert.equal(report.autenticacion.motivo,'falta_BITE_STORE_API_KEY');assert.equal(report.solicitudes_get,0);
});
