// Offline SDK rendering diagnostic; never opens a cloud generation session.
const assert=require('node:assert/strict'); const fs=require('node:fs'); const path=require('node:path');
const {chromium}=require('../frontend/node_modules/playwright-core');
const root=path.resolve(__dirname,'..');const sdk=path.join(root,'frontend/node_modules/@xmaxai/web-sdk/dist');
(async()=>{const browser=await chromium.launch({channel:'msedge',headless:true,args:['--autoplay-policy=no-user-gesture-required']});
 const page=await browser.newPage({viewport:{width:1440,height:1080}});const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async route=>{const url=new URL(route.request().url()); if(url.pathname.startsWith('/__sdk/')){const name=path.basename(url.pathname);return route.fulfill({status:200,contentType:'text/javascript',body:fs.readFileSync(path.join(sdk,name))});}if(url.origin==='http://127.0.0.1:8765')return route.continue();return route.abort();});
 try{await page.goto('http://127.0.0.1:8765/xmax');await page.getByRole('heading',{name:'让角色跟着你动。'}).waitFor();
 const result=await page.evaluate(async()=>{
  const {XmaxRealtimeVideoView,RealtimeVideoTrack}=await import('/__sdk/index.js');
  const c=document.createElement('canvas');c.width=768;c.height=1024; const ctx=c.getContext('2d');let n=0;
  const paint=()=>{ctx.fillStyle=n++%2?'#e43224':'#e64232';ctx.fillRect(0,0,768,1024);ctx.fillStyle='white';ctx.font='60px sans-serif';ctx.fillText('REAL SDK LOCAL STREAM',20,300);};paint();const timer=setInterval(paint,33);
  const stream=c.captureStream(30);const track=new RealtimeVideoTrack({id:'offline-view-test'});track.mediaStreamTrack=stream.getVideoTracks()[0];
  const view=new XmaxRealtimeVideoView({isInteractionEnabled:false,fadeInDurationMs:0});view.element.style.width=view.element.style.height='100%';view.attach(document.querySelector('.cloud-sdk-host'));view.track=track;
  window.__viewTest={view,stream,timer}; await view.videoElement.play();await new Promise(r=>setTimeout(r,1000));
  const output=document.querySelector('.cloud-result');output.getContext('2d').drawImage(view.videoElement,0,0,output.width,output.height);
  document.querySelector('.cloud-image-wait')?.remove();const rect=output.getBoundingClientRect();
  const visible={width:rect.width,height:rect.height,pixel:[...output.getContext('2d').getImageData(100,100,1,1).data],topIsCanvas:document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2)===output};
  const nodes=[document.querySelector('.cloud-remote'),view.element,...view.element.querySelectorAll('*')].map(e=>({tag:e.tagName,rect:{x:e.getBoundingClientRect().x,y:e.getBoundingClientRect().y,width:e.getBoundingClientRect().width,height:e.getBoundingClientRect().height},opacity:getComputedStyle(e).opacity,display:getComputedStyle(e).display,visibility:getComputedStyle(e).visibility,style:e.getAttribute('style')}));
  return {visible,nodes,video:{readyState:view.videoElement.readyState,decoded:view.videoElement.getVideoPlaybackQuality().totalVideoFrames}};
 });
 assert(result.visible.width>100 && result.visible.height>100 && result.visible.topIsCanvas && result.visible.pixel[0]>180 && result.video.decoded>0);assert.deepEqual(errors,[]);
 fs.mkdirSync(path.join(root,'work/xmax-view-fix'),{recursive:true});fs.writeFileSync(path.join(root,'work/xmax-view-fix/view-report.json'),JSON.stringify({result,errors},null,2));console.log(JSON.stringify(result,null,2));await page.screenshot({path:path.join(root,'work/xmax-view-fix/real-sdk-view.png'),fullPage:true});
 await page.evaluate(()=>{const {view,stream,timer}=window.__viewTest;view.detach();stream.getTracks().forEach(t=>t.stop());clearInterval(timer)});
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
