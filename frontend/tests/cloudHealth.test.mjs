import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
const source=readFileSync(new URL('../src/cloudHealth.ts',import.meta.url),'utf8');
const compiled=ts.transpileModule(source,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText;
const {CloudFrameGuard}=await import('data:text/javascript;base64,'+Buffer.from(compiled).toString('base64'));
let current;
globalThis.document={createElement(){return {getContext(){return {drawImage(image){current=image;},getImageData(){return {data:new Uint8ClampedArray([current.light,current.light,current.light,255])};}};}};}};
test('first picture timeout is independent of cloud decoded FPS',()=>{
 const guard=new CloudFrameGuard(1000);assert.equal(guard.check(15000,0),undefined);
 assert.match(guard.check(16001,0),/15 秒未收到可显示画面/);
});
test('continuous black output with bright input stops after eight seconds',()=>{
 const guard=new CloudFrameGuard(0);const black={light:0},source={light:100};
 for(let t=0;t<8000;t+=500)assert.equal(guard.observe(t,black,source),undefined);
 assert.match(guard.observe(8000,black,source),/连续返回黑画面/);
});
test('dark input and brief black transitions do not trigger false stops',()=>{
 const guard=new CloudFrameGuard(0);const black={light:0},source={light:100};
 for(let t=0;t<=20000;t+=500)assert.equal(guard.observe(t,black,black),undefined);
 guard.observe(21000,black,source);guard.observe(25000,source,source);
 assert.equal(guard.observe(30000,black,source),undefined);
});
test('valid incoming pictures refresh no-frame timeout',()=>{
 const guard=new CloudFrameGuard(0);guard.observe(10000,{light:100},{light:100});
 assert.equal(guard.check(20000,200),undefined);assert.match(guard.check(25001,200),/新的有效画面/);
});

test("black decoded frames alone never mark the first picture visible",()=>{
 const guard=new CloudFrameGuard(0);guard.observe(0,{light:0},{light:100});
 assert.equal(guard.hasVisibleFrame,false);guard.observe(500,{light:100},{light:100});
 assert.equal(guard.hasVisibleFrame,true);
});
