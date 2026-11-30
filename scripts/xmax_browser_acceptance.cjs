/* Offline integration checks: the SDK module is replaced ONLY by Playwright routing. */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {chromium} = require('../frontend/node_modules/playwright-core');
const root = path.resolve(__dirname, '..');
const report = path.join(root, 'work', 'xmax-browser-fixture');
const base = 'http://127.0.0.1:8877';
const performanceSeconds = Number(process.env.XMAX_TEST_SECONDS || 60);
const mockModule = `
import {XmaxRealtimeVideoView, RealtimeVideoTrack} from "/__sdk/index.js";
export async function createDriver(options) {
  window.__xmaxTest ??= {generations: [], closed: 0};
  const canvas = document.createElement('canvas'); canvas.width = options.width; canvas.height = options.height;
  const ctx = canvas.getContext('2d'); let frame = 0;
  const paint = () => {ctx.fillStyle = window.__xmaxTest.forceBlack ? '#000000' : frame++ % 2 ? '#426d65' : '#769964'; ctx.fillRect(0,0,canvas.width,canvas.height); if(!window.__xmaxTest.forceBlack){ctx.fillStyle='white';ctx.font='32px sans-serif';ctx.fillText('OFFLINE TEST ' + frame,30,60);}};
  paint(); const timer=setInterval(paint, 33); const stream=canvas.captureStream(30);
  const view = new XmaxRealtimeVideoView({isInteractionEnabled:false,fadeInDurationMs:0});
  view.element.style.width='100%';view.element.style.height='100%';view.attach(options.container);
  const track=new RealtimeVideoTrack({id:'offline-native-track'});track.mediaStreamTrack=stream.getVideoTracks()[0];view.track=track;
  const video=view.videoElement;await video.play();
  window.__xmaxTest.view=view;
  return {video,
    async generate(prompt, referencePath) {window.__xmaxTest.generations.push({prompt,referencePath});options.state('Generating','ums-offline-browser');options.stats(30)},
    async close() {clearInterval(timer);stream.getTracks().forEach(t=>t.stop());view.detach();window.__xmaxTest.closed++;}
  };
}
`;
(async () => {
 const browser = await chromium.launch({channel:'msedge',headless:true,args:['--autoplay-policy=no-user-gesture-required','--disable-background-timer-throttling','--disable-renderer-backgrounding']});
 const context = await browser.newContext({viewport:{width:1480,height:1100},acceptDownloads:true});
 const page = await context.newPage(); const errors=[]; const unexpectedNetwork=[]; const checks=[];
 page.on('pageerror', error=>errors.push(error.message));
 await context.route('**/*', async route => {
   const url=route.request().url();
   if (new URL(url).pathname.startsWith('/__sdk/')) return route.fulfill({status:200,contentType:'text/javascript',body:fs.readFileSync(path.join(root,'frontend/node_modules/@xmaxai/web-sdk/dist',path.basename(new URL(url).pathname)))});
   if (/\/assets\/xmaxDriver-[^/]+\.js$/.test(url)) return route.fulfill({status:200,contentType:'text/javascript',body:mockModule});
   if (!url.startsWith(base) && !url.startsWith('blob:') && !url.startsWith('data:')) {unexpectedNetwork.push(url);return route.abort();}
   return route.continue();
 });
 try {
  const initialKeys=fs.existsSync(path.join(report,'calls.json')) ? JSON.parse(fs.readFileSync(path.join(report,'calls.json'),'utf8')).filter(x=>x.method==='POST').length : 0;
  const initialCallCount=fs.existsSync(path.join(report,'calls.json')) ? JSON.parse(fs.readFileSync(path.join(report,'calls.json'),'utf8')).length : 0;
  await page.goto(base+'/xmax');
  await page.getByRole('heading',{name:'让角色跟着你动。'}).waitFor();
  assert(await page.getByRole('button',{name:'开始云端生成',exact:true}).isDisabled());checks.push('No generation before selecting input');
  await page.getByLabel('最长运行 / 秒',{exact:true}).fill('120');
  await page.getByLabel('导入视频',{exact:true}).setInputFiles(path.join(root,'work','browser-source-30s.mp4'));
  await page.getByText('browser-source-30s.mp4',{exact:true}).waitFor();
  await page.getByLabel('上传参考图',{exact:true}).setInputFiles(path.join(root,'data','references','1470dfda9f384fb78a3748ef31ad861c.jpg'));
  await page.locator('.cloud-references .chosen img').waitFor();
  await page.getByRole('button',{name:'开始云端生成',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.cloud-state')?.textContent.includes('正在生成'));
  await page.waitForFunction(async()=>{const s=await fetch('/api/status').then(r=>r.json());return s.metrics.frames>=30});
  checks.push('Video input, bounded cloud lease, output bridge >=30 frames');
  const initialCalls=JSON.parse(fs.readFileSync(path.join(report,'calls.json'),'utf8')).slice(initialCallCount);
  const firstKey=initialCalls.findIndex(x=>x.method==='POST');
  assert(initialCalls.slice(0,firstKey).some(x=>x.storage&&x.method==='PUT'));
  assert((await page.evaluate(()=>window.__xmaxTest.generations[0].referencePath)).startsWith('https://offline-123.cos.ap-nanjing.myqcloud.com/'));
  checks.push('Initial reference upload completes before temporary generation credential; URL passed to SDK');
  const visible=await page.getByLabel('生成输出画布',{exact:true}).evaluate(c=>{const r=c.getBoundingClientRect();const pixel=[...c.getContext('2d').getImageData(100,100,1,1).data];const top=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return {width:r.width,height:r.height,pixel,topIsCanvas:top===c};});
  assert(visible.width>100 && visible.height>100 && visible.topIsCanvas && visible.pixel[1]>30);
  checks.push('Actual SDK video copied to visible canvas; preview contains pixels and is unobscured');
  const out=await context.newPage(); await out.goto(base+'/output?layout=split');
  await out.waitForFunction(()=>Number(document.querySelector('canvas')?.dataset.sequence)>5);
  const dimensions=await out.locator('canvas').evaluate(c=>({width:c.width,height:c.height}));
  assert.equal(dimensions.width,768);assert.equal(dimensions.height,2048);checks.push('OBS split output receives real backend JPEG packets');
  await page.bringToFront();
  const throughput=await page.evaluate(async(seconds)=>{
    const begin=await fetch('/api/status').then(r=>r.json());const t=performance.now();
    await new Promise(resolve=>setTimeout(resolve,seconds*1000));
    const end=await fetch('/api/status').then(r=>r.json());
    return {fps:(end.metrics.frames-begin.metrics.frames)*1000/(performance.now()-t),frames:end.metrics.frames-begin.metrics.frames,seconds:(performance.now()-t)/1000};
  }, performanceSeconds);
  assert(throughput.fps>=20, 'Offline output bridge below 20 FPS: '+JSON.stringify(throughput));
  checks.push('Output bridge sustains >=20 FPS with background JPEG encoder');
  await page.getByLabel('提示词',{exact:true}).fill('切换为动画角色');
  await page.getByRole('button',{name:'应用角色 / 提示词',exact:true}).click();
  await page.waitForFunction(()=>window.__xmaxTest.generations.length===2);
  assert.equal(await page.evaluate(()=>window.__xmaxTest.generations[1].prompt),'切换为动画角色');
  checks.push('Conditions update within same cloud session');
  const keyCount=()=>JSON.parse(fs.readFileSync(path.join(report,'calls.json'),'utf8')).filter(x=>x.method==='POST').length;
  assert.equal(keyCount(),initialKeys+1);
  await page.getByLabel('上传参考图',{exact:true}).setInputFiles(path.join(root,'data','references','1470dfda9f384fb78a3748ef31ad861c.jpg'));
  await page.locator('.cloud-references img').first().waitFor();
  await page.getByRole('button',{name:'应用角色 / 提示词',exact:true}).click();
  await page.waitForFunction(()=>window.__xmaxTest.generations.length===3 && !!window.__xmaxTest.generations[2].referencePath);
  const referenceCalls=JSON.parse(fs.readFileSync(path.join(report,'calls.json'),'utf8'));
  assert(referenceCalls.some(x=>x.method==='GET'&&x.path==='/cos/sts'));
  assert(referenceCalls.some(x=>x.storage && x.method==='PUT'));
  assert((await page.evaluate(()=>window.__xmaxTest.generations[2].referencePath)).startsWith('https://offline-123.cos.ap-nanjing.myqcloud.com/'));
  checks.push('Reference uploaded by backend over HTTPS and passed to live generation without another lease');
  await page.getByRole('button',{name:'录制生成画面',exact:true}).click();
  await page.getByRole('button',{name:'结束录制并下载',exact:true}).waitFor();
  await page.waitForTimeout(2200);
  const recording=page.waitForEvent('download'); await page.getByRole('button',{name:'结束录制并下载',exact:true}).click();
  const file=await recording;const recordPath=path.join(report,'offline-recording.webm');await file.saveAs(recordPath);
  assert(fs.statSync(recordPath).size>2000); checks.push('MediaRecorder produces downloadable WebM');
  const snap=page.waitForEvent('download');await page.getByRole('button',{name:'保存快照',exact:true}).click();
  await (await snap).saveAs(path.join(report,'offline-snapshot.jpg'));checks.push('Snapshot download');
  await page.screenshot({path:path.join(report,'studio-running.png'),fullPage:true});
  await page.getByRole('button',{name:'停止并回收',exact:true}).click();
  await page.waitForFunction(async()=>{const s=await fetch('/api/xmax/status').then(r=>r.json());return !s.lease_id && !s.pending_cleanup});
  await page.getByRole('button',{name:'开始云端生成',exact:true}).waitFor({state:'visible'});
  const calls=JSON.parse(fs.readFileSync(path.join(report,'calls.json'),'utf8'));
  assert(calls.some(x=>x.method==='DELETE'&&x.path==='/session/ums-offline-browser'));
  assert(calls.some(x=>x.method==='PUT'&&x.path.endsWith('/inactive')));
  await out.waitForFunction(()=>document.querySelector('.output-wait'));
  checks.push('Stop closes remote session, revokes temporary key, clears OBS');
  await page.getByRole('button',{name:'开始云端生成',exact:true}).click();
  await page.waitForFunction(async()=>{const s=await fetch('/api/status').then(r=>r.json());return s.metrics.frames>=10});
  await page.evaluate(()=>{window.__xmaxTest.forceBlack=true;});
  await page.getByRole('alert').filter({hasText:'连续返回黑画面'}).waitFor({timeout:15000});
  await page.waitForFunction(async()=>{const s=await fetch('/api/xmax/status').then(r=>r.json());return !s.lease_id&&!s.pending_cleanup});
  checks.push('Repeated black decoded frames automatically stop and revoke cloud credentials');
  await page.evaluate(()=>{window.__xmaxTest.forceBlack=false;});
  await page.getByRole('button',{name:'开始云端生成',exact:true}).click();
  await page.waitForFunction(async()=>{const s=await fetch('/api/status').then(r=>r.json());return s.metrics.frames>=10});
  await page.close();
  await out.waitForFunction(async()=>{const s=await fetch('/api/xmax/status').then(r=>r.json());return !s.lease_id&&!s.pending_cleanup});
  checks.push('Closing publisher page releases cloud session');
  const phone=await context.newPage(); await phone.setViewportSize({width:390,height:844});await phone.goto(base+'/xmax');
  await phone.getByRole('heading',{name:'让角色跟着你动。'}).waitFor();
  const horizontal=await phone.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1);assert(!horizontal);
  await phone.screenshot({path:path.join(report,'studio-mobile.png'),fullPage:true});checks.push('Mobile layout without horizontal overflow');
  assert.deepEqual(unexpectedNetwork,[]); assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(report,'browser-report.json'),JSON.stringify({mode:'offline SDK mock; no cloud generation or spend',throughput,visible,checks,errors,unexpectedNetwork,dimensions,recording_bytes:fs.statSync(recordPath).size},null,2));
  console.log(JSON.stringify({passed:checks.length,checks},null,2));
 } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
