import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/playout.ts',import.meta.url),'utf8');
const compiled=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText;
const {PlayoutQueue}=await import('data:text/javascript;base64,'+Buffer.from(compiled).toString('base64'));
test('jitter buffer presents actual frames on their capture cadence',()=>{
 const closed=[];const q=new PlayoutQueue(f=>closed.push(f.id));
 q.push({id:1,captured:1000},20);
 q.push({id:2,captured:1050},90);
 assert.equal(q.take(79),null);
 assert.equal(q.take(80).id,1);
 assert.equal(q.take(129),null);
 assert.equal(q.take(130).id,2);
 assert.deepEqual(closed,[]);
});
test('clear disposes buffered frames and accepts new session timestamps',()=>{
 const closed=[];const q=new PlayoutQueue(f=>closed.push(f.id));
 q.push({id:1,captured:2000},20);q.clear();
 q.push({id:2,captured:1000},100);
 assert.equal(q.take(160).id,2);assert.deepEqual(closed,[1]);
});
test('background and late frames remain bounded and do not play in reverse',()=>{
 const closed=[];const q=new PlayoutQueue(f=>closed.push(f.id));
 for(let i=0;i<20;i++)q.push({id:i,captured:1000+i*50},20+i*50);
 q.push({id:-1,captured:1000},1050);
 assert.equal(q.take(2000).id,19);assert.equal(q.take(2010),null);
 assert.equal(closed.length,20);
});
