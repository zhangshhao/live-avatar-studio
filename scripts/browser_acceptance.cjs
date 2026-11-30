const fs=require('node:fs');const path=require('node:path');const {chromium}=require('../frontend/node_modules/playwright-core');
const root=path.resolve(__dirname,'..');const seconds=Number(process.env.STUDIO_TEST_SECONDS||120);
const outputDir=path.resolve(root,process.env.STUDIO_TEST_REPORT_DIR||'work');fs.mkdirSync(outputDir,{recursive:true});
const source=process.argv[2];if(!source)throw Error('Usage: node scripts/browser_acceptance.cjs <source MP4>');
function percentile(a,p){return a.slice().sort((a,b)=>a-b)[Math.min(a.length-1,Math.floor(a.length*p))]}
async function startProbe(page){await page.evaluate(()=>{window.playoutProbe={frames:[],last:null};function tick(){const c=document.querySelector('canvas[data-sequence]');if(c){const seq=Number(c.dataset.sequence);if(seq!==window.playoutProbe.last){window.playoutProbe.last=seq;window.playoutProbe.frames.push({seq,at:performance.now(),latency:Date.now()-Number(c.dataset.captured)})}}window.playoutProbe.raf=requestAnimationFrame(tick)};window.playoutProbe.raf=requestAnimationFrame(tick)})}
(async()=>{const browser=await chromium.launch({channel:'msedge',headless:true,args:['--autoplay-policy=no-user-gesture-required','--disable-background-timer-throttling','--disable-renderer-backgrounding']});let page;const errors=[];let outpage;
try{
 page=await browser.newPage({viewport:{width:1440,height:1000},acceptDownloads:true});page.on('pageerror',e=>errors.push(String(e)));await page.goto('http://127.0.0.1:8765/');await page.getByRole('button',{name:'视频文件',exact:true}).waitFor();
 await page.getByRole('button',{name:/动作驱动 · 灰衣人物/}).click();
 await page.getByRole('button',{name:'视频文件',exact:true}).click();await page.locator('input[type=file][accept^="video/"]').setInputFiles(source);
 const region=await page.getByLabel('采集区域').inputValue();
 if(path.basename(source)==='cf0cddd8b660f44639749c9c88047768.mp4'&&region!=='reference')throw Error('Original reference crop was not selected');
 if(path.basename(source)==='cf0cddd8b660f44639749c9c88047768.mp4')await page.locator('video').evaluate(v=>{v.currentTime=90});
 await page.getByLabel('生成尺寸').selectOption('256x384');if(await page.getByRole('button',{name:'加载本地引擎',exact:true}).isVisible())await page.getByRole('button',{name:'加载本地引擎',exact:true}).click();await page.getByRole('button',{name:'引擎已就绪',exact:true}).waitFor({timeout:90000});
 await page.getByRole('button',{name:'开始生成',exact:true}).click();await page.locator('canvas[data-sequence]').first().waitFor({timeout:30000});console.log('Motion generation running; measuring real displayed frames.');
 await startProbe(page);const samples=[];
 for(let elapsed=0;elapsed<seconds;elapsed+=10){await page.waitForTimeout(Math.min(10,seconds-elapsed)*1000);const state=await (await fetch('http://127.0.0.1:8765/api/status')).json();if(!state.active)throw Error('Session stopped: '+state.error);samples.push({elapsed:Math.min(seconds,elapsed+10),...state.metrics});console.log(JSON.stringify({elapsed:Math.min(seconds,elapsed+10),fps:state.metrics.fps,frames:state.metrics.frames,rejected:state.metrics.rejected,vram:state.metrics.vram_allocated_mb}));}
 const frames=await page.evaluate(()=>{cancelAnimationFrame(window.playoutProbe.raf);return window.playoutProbe.frames});
 await page.locator('.generated-view canvas').first().screenshot({path:path.join(outputDir,'motion-live-output.png')});
 await page.screenshot({path:path.join(outputDir,'motion-browser.png'),fullPage:true});
 // The studio continues publishing while the independent browser output is inspected.
 outpage=await browser.newPage();await outpage.goto('http://127.0.0.1:8765/output?layout=split');await outpage.locator('canvas[data-sequence]').waitFor();
 const outputSize=await outpage.locator('canvas').evaluate(c=>({width:c.width,height:c.height}));if(outputSize.width!==256||outputSize.height!==768)throw Error('Split output dimensions incorrect');
 await outpage.locator('canvas').screenshot({path:path.join(outputDir,'motion-split.png')});await outpage.close();outpage=null;
 await page.bringToFront();await page.getByRole('button',{name:'录制',exact:true}).click();await page.waitForTimeout(5000);const download=page.waitForEvent('download');await page.getByRole('button',{name:'结束录制',exact:true}).click();await (await download).saveAs(path.join(outputDir,'motion-browser-recording.webm'));
 await page.getByRole('button',{name:/动作驱动 · 卡通素材/}).click();await page.waitForFunction(()=>{const c=document.querySelector('canvas[data-sequence]');return c&&Date.now()-Number(c.dataset.captured)<1000});await page.waitForTimeout(1000);await page.screenshot({path:path.join(outputDir,'motion-cartoon-browser.png'),fullPage:true});
 await page.getByRole('button',{name:/动作驱动 · 灰衣人物/}).click();await page.waitForTimeout(1000);
 await page.getByRole('button',{name:'停止生成',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('canvas[data-sequence]'));
 let intervals=frames.slice(1).map((x,i)=>x.at-frames[i].at);
 const report={test:'actual-browser-motion',sourceFile:process.argv[2]||null,sampleSeconds:seconds,sourceRegion:region,displayedGeneratedFrames:frames.length,displayedGeneratedFps:(frames.length-1)/((frames.at(-1).at-frames[0].at)/1000),displayIntervalP50:percentile(intervals,.5),displayIntervalP95:percentile(intervals,.95),maximumGapMs:Math.max(...intervals),displayLatencyP50:percentile(frames.map(x=>x.latency),.5),displayLatencyP95:percentile(frames.map(x=>x.latency),.95),outputSize,recordingSaved:true,characterSwitchTest:true,clearAfterStop:true,errors,samples,frames};
 fs.writeFileSync(path.join(outputDir,'motion-browser-report.json'),JSON.stringify(report,null,2));console.log(JSON.stringify({...report,frames:undefined,samples:undefined}));
}finally{if(page)try{await page.getByRole('button',{name:'停止生成',exact:true}).click({timeout:1000})}catch{}if(outpage)await outpage.close();await browser.close()}})().catch(e=>{console.error(e);process.exitCode=1});
