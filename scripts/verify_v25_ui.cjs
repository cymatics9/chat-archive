const { _electron: electron } = require('playwright');
const assert=require('node:assert/strict'), path=require('node:path'),fs=require('node:fs');
// Run at the repository root using Node with Playwright available.
// The test seeds its own data directory. No installer or account is required.
const {execFileSync}=require("node:child_process");
const td=fs.mkdtempSync(path.join(require("node:os").tmpdir(),"chat-archive-26-"));
const qa=path.join(td,"screens");
fs.mkdirSync(qa);
console.log("Screenshots and logs",qa);
execFileSync(path.resolve('backend/.venv/Scripts/python.exe'),['-c',
  `
import sys, sqlite3, datetime
from pathlib import Path
sys.path[:0]=['backend/src','scripts']
from verify_v23_electron_e2e import _seed_v23_ui_db, _make_synth_png, LOCAL_TZ
from chat_archive.avatars import archived_subject
root=Path(sys.argv[1])
_seed_v23_ui_db(root)
with sqlite3.connect(root/'archive.db') as db:
    # Two months of the same pair at different frequencies and >100 distinct tokens.
    for month,count in [(6,1),(7,15)]:
        first=int(datetime.datetime(2025,month,14,8,0,tzinfo=LOCAL_TZ).timestamp()*1000)
        for i in range(count+1):
            speaker='wxid_chenyuan' if i%2 else 'wxid_member_01'
            ext=f'walk-{month}-{i}'
            body=' '.join(f'trail{n:03d}' for n in range(125)) if not i else '集合'
            db.execute("""INSERT INTO messages (account_id,platform,conversation_id,external_msg_id,
                id_stability,source_batch_id,source_package_sha256,source_record_index,
                sender_uid,sender_name_snapshot,timestamp_ms,msg_type,content_text,
                reply_to_external_id,content_hash,raw_payload_json)
                SELECT account_id,platform,conversation_id,?,'stable',source_batch_id,'walk',?,
                sender_uid,sender_name_snapshot,?,'text',?,?,?,'{}' FROM messages
                WHERE conversation_id=3 AND sender_uid=? LIMIT 1""",
                (ext,100*month+i,first+i*10000,body,f'walk-{month}-{i-1}' if i else None,ext,speaker))
    for s_idx in range(6):
        db.execute("""INSERT INTO messages (account_id,platform,conversation_id,external_msg_id,
            id_stability,source_batch_id,source_package_sha256,source_record_index,
            sender_uid,sender_name_snapshot,timestamp_ms,msg_type,content_text,
            content_hash,raw_payload_json)
            SELECT account_id,platform,conversation_id,?,'stable',source_batch_id,'share',?,
            sender_uid,sender_name_snapshot,?,'text',?,?,'{}' FROM messages
            WHERE conversation_id=3 AND sender_uid='wxid_chenyuan' LIMIT 1""",
            (f'share-{s_idx}', 9000+s_idx, first+500000+s_idx*1000,
             f'【【TGA 2026】视频分享测试{s_idx}-哔哩哔哩】 https://b23.tv/demo{s_idx}',
             f'share-h-{s_idx}'))
    for v_idx, v_body in enumerate(['寄吧啥子群', '坤吧空气质量', '困吧发错了', '🐔8️⃣太离谱了', '🏀吧真难绷', 'jb真离谱']):
        db.execute("""INSERT INTO messages (account_id,platform,conversation_id,external_msg_id,
            id_stability,source_batch_id,source_package_sha256,source_record_index,
            sender_uid,sender_name_snapshot,timestamp_ms,msg_type,content_text,
            content_hash,raw_payload_json)
            SELECT account_id,platform,conversation_id,?,'stable',source_batch_id,'slang',?,
            sender_uid,sender_name_snapshot,?,'text',?,?,'{}' FROM messages
            WHERE conversation_id=3 AND sender_uid='wxid_chenyuan' LIMIT 1""",
            (f'slang-{v_idx}', 9100+v_idx, first+600000+v_idx*1000, v_body, f'slang-h-{v_idx}'))
    photo=archived_subject(db,3,'wxid_chenyuan')
    img=root/'avatars'/photo.key[:2]/photo.key
    img.parent.mkdir(parents=True,exist_ok=True)
    img.write_bytes(_make_synth_png(''))
`,
  path.join(td,"data")],{stdio:"inherit"});
const pkg=path.resolve('desktop/dist/win-unpacked/Chat Archive.exe');
async function session(test) {
 if(test==='long-history'){
   // More dates than pixels, and a spike of messages sharing the same timestamp.
   execFileSync(path.resolve('backend/.venv/Scripts/python.exe'),['-c',`
import sqlite3,sys,datetime
start=int(datetime.datetime.fromisoformat("2024-01-01T12:00:00+08:00").timestamp()*1000)
with sqlite3.connect(sys.argv[1]) as db:
    db.executemany("""INSERT INTO messages (account_id,platform,conversation_id,external_msg_id,
        id_stability,source_batch_id,source_package_sha256,source_record_index,
        sender_uid,sender_name_snapshot,timestamp_ms,msg_type,content_text,content_hash,raw_payload_json)
        SELECT account_id,platform,conversation_id,?,'stable',source_batch_id,'history',?,
        sender_uid,sender_name_snapshot,?,'text',?,?,'{}' FROM messages
        WHERE conversation_id=3 AND sender_uid='wxid_chenyuan' LIMIT 1""",
        ((f'history-{i}',i,start+min(i,1000)*86400000,f'history {i}',f'h-{i}') for i in range(7000)))
`,path.join(td,'data','archive.db')],{stdio:'inherit'});
 }
 const results={errors:[]};
 const app=await electron.launch({executablePath:pkg,args:['--user-data-dir='+path.join(td,'user-data')],env:{...process.env,CHAT_ARCHIVE_CONFIG_DIR:path.join(td,'cfg'),CHAT_ARCHIVE_DATA_DIR:path.join(td,'data')},timeout:30000});
 let page;
 try{
   page=await app.firstWindow({timeout:20000});
   page.on('pageerror',e=>results.errors.push(String(e)));
   page.setDefaultTimeout(7000);
   const id=(x)=>page.getByTestId(x);
   const wait=(ms)=>page.waitForTimeout(ms);
   const capture=async(name)=>{await wait(270);await page.screenshot({path:path.join(qa,name+'.png')})};
   const nav=async tab=>{await id('nav-'+tab).click();await page.locator('[data-view="'+tab+'"]').waitFor();await wait(230)};
   const assertLocatedInView = async (label) => {
     await page.locator('.ca-message.located').first().waitFor();
     await wait(380);
     const box = await page.evaluate(() => {
       const main = document.querySelector('[data-testid="context-scroll"]')?.getBoundingClientRect();
       const el = document.querySelector('.ca-message.located')?.getBoundingClientRect();
       return main && el ? {
         elTop: el.top, elBottom: el.bottom,
         mainTop: main.top, mainBottom: main.bottom,
         inView: el.bottom > main.top + 4 && el.top < main.bottom - 4,
       } : null;
     });
     assert(box && box.inView, `Located message not visible in viewport (${label}): ${JSON.stringify(box)}`);
   };
   const theme=async mode=>{await id('theme-switcher-btn').click();await id('theme-opt-'+mode).click();await id('appearance-close').click();await id('appearance-panel').waitFor({state:"hidden"});await wait(180)};
   await id('conv-item-3').waitFor();
   results.packaged=await app.evaluate(({app})=>({version:app.getVersion(),isPackaged:app.isPackaged}));
   assert.equal(results.packaged.version,'2.7.12'); assert(results.packaged.isPackaged);
   if(test==='sync'){
     await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1280,820));
     await theme('dark');
     await page.evaluate(()=>{
       const orig=window.fetch.bind(window);
       window.syncTrial={posts:[],state:"failed",owner:"A"};
       window.fetch=(url,ops)=>{
         if(!String(url).includes('/collectors/'))return orig(url,ops);
         const u=String(url).split("?")[0], mock=window.syncTrial;
         const wx=u.includes('/wechat'), platform=wx?"wechat":"qq";
         const status={available:true,connected:false,client_running:true};
         const json=data=>Promise.resolve(new Response(JSON.stringify(data)));
         if(u.endsWith('/status'))return json({wechat:status,qq:status});
         if(u.endsWith('/connect'))return json({...status,connected:true});
         if(u.endsWith('/sessions'))return json({account_avatar_key:mock.owner+platform,items:Array.from({length:wx?114:192},(_,i)=>({
           platform,external_chat_id:platform+i,chat_type:i%2?"private":"group",title:wx&&i===108?'🌲➕':(wx?'微信测试':'其他测试')+i,
           last_time_ms:1756133300000-i*1000,message_count:i+1
         }))});
         const task={task_id:'wx'+mock.posts.length,status:'running',total_targets:1,completed_targets:0,
           current_target:'🌲➕',inserted_messages:0,matched_messages:0,media_ready:0,media_missing:0,
           conversation_ids:[],batches:[],errors:[],created_job_ids:[]};
         if(u.endsWith('/archive-now')){
           mock.posts.push(JSON.parse(ops.body));
           return json({...task,task_id:'wx'+mock.posts.length});
         }
         if(u.includes('/tasks/'))return json(mock.state==='failed'?{...task,status:'failed',errors:[{platform:'wechat',title:'🌲➕',error:'会话读取失败'}]}:
           {...task,status:'completed',completed_targets:1,inserted_messages:6,conversation_ids:[3],batches:[{batch_id:1,title:'🌲➕',inserted_count:6,total_records:6}]});
         throw Error('unexpected collector request');
       };
     });
     await nav('collect');
     await id('connect-wechat').click();
     const checked=()=>id("session-picker").locator("input.sr-only:checked").count();
     await page.locator('[data-testid="session-picker"] input.sr-only').nth(113).waitFor({state:'attached'});
     await wait(300);
     assert(await id("session-scroll").evaluate(el=>el.scrollHeight>el.clientHeight && [...el.querySelectorAll(".sr-only")].every(input=>el.contains(input.offsetParent))));
     const picker=id('session-picker');
     const submit=id('confirm-archive');
     const clickable=()=>submit.evaluate(el=>{
       const {left,top,width,height}=el.getBoundingClientRect();
       return !el.disabled && el.contains(document.elementFromPoint(left+width/2,top+height/2));
     });
     const lateGroup=picker.getByText('🌲➕',{exact:true});
     await lateGroup.click();await wait(350);
     assert(await clickable(),"checking a deep row scrolled the entire workspace out of view");
     await capture("wx-long-list");
     await id('connect-qq').click();
     await wait(360);
     await picker.getByText("微信",{exact:true}).click();
     await lateGroup.click();
     await picker.getByText("全部平台",{exact:true}).click();
     await lateGroup.click();await wait(250);
     assert(await clickable(),"deep selection in combined list displaced actions");
     assert.equal(await picker.locator('label input.sr-only').count(),306);
     const layout=()=>page.evaluate(()=>{
       const form=document.querySelector('.ca-connect'),m=form.closest('main');
       return {scroll:m.scrollHeight,view:m.clientHeight,form:form.offsetHeight,top:m.scrollTop};
     });
     const size=await layout();
     console.log('306 sessions',size);
     await page.evaluate(()=>{const m=document.querySelector('.ca-connect').closest('main');m.scrollTop=m.scrollHeight});
     await capture("sync-bottom");
     assert(size.scroll<=Math.max(size.form+140,size.view),'hidden inputs extended the page');
     assert.equal(await id("review-archive").count(),0);
     assert.equal(await submit.innerText(),"立即归档 · 1");
     await id("connect-wechat").click();
     await page.waitForFunction(()=>!document.querySelector('[data-testid="confirm-archive"]').disabled);
     assert.equal(await checked(),1);
     const inView=()=>id('archive-feedback').evaluate(el=>{
       const bounds=el.getBoundingClientRect(), main=el.closest("main").getBoundingClientRect();
       return bounds.top>=main.top-1 && bounds.bottom<=main.bottom+1;
     });
     assert(await clickable(),"action unreachable after reload");
     await submit.click();
     await id("archive-feedback").getByText("会话读取失败",{exact:false}).waitFor();
     await wait(400);
     assert(await inView(),"failure is off-screen");
     const posts=await page.evaluate(()=>window.syncTrial.posts);
     assert.equal(posts.length,1);
     assert.deepEqual(posts[0].targets.map(t=>[t.platform,t.external_chat_id]),[['wechat','wechat108']]);
     assert.equal(await checked(),1);
     await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(960,680));
     await page.evaluate(()=>window.syncTrial.state="completed");
     await page.evaluate(()=>{document.querySelector("main").scrollTop=0});
     await wait(350);
     assert(await clickable(),"action must stay visible on a shorter screen");
     await capture("wx-sticky");
     await submit.click();
     await id("archive-coverage").waitFor();
     await wait(550);
     assert(await inView(),"completion is off-screen");
     assert.equal(await page.evaluate(()=>window.syncTrial.posts.length),2);
     await capture("wx-sync-result");
     await page.evaluate(()=>window.syncTrial.owner="B");
     await id("connect-wechat").click();
     await page.getByText("微信账号或会话列表已变化",{exact:false}).waitFor();
     assert.equal(await checked(),0);
     await id('theme-switcher-btn').click();
     await id("appearance-panel").waitFor();
     await wait(320);
     const navBox=await id("nav-report").boundingBox();
     await page.mouse.click(navBox.x+12,navBox.y+12);
     await id("appearance-panel").waitFor({state:"hidden"});
     assert(await page.locator('[data-view="collect"]').isVisible(),"drawer click leaked to navigation");
     await nav("messages");
     await id("toolbar-more-btn").click();
     await id("toolbar-more-details").click();
     await id("conv-detail-drawer").waitFor();
     await wait(300);
     await page.mouse.click(navBox.x+12,navBox.y+12);
     await id("conv-detail-drawer").waitFor({state:"hidden"});
     assert(await page.locator('[data-view="messages"]').isVisible());
     assert.deepEqual(results.errors,[]);
     console.log("one-click WeChat retry, success, account change and drawer dismiss passed");
     return;
   } else if(test==='long-history'){
     await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1280,800));
     await theme('dark');
     await id('conv-item-3').click();
     await nav('report');
     const trend = id('activity-trend');
     const plot=id("trend-plot");
     await trend.waitFor({timeout:20000});
     await trend.evaluate(el=>el.scrollIntoView({block:"center"}));
     await wait(400);
     const endDate=new Date(Date.UTC(2024,0,1001)).toISOString().slice(0,10);
     assert.equal(await trend.getAttribute("data-first"),"2024-01-01");
     assert.equal(await trend.getAttribute("data-last"),endDate);
     await id('trend-expand').click();
     await wait(320);
     const box=await plot.boundingBox();
     const x=box.x+box.width*.43,y=box.y+box.height*.5;
     await page.mouse.move(x,y);
     for(let i=0;i<12;i++){await page.mouse.wheel(0,-120);await wait(60)}
     await id("trend-reset").waitFor();
     await wait(200);
     await page.mouse.move(x+18,y);
     const tip=page.locator(".ca-trend-tip");
     await wait(210);
     const hovered=(await tip.innerText()).slice(0,10);
     const [clicked]=await Promise.all([
       page.waitForResponse(res=>res.url().includes("/messages?") && res.url().includes("date=")),
       page.mouse.click(x+18,y)
     ]);
     assert.equal(new URL(clicked.url()).searchParams.get("date"),hovered);
     await id('drawer-close').click();
     await id('heatmap-detail-drawer').waitFor({state:'hidden'});
     await id('trend-reset').click();
     await id('trend-reset').waitFor({state:'hidden'});
     await page.locator('.ca-trend-plot').focus();
     await page.keyboard.press("End");
     await wait(200);
     await capture('trend-1001-days');
     await page.keyboard.press("Enter");
     await id('drawer-msg-row').first().waitFor();
     assert((await id("drawer-count-label").innerText()).includes("共 6000 条"));
     await id('drawer-locate').first().click();
     await assertLocatedInView("history");
     const reader=id("context-scroll");
     const anchor=await reader.locator("article.located").getAttribute("data-message-id");
     const scrollPastEdge=async earlier=>{
       const selector=".ca-original-scroll article:"+(earlier?"first":"last")+"-of-type";
       const previous=await page.locator(selector).getAttribute("data-message-id");
       await reader.evaluate((el,before)=>el.scrollTop=before?0:el.scrollHeight,earlier);
       await page.waitForFunction(([s,id])=>document.querySelector(s)?.dataset.messageId!==id,[selector,previous]);
       await wait(40);
     };
     for(let i=0;i<7;i++)await scrollPastEdge(false);
     assert.equal(await reader.locator("article.located").count(),0);
     assert.equal(await reader.locator("article").count(),201);
     for(let i=0;i<3;i++)await scrollPastEdge(true);
     const rows=await reader.locator('article').evaluateAll(nodes=>nodes.map(el=>Number(el.dataset.messageId)));
     assert(rows.slice(1).every((id,i)=>id===rows[i]+1));
     await id('context-recenter').click();
     await assertLocatedInView('history recenter');
     assert.equal(await reader.locator("article.located").getAttribute("data-message-id"),anchor);
     await id("nav-back-btn").click();
     await id("drawer-close").click();
     await id("heatmap-detail-drawer").waitFor({state:'hidden'});
     await id("trend-expand").click();
     await page.getByRole("button",{name:"按年份",exact:true}).click();
     await page.locator('[data-testid=activity-trend][data-first$="-01"][data-last$="-12"]').waitFor();
     await page.locator(".ca-trend-plot").focus();
     await page.keyboard.press("Home");
     for(let i=0;i<7;i++)await page.keyboard.press("ArrowRight");
     const [august]=await Promise.all([
       page.waitForResponse(res=>res.url().includes("/messages?") && res.url().includes("start_date=")),
       page.keyboard.press("Enter")
     ]);
     const bounds=new URL(august.url()).searchParams;
     assert.match(bounds.get("start_date"),/-08-01$/);
     assert.match(bounds.get("end_date"),/-08-31$/);
     assert.deepEqual(results.errors,[]);
     console.log(test,"passed", {hovered,days:1001,peak:6000,loaded:rows.length,month:bounds.get('start_date')});
     return;
   }
   if(test==='views'){
     const icon=path.join(path.dirname(pkg),'resources','assets','icon.ico');
     assert.deepEqual(fs.readFileSync(icon), fs.readFileSync('desktop/assets/icon.ico'));
     results.packaged.iconLoaded=await app.evaluate(({nativeImage},file)=>!nativeImage.createFromPath(file).isEmpty(),icon);
     assert(results.packaged.iconLoaded, 'Packaged window and tray icon must load in Electron');
   }
   if(test==='appearance' || test==='appearance-restart'){
     const variable=name=>page.evaluate(k=>getComputedStyle(document.documentElement).getPropertyValue(k).trim(),name);
     const color=key=>variable("--chart-"+key);
     const row=key=>page.locator('[data-color-key="'+key+'"]');
     const setColor=async(key,hex)=>{
       await row(key).click();
       await id("color-hex").fill(hex);
       await id("color-apply").click();
     };
     const shape=async(w)=>{
       await app.evaluate(({BrowserWindow},width)=>BrowserWindow.getAllWindows()[0].setSize(width,width===960?720:820),w);
       await wait(470);
     };
     const sizeOK=async()=>{
       const measure=await page.evaluate(()=>['main','.ca-customize-scroll'].map(s=>{
         const el=document.querySelector(s);return el.scrollWidth-el.clientWidth;
       }));
       assert(Math.max(...measure)<=1,"overflow: "+measure.join(","));
     };
     await shape(1280);
     if(test==="appearance-restart"){
       assert.equal(await color("hours"),"#a138c7");
       assert.equal(await color("calendar"),"#008274");
       await id("theme-switcher-btn").click();
       assert.equal(await id("scheme-custom").getAttribute("aria-pressed"),"true");
       await id("theme-opt-dark").click();
       assert.equal(await color("hours"),"#ffd276");
       await id("appearance-charts").click();
       await id("reset-charts").click();
       assert.notEqual(await color("hours"),"#ffd276");
       await id("theme-opt-light").click();
       assert.equal(await color("hours"),"#a138c7");
       await row("hours").click();
       await id("reset-one").click();
       assert.notEqual(await color("hours"),"#a138c7");
       assert.equal(await color("calendar"),"#008274");
       await id("reset-charts").click();
       await id("appearance-themes").click();
       await id("scheme-classic").click();
       await id("theme-opt-system").click();
       assert.equal(await page.locator("html").getAttribute("data-theme-mode"),"system");
       results.restored=true;
     }else{
       await nav('report');
       await id("conv-item-3").click();
       await id("calendar-heatmap-chart").waitFor();
       await id("theme-switcher-btn").click();
       await id("theme-opt-light").click();
       await id("scheme-apricot").click();
       await wait(450);
       await sizeOK();
       await capture("color-schemes");
       const themeButtons=page.locator(".ca-scheme-grid button");
       assert.equal(await themeButtons.count(),12);
       const swatches=new Set();
       for(const choice of await themeButtons.all()){
         await choice.click();swatches.add(await variable('--ui-accent'));
       }
       assert(swatches.size>=10);
       await id("scheme-apricot").click();
       const old=await variable("--ui-accent");
       await row("primary").click();
       await id("color-hex").fill("5544bc");
       assert.notEqual(await variable("--ui-accent"),old);
       await id("color-hex").fill("#zz");
       assert(await id('color-apply').isDisabled());
       await page.keyboard.press("Escape");
       assert.equal(await variable("--ui-accent"),old);
       await setColor("primary","#5544bc");
       await setColor("secondary","#d67632");
       await setColor("tint","#938fe6");
       await id("scheme-classic").click();
       assert.equal(await variable("--ui-accent"),"#242424");
       await id("scheme-custom").click();
       assert.equal(await variable("--ui-accent"),"#5544bc");
       await id("appearance-charts").click();
       await capture("color-charts");
       assert.equal(await page.locator("[data-color-key]").count(),25);
       const beforeWeek=await color("week");
       await row("week").click();
       await id("weekday-hour-heatmap-chart").waitFor();
       await page.keyboard.press("Escape");
       await row("links").click();
       await page.locator(".ca-sky").first().waitFor();
       await page.keyboard.press("Escape");
       await row("ranking").click();
       await page.locator(".ca-meter i").first().waitFor();
       await page.keyboard.press("Escape");
       await setColor("calendar","008274");
       assert.equal(await color("week"),beforeWeek);
       assert.equal(await color("calendar"),"#008274");
       const instance=page.locator("[data-chart-instance-id]").first();
       const instanceId=await instance.getAttribute('data-chart-instance-id');
       await instance.evaluate(el=>el.scrollIntoView({block:"center"}));
       await id("paint-hours").click();
       await id("color-plane").click({position:{x:110,y:70}});
       await id("color-hex").fill("#A138C7");
       assert.equal(await color("hours"),"#a138c7");
       await wait(440);
       await capture("color-picker-light");
       await id("color-apply").click();
       await setColor("daily","#007d83");
       await id("paint-text").click();
       await wait(350);
       assert(await row("text").evaluate(el=>{
         const list=el.closest(".ca-customize-scroll").getBoundingClientRect(), item=el.getBoundingClientRect();
         return item.top>=list.top && item.bottom<=list.bottom;
       }));
       await setColor("text","#9a472a");
       assert.equal(await instance.getAttribute('data-chart-instance-id'),instanceId);
       await wait(550);
       // Verify pixels from the rendered ECharts series, independent of DOM variables.
       const pixels=await page.locator("[data-chart-instance-id] canvas").evaluateAll(nodes=>nodes.map(canvas=>{
         const ctx=canvas.getContext("2d"), data=ctx.getImageData(0,0,canvas.width,canvas.height).data;
         const found={};for(let i=0;i<data.length;i+=4){
           const key=data[i]*65536+data[i+1]*256+data[i+2];
           if(data[i+3]>200 && [0xa138c7,0x007d83,0x9a472a].includes(key))found[key]=(found[key]||0)+1;
         }
         return found;
       }));
       results.pixels=pixels;
       assert(pixels[0][0xa138c7]>10 && pixels[1][0x007d83]>2 && pixels[2][0x9a472a]>10,JSON.stringify(pixels));
       await id("theme-opt-dark").click();
       assert.notEqual(await color("hours"),"#a138c7");
       await row("hours").click();
       await id("color-hex").fill("#ffd276");
       await wait(450);
       assert(await instance.evaluate(el=>{
         const scroll=el.closest("main").getBoundingClientRect(), chart=el.getBoundingClientRect();
         return chart.top>=scroll.top-1 && chart.bottom<=scroll.bottom+1;
       }),"Editing the chart should bring it into view");
       await capture("color-picker-dark");
       await id("color-apply").click();
       await shape(960);
       await sizeOK();await capture("color-narrow");
       await id("theme-opt-light").click();
       assert.equal(await color("hours"),"#a138c7");
       await id("appearance-close").click();
       await wait(400);
       await shape(1280);
       await nav("backup");
       await id("settings-appearance").click();
       await id("appearance-panel").waitFor();
       await page.keyboard.press('Escape');
       await id("appearance-panel").waitFor({state:"hidden"});
       results.presets=12;results.charts=25;
     }
     fs.writeFileSync(path.join(qa,test+".json"),JSON.stringify(results,null,2));
     assert.deepEqual(results.errors,[]);
     console.log(test,"passed");
     return;
   }
   await theme('dark');

   await page.mouse.move(720,4);
   if(test==='views') {
   for (const width of [1280,960]) {
     await app.evaluate(({BrowserWindow},w)=>BrowserWindow.getAllWindows()[0].setSize(w,w===960?720:800),width);
     await wait(400);
     for(const tab of ['messages','report','collect','search','persons','scheduler','ai','batches','backup']){
       await nav(tab);
       if(tab==='report'&&width===1280){await id('conv-item-3').click();await wait(550)}
       await page.mouse.move(720,4);
       await id('main-scroll-pane').evaluate(el=>el.scrollTop=0);
       await capture(tab+'-'+width)
       results[tab+width]=await page.evaluate(()=>{
         const main=document.querySelector('main');
         const items=[...main.querySelectorAll('button,input,select')].filter(e=>e.getBoundingClientRect().height>0);
         const texts=[...main.querySelectorAll('*')].filter(el=>el.children.length===0 && el.innerText?.trim() && el.getBoundingClientRect().width);
         return {vw:innerWidth,contentHeight:main.scrollHeight,scrollExtra:main.scrollWidth-main.clientWidth,controls:items.length,smallText:texts.filter(el=>parseFloat(getComputedStyle(el).fontSize)<13).length,texts:texts.length}
       });
     }
   }
   assert.deepEqual(results.errors,[]);
   for (const page of Object.values(results)) if(page.scrollExtra !== undefined) assert.equal(page.scrollExtra,0);
   console.log(results.packaged,'18 views passed');
   fs.writeFileSync(path.join(qa,'metrics.json'),JSON.stringify(results,null,2));
   } else if(test==='interactions'){
   await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1280,800));
   await id('conv-item-1').click();
   await wait(300);
   await page.keyboard.press("Control+k");
   await wait(300);
   assert.equal(await page.evaluate(()=>document.activeElement.getAttribute("aria-label")),"搜索会话");
   await page.keyboard.press("Control+f");
   await wait(400);
   assert.equal(await page.evaluate(()=>document.activeElement.getAttribute("data-testid")),"msg-search-input");
   results.shortcuts=true;
   await id("msg-search-input").fill("1234");
   assert.equal(await id("msg-search-input").getAttribute("type"),"text");
   assert.equal(await page.getByLabel("清除搜索",{exact:true}).count(),1);
   await page.getByLabel("清除搜索",{exact:true}).click();
   assert.equal(await id("msg-search-input").inputValue(),"");
   await wait(350);
   await page.keyboard.press('Escape');
   await page.locator('button[aria-label="放大图片"]').first().click();
   await page.locator('dialog.ca-picture[open]').waitFor();
   await page.keyboard.press("Escape");
   await page.locator('dialog.ca-picture[open]').waitFor({state:'hidden'});
   results.image=true;
   const m=id("msg-row").nth(1);
   await m.hover();
   await capture('message-hover');
   assert.equal(await page.locator('.ca-tools').evaluateAll(nodes=>nodes.filter(n=>getComputedStyle(n).opacity==='1').length),1);
   await m.click({button:'right'});
   await id('msg-ctx-bookmark').waitFor();
   if ((await id('msg-ctx-bookmark').innerText()).includes("取消")){await page.keyboard.press('Escape')}
   else {await id('msg-ctx-bookmark').click();await wait(420)}
   await nav("bookmarks");
   await page.locator('[data-testid^=bookmark-]').first().click();
   await assertLocatedInView("bookmark");
   await id("nav-back-btn").click();
   await page.locator('[data-view="bookmarks"]').waitFor();
   await wait(260);
   results.bookmark=true;
   await nav("search");
   await id('global-search-input').fill("路线");
   await id('global-search-submit').click();
   await id("global-search-hit").first().locator('button').first().click();
   await assertLocatedInView("search");
   await id("nav-back-btn").click();
   await page.locator('[data-view="search"]').waitFor();
   await id("global-search-hit").first().waitFor();
   await wait(260);
   results.search=true;
   await nav("messages");
   await id('conv-item-3').click();
   await wait(400);
   await id('toolbar-filter-btn').click();
   const senderPicker=page.getByRole('button',{name:"发送者过滤",exact:true});
   await senderPicker.click();
   const list=page.getByRole('listbox',{name:'发送者过滤'});
   await list.getByRole("option").nth(1).waitFor();
   await capture("sender-menu");
   const senderName=await list.getByRole("option").nth(1).locator('span[title]').innerText();
   await page.getByRole("combobox",{name:"搜索成员"}).fill(senderName);
   await wait(200);
   const senderCount=Number((await list.getByRole("option").first().locator("small").innerText()).replaceAll(",",""));
   const bySender=page.waitForResponse(r=>r.url().includes('/messages?')&&r.url().includes('sender_uid='));
   await page.keyboard.press('Enter');
   assert.equal((await (await bySender).json()).total,senderCount);
   await list.waitFor({state:"hidden"});
   await id('filter-popover').waitFor();
   await page.getByRole("button",{name:"消息类型过滤"}).click();
   await page.getByRole("listbox",{name:"消息类型过滤"}).waitFor();
   await page.keyboard.press("ArrowDown");
   await page.keyboard.press("Escape");
   await page.getByRole('listbox').waitFor({state:'hidden'});
   const filter=id("filter-popover");
   const mediaOnly=filter.getByRole("checkbox",{name:"仅含附件"});
   await mediaOnly.check();
   assert(await mediaOnly.isChecked());
   await mediaOnly.uncheck();
   await filter.locator(".ca-date-trigger").first().click();
   const calendar=page.locator(".ca-date-popover");
   await calendar.getByRole("button",{name:"选择年份"}).click();
   await page.getByRole("listbox",{name:"选择年份"}).getByRole("option").filter({hasText:'2025'}).click();
   await calendar.getByRole("button",{name:"选择月份"}).click();
   const months=page.getByRole("listbox",{name:"选择月份"});
   await months.waitFor();
   await capture("calendar-month");
   assert.equal(await months.getByRole("option").count(),12);
   await months.focus();
   await page.keyboard.press("Home");
   await page.keyboard.press("ArrowDown");
   await page.keyboard.press("ArrowDown");
   await page.keyboard.press("ArrowRight");
   await page.keyboard.press("Enter");
   await calendar.locator('button.rdp-day_button[aria-label*="2025年8月3日"]').first().click();
   await calendar.waitFor({state:"hidden"});
   assert.equal(await filter.locator(".ca-date-trigger").first().getAttribute("data-value"),"2025-08-03");
   results.nestedCalendar=true;
   await filter.getByText('清空全部').click();
   await page.keyboard.press("Escape");
   await id("filter-popover").waitFor({state:"hidden"});
   results.senderMenu=senderCount;
   await theme("light");
   await id("toolbar-filter-btn").click();
   await senderPicker.click();
   await list.waitFor();
   await capture("sender-menu-light");
   await page.keyboard.press("Escape");
   await list.waitFor({state:'hidden'});
   await page.keyboard.press("Escape");
   await theme("dark");
   await nav('report');
   await id('conv-item-3').click();
   await id('heatmap-kbd-date-2025-08-03').click();
   await id('drawer-msg-row').first().waitFor();
   results.day=await id('drawer-count-label').innerText();
   assert.match(results.day,/56/);
   await capture("drawer");
   await id('drawer-load-more').click();
   await wait(450);
   assert.equal(await id('drawer-msg-row').count(),56);
   await page.keyboard.press('Escape');
   await id('heatmap-detail-drawer').waitFor({state:'hidden'});
   await id('heatmap-hours').click();
   await page.locator('button[data-testid^=heatmap-kbd-slot-]:enabled').first().click();
   await id('drawer-msg-row').first().waitFor();
   results.slot=await id('drawer-count-label').innerText();
   await id("detail-dismiss").click({position:{x:100,y:100}});
   await id('heatmap-detail-drawer').waitFor({state:'hidden'});
   await id('heatmap-days').click();
   const trend = id('activity-trend'), plot = id('trend-plot');
   const bounds = () => trend.evaluate(el=>[el.dataset.first,el.dataset.last]);
   const centerPlot = async () => {
     const b=await plot.boundingBox();
     return { x:b.x+b.width*.53, y:b.y+b.height*.36 };
   };
   const clickDay = async () => {
     const p=await centerPlot();
     const [res] = await Promise.all([
       page.waitForResponse(r=>/[?&]date=/.test(r.url()) && r.status()===200),
       page.mouse.click(p.x,p.y),
     ]);
     const params=new URL(res.url()).searchParams;
     const body=await res.json();
     await id('drawer-msg-row').first().waitFor();
     return {params,body};
   };
   await plot.evaluate(el=>el.scrollIntoView({block:'center'}));
   await wait(240);
   const fullRange = await bounds();
   assert.deepEqual(fullRange,['2025-06-14','2025-08-04']);
   const left=page.locator('.ca-range-handle[data-part=start]');
   const right=page.locator('.ca-range-handle[data-part=end]');
   const track=await id('trend-track').boundingBox();
   for (const [handle,sign] of [[left,1],[right,-1]]) {
     const box=await handle.boundingBox();
     const x=box.x+box.width/2,y=box.y+box.height/2;
     await page.mouse.move(x,y);
     await page.mouse.down();
     await page.mouse.move(x+sign*track.width*.15,y,{steps:9});
     await page.mouse.up();
     const moved=await handle.boundingBox();
     assert(Math.abs(moved.x-box.x-sign*track.width*.15)<1);
   }
   const cropped=await bounds();
   assert(cropped[0]>fullRange[0] && cropped[1]<fullRange[1]);
   await id("trend-reset").click();
   await id("trend-reset").waitFor({state:"hidden"});
   const baseScroll=await id('main-scroll-pane').evaluate(el=>el.scrollTop);
   const inlineBox=await plot.boundingBox();
   await page.mouse.move(inlineBox.x+inlineBox.width-36,inlineBox.y+inlineBox.height*.4);
   for(let i=0;i<16;i++){await page.mouse.wheel(0,-120);await wait(45)}
   await wait(240);
   await id("trend-reset").waitFor();
   const zoomed=await bounds();
   assert.deepEqual(zoomed,["2025-08-02","2025-08-04"]);
   await page.locator('.ca-trend-tip').filter({hasText:/2025-08-04.*11 条/}).waitFor();
   assert.equal(await id('main-scroll-pane').evaluate(el=>el.scrollTop),baseScroll);
   await capture("trend-inline");
   await id('trend-expand').click();
   await page.locator('.ca-trend-large').waitFor();
   await wait(280);
   assert.deepEqual(await bounds(),zoomed);
   const large=await page.locator('.ca-trend-large').boundingBox();
   const viewport=await page.evaluate(()=>[innerWidth,innerHeight]);
   assert(large.width>viewport[0]*.7 && Math.abs(large.x*2+large.width-viewport[0])<2 &&
     Math.abs(large.y*2+large.height-viewport[1])<2);
   const dayDetails=await clickDay();
   assert.equal(dayDetails.params.get("date"),"2025-08-03");
   assert.equal(dayDetails.body.total,56);
   await id("drawer-locate").first().click();
   await assertLocatedInView("trend-day");
   await page.keyboard.press("Escape");
   await id("original-thread").waitFor({state:"hidden"});
   await id("drawer-msg-row").first().waitFor();
   await page.keyboard.press("Escape");
   await id("heatmap-detail-drawer").waitFor({state:"hidden"});
   await page.locator(".ca-trend-large").waitFor();
   assert.deepEqual(await bounds(),zoomed);
   await capture("trend-large");
   const rect=await id('trend-track').boundingBox();
   const selection=await page.locator('.ca-range-window').boundingBox();
   const tx=selection.x+selection.width/2, ty=rect.y+rect.height/2;
   await page.mouse.move(tx,ty);
   await page.mouse.down();
   await page.mouse.move(tx-rect.width*.32,ty,{steps:12});
   await page.mouse.up();
   await wait(250);
   const shifted=await bounds();
   assert.notDeepEqual(shifted,zoomed);
   await page.keyboard.press("Escape");
   await page.locator(".ca-trend-large").waitFor({state:"hidden"});
   assert.deepEqual(await bounds(),shifted);
   await id("trend-reset").click();
   await id("trend-reset").waitFor({state:"hidden"});
   assert.deepEqual(await bounds(),fullRange);
   results.trend={fullRange,zoomed,shifted,day:dayDetails.params.get("date"),count:dayDetails.body.total};
   async function drill(button, name, locate=false) {
     const count=Number(await button.getAttribute("data-count"));
     await button.click();
     await id('drawer-msg-row').first().waitFor();
     assert((await id('drawer-count-label').innerText()).includes("共 "+count+" 条"), name);
     results[name]=count;
     if(name==="burst")await capture("burst-drawer");
     if(locate){
       await id('drawer-locate').first().click();
       await assertLocatedInView("drawer-" + name);
       await id('nav-back-btn').click();
       await id('drawer-msg-row').first().waitFor();
       await id('drawer-close').click();
     } else await id('drawer-close').click();
     await id('heatmap-detail-drawer').waitFor({state:'hidden'});
   }
   await id("burst-window").first().evaluate(el=>el.scrollIntoView({block:"center"}));
   await capture("moments");
   await drill(id("peak-hour").first(),"hour");
   await drill(id("burst-window").first(),"burst");
   await drill(id("rank-speaker").first(),"speaker",true);
   await id('direct-pair').first().click();
   await page.locator('.ca-pair-detail').first().waitFor();
   assert((await page.locator('.ca-pair-detail').first().innerText()).includes("回复"));
   results.ranking=await id('direct-pair').count();
   await id('show-network').click();
   await page.locator('[data-graph-node]').first().waitFor();
   await id('interaction-graph-svg').evaluate(el=>el.scrollIntoView({block:'center'}));
   await page.mouse.move(710,5);await wait(780);
   await capture('network');
   results.nodes=await page.locator('[data-graph-node]').count();
   assert.equal(results.nodes,26);
   await page.locator('[data-graph-node] image[data-avatar="real"]').first().waitFor();
   // Click the actual hit area of an edge, avoiding crossings hidden by portraits.
   const edgePoint=await page.locator('[data-graph-edge]').evaluateAll(edges=>{
     for(const el of edges){
       const path=el.querySelector('path');
       for(const f of [.5,.4,.6,.3,.7]){
         const point=path.getPointAtLength(path.getTotalLength()*f).matrixTransform(path.getScreenCTM());
         if(document.elementFromPoint(point.x,point.y)?.closest('[data-graph-edge]')===el)
           return {x:point.x,y:point.y,hits:Number(el.dataset.graphEdge)};
       }
     }
   });
   assert(edgePoint);
   const responses=page.waitForResponse(r=>r.url().endsWith('/interactions')&&r.status()===200);
   await page.mouse.click(edgePoint.x,edgePoint.y);
   await id("interaction-example").first().waitFor();
   const pair=await (await responses).json();
   assert.equal(pair.total,edgePoint.hits);
   results.edgeCount=pair.total;
   await capture('pair');
   await id('interaction-example').first().click();
   await assertLocatedInView("pair-interaction");
   await id('nav-back-btn').click();
   await id('interaction-example').first().waitFor();
   await id('detail-close').click();
   const star=page.locator('[data-graph-node]').first();
   await star.hover();await wait(240);
   assert(await page.locator('[data-graph-node][opacity="0.22"]').count()>0);
   await star.dblclick();
   await id('star-member-report').waitFor();
   await capture("member");
   await drill(id("member-messages"),"starMessages");
   await star.dblclick();
   await drill(page.locator(".ca-member-report .ca-star-bars button:enabled").first(),"starHour");
   await id("star-play").click();
   const startMonth=await id('star-month').innerText();
   await wait(1500);
   assert.notEqual(await id('star-month').innerText(),startMonth);
   await id("star-play").click();
   const slider=await id("star-slider").boundingBox();
   const y=slider.y+slider.height/2;
   const thumb=page.locator(".ca-month-thumb");
   const thumbX=async()=>thumb.evaluate(el=>{const r=el.getBoundingClientRect();return r.x+r.width/2});
   const activeX=async()=>page.locator('.ca-month-bars [data-active=true] i').evaluate(el=>{const r=el.getBoundingClientRect();return r.x+r.width/2});
   const errors=[];
   for(const part of [.02,.54]){
     await page.mouse.click(slider.x+slider.width*part,y);
     await wait(360);
     errors.push(Math.abs(await thumbX()-await activeX()));
   }
   assert(errors.every(px=>px<1));
   await page.mouse.move(slider.x+slider.width*9/11,y);
   await page.mouse.down();
   await page.mouse.up();
   await wait(600);
   const separation=()=>page.locator('[data-graph-node] circle:first-of-type').evaluateAll(nodes=>{
     if(nodes.length!==2)throw Error('Expected two active members');
     const [a,b]=nodes.map(n=>n.getBoundingClientRect());
     return Math.hypot(a.x+a.width/2-b.x-b.width/2,a.y+a.height/2-b.y-b.height/2);
   });
   assert.equal(await id('star-month').innerText(),'2025年6月');
   const before=await separation();
   assert(Math.abs(await thumbX()-await activeX())<1);
   await page.mouse.down();
   const between=slider.x+slider.width*9.82/12;
   await page.mouse.move(between,y,{steps:4});
   await wait(65);
   assert(Math.abs(await thumbX()-between)<1);
   assert(Math.abs(await thumbX()-await activeX())>3);
   await page.mouse.move(slider.x+slider.width*10/11,y,{steps:10});
   await page.mouse.up();await wait(600);
   assert.equal(await id('star-month').innerText(),'2025年7月');
   const after=await separation();
   assert(Math.abs(await thumbX()-await activeX())<1);
   assert(after<before);
   results.pairDistance={before,after};
   await capture('july');
   await id("star-slider").focus();
   await page.keyboard.press('End');
   assert.equal(await id('star-month').innerText(),'2025年8月');
   await page.locator('[data-graph-node]').first().waitFor();
   await wait(600);
   assert(Math.abs(await thumbX()-await activeX())<1);
   errors.push(Math.abs(await thumbX()-await activeX()));
   results.monthCenterErrorPx=errors;
   await capture('month');
   await page.locator('[data-graph-node]').first().dblclick();
   await drill(id("member-messages"),"monthMessages");
   results.timeline=true;
   await id('graph-expand-btn').click();
   await id('interaction-graph-svg-expanded').waitFor();
   await wait(500);
   await capture('expanded');
   await id('graph-expand-modal').getByTestId("graph-member-picker").click();
   await id('graph-expand-modal').getByRole('listbox').waitFor();
   await page.keyboard.press("Escape");
   await id('graph-expand-modal').getByRole('listbox').waitFor({state:'hidden'});
   await id('graph-expand-close').click();
   await id('graph-expand-modal').waitFor({state:'hidden'});
   const checkWord=async (scope, jump)=>{
     const choice=page.getByLabel("高频词排行数量");
     await choice.click();
     await page.getByRole('option',{name:"前 100"}).click();
     await id('word-bar').first().evaluate(el=>el.scrollIntoView({block:'center'}));
     await wait(320);
     if(jump){
       assert.equal(await id('word-bar').count(),100);
       await capture("words");
       await id("word-expand").click();
       const list=id('word-full-list');
       await list.waitFor();
       assert.equal(await list.getByTestId("word-bar").count(),100);
       await capture('full-ranking');
       await list.getByTestId("word-bar").last().click();
       await id('word-example').first().waitFor();
       await page.keyboard.press("Escape");
       await list.waitFor();
       await page.keyboard.press("Escape");
       await list.waitFor({state:'hidden'});
       // Verify out-of-the-box variant toggle defaults to ON and toggles cleanly.
       assert.equal(await id("word-merge-toggle").getAttribute("aria-pressed"), "true");
       await id("word-merge-toggle").click();
       assert.equal(await id("word-merge-toggle").getAttribute("aria-pressed"), "false");
       await id("word-merge-toggle").click();
       assert.equal(await id("word-merge-toggle").getAttribute("aria-pressed"), "true");
       await wait(300);
       await id("word-search").click();
       const field=page.getByLabel("查正文分词");
       await field.fill("哔哩");await field.press("Enter");
       await page.locator('.ca-detail-wait').getByText('没有匹配的正文分词').waitFor();
       await id("detail-close").click();
       // Verify out-of-the-box variant merging across slang, memes (坤吧/困吧), and emoji (🐔8️⃣/🏀吧).
       await field.fill("寄吧");await field.press("Enter");
       await id("word-variant-bar").waitFor();
       assert(await id("word-variant-chip").count() >= 5, "Expected merged variant chips for 寄吧");
       assert.equal(await id("word-example").count(), 6);
       await id("detail-close").click();
       await field.fill("trail124");await field.press("Enter");
       await id("word-example").first().waitFor();
       assert.equal(await id('word-example').count(),2);
       await id("detail-close").click();
       await id("word-search").click();
     }
     const response=page.waitForResponse(r=>r.url().endsWith('/word-usage')&&r.status()===200);
     const total=Number(await id('word-bar').first().locator('strong').innerText());
     await id('word-bar').first().click();
     const req=await response;
     const payload=await req.json();
     assert.equal(req.request().postDataJSON().scope||'all',scope);
     assert.equal(payload.count,total);
     assert.equal(payload.senders.reduce((sum,item)=>sum+item.count,0),total);
     await id('word-example').first().waitFor();
     if(jump){
       await capture('word-details');
       await page.getByRole('button',{name:'下一页',exact:true}).click();
       await page.locator('.ca-pager').getByText(/41–80/).waitFor();
       assert.equal(await id("word-example").count(),40);
       assert(await id('word-example').first().locator("mark").count()>0);
       const wordHit=id('word-example').nth(15);
       await wordHit.evaluate(el=>el.scrollIntoView({block:"center"}));
       const sourceId=await wordHit.getAttribute('data-message-id');
       const originList=await page.locator(".ca-word-grid .ca-records").elementHandle();
       const listOffset=await originList.evaluate(el=>el.scrollTop);
       assert(listOffset>0);
       let repeatReads=0;
       const countRead=req=>{if(/word-usage|\/reports\//.test(req.url())) repeatReads++};
       page.on('request',countRead);
       await wordHit.click();
       await assertLocatedInView("word-second-page");
       const reader=id('context-scroll');
       const ids=()=>reader.locator("article").evaluateAll(els=>els.map(el=>el.dataset.messageId));
       const initial=await ids();
       assert.equal(initial.length,41);
       assert.equal(initial[20],sourceId);
       assert.equal(await reader.locator('article.located').getAttribute('data-message-id'),sourceId);
       await capture('word-original');
       await reader.evaluate(el=>el.scrollTop=0);
       await page.waitForFunction(first=>document.querySelector('.ca-original article')?.dataset.messageId!==first,initial[0]);
       const before=await ids();
       assert.deepEqual(before.slice(-41),initial);
       assert((await reader.evaluate(el=>el.scrollTop))>0);
       await reader.evaluate(el=>el.scrollTop=el.scrollHeight);
       await page.waitForFunction(n=>document.querySelectorAll('.ca-original article').length>n,before.length);
       const both=await ids();
       assert.equal(new Set(both).size,both.length);
       assert.deepEqual(both.slice(0,before.length),before);
       await id('context-recenter').click();
       await assertLocatedInView('recenter');
       await page.keyboard.press('Escape');
       await id('original-thread').waitFor({state:"hidden"});
       assert(await originList.evaluate(el=>el.isConnected));
       assert.equal(await originList.evaluate(el=>el.scrollTop),listOffset);
       assert.equal(await wordHit.getAttribute('data-message-id'),sourceId);
       assert.equal(repeatReads,0);
       page.off('request',countRead);
       results.thread={initial:initial.length,before:before.length,total:both.length,repeatReads,listOffset};
     }
     const filtered=page.waitForResponse(r=>r.url().endsWith('/word-usage')&&r.status()===200);
     await id('word-sender').first().click();
     const single=await (await filtered).json();
     assert.equal(single.matched,payload.senders[0].messages);
     assert(single.items.every(item=>item.sender_uid===payload.senders[0].sender_uid));
     await id('word-example').first().waitFor();
     if(jump){
       await id('word-example').first().click();
       await assertLocatedInView("word-example");
       assert((await id('nav-back-btn').innerText()).includes('返回'));
       await id('nav-back-btn').click();
       await id('word-example').first().waitFor();
       assert.equal(await id('word-sender').first().getAttribute('aria-pressed'), 'true');
       // Verify Alt+ArrowLeft keyboard shortcut returns to the same word sheet too.
       await id('word-example').first().click();
       await assertLocatedInView("word-example-alt");
       await page.keyboard.press('Alt+ArrowLeft');
       await id('word-example').first().waitFor();
       assert.equal(await id('word-sender').first().getAttribute('aria-pressed'), 'true');
       await id('detail-close').click();
     }else await id('detail-close').click();
     return {total,senders:payload.senders.length};
   };
   results.words=await checkWord("all",true);
   // Simulate a slow settings response, then explicitly open and close configuration.
   await page.evaluate(() => {
     const orig = window.fetch.bind(window);
     window.fetch = async (url, opts) => {
       if (String(url).includes('/ai/config')) await new Promise(resolve => {window.releaseConfig = resolve;});
       return orig(url, opts);
     };
   });
   await nav("ai");
   const question = page.getByLabel("问题", {exact:true});
   await question.fill("测试问题");
   const y0 = (await question.boundingBox()).y;
   assert(await id('ai-config-toggle').isDisabled());
   await page.evaluate(()=>window.releaseConfig());
   await page.waitForFunction(()=>!document.querySelector('[data-testid="ai-config-toggle"]').disabled);
   await wait(340);
   const y1 = (await question.boundingBox()).y;
   assert.equal(await id('ai-config-toggle').getAttribute('aria-expanded'),'false');
   assert.equal(await question.inputValue(),"测试问题");
   results.aiShift = Math.abs(y1-y0);
   assert(results.aiShift <= 1);
   await id("ai-config-toggle").click();
   await page.getByText('启用 AI 洞察与问答').waitFor();
   await id("ai-config-toggle").click();
   await wait(320);
   await nav("report");
   const reportAfter=async action=>{
     const response=page.waitForResponse(r=>r.url().includes('/api/reports/personal?') && r.status()===200);
     await action();
     const payload=await (await response).json();
     await page.waitForFunction(n => document.querySelector('[data-testid="personal-total"]')?.textContent === String(n)
       && !document.querySelector('.ca-report [aria-busy=true]'),payload.summary.total_messages);
     return payload;
   };
   const mine=await reportAfter(()=>id('report-submode-personal').click());
   assert.equal(mine.scope, 'self');
   assert(mine.summary.total_messages>0 && mine.summary.total_messages===mine.summary.self_messages);
   results.personalWords=await checkWord('self',false);
   const all=await reportAfter(()=>id('personal-all').click());
   assert(all.summary.total_messages>mine.summary.total_messages);
   await id('choose-chats').click();
   await page.locator('.ca-chat-picker input').first().check();
   const picked=await reportAfter(()=>id('apply-chats').click());
   assert.equal(picked.summary.conversation_count,1);
   assert(picked.summary.total_messages<all.summary.total_messages);
   const sent=await reportAfter(()=>id("personal-self").click());
   assert.equal(sent.summary.total_messages,picked.summary.self_messages);
   results.personal={mine:mine.summary.total_messages,all:all.summary.total_messages,selected:picked.summary.total_messages,selectedSelf:sent.summary.total_messages};
   await plot.evaluate(el=>el.scrollIntoView({block:'center'}));
   await wait(240);
   await page.locator('.ca-trend-plot').focus();
   await page.keyboard.press("End");
   const [selfResponse]=await Promise.all([
     page.waitForResponse(r=>r.url().includes('/api/search?') && r.status()===200),
     page.keyboard.press("Enter")
   ]);
   const selfDetails={params:new URL(selfResponse.url()).searchParams,body:await selfResponse.json()};
   assert.equal(selfDetails.params.get('date'),sent.daily_heatmap.at(-1).date);
   await id('drawer-msg-row').first().waitFor();
   assert.equal(selfDetails.params.get("scope"),"self");
   assert.equal(selfDetails.params.getAll("conversation_ids").length,1);
   const selfDay=sent.daily_heatmap.find(r=>r.date===selfDetails.params.get('date'));
   assert.equal(selfDetails.body.total,selfDay.count);
   await id('drawer-close').click();
   await id('heatmap-detail-drawer').waitFor({state:'hidden'});
   await drill(id("peak-hour").first(),"selfPeak");
   await drill(id("burst-window").first(),"selfBurst");
   await id('main-scroll-pane').evaluate(el=>el.scrollTop=0);
   await capture("personal");
   // Multi-year reports open on the latest active year. Use a day actually on screen.
   const cell=page.locator('[data-testid^="heatmap-kbd-date-"]:enabled').first();
   const cellId=await cell.getAttribute("data-testid");
   const day=sent.daily_heatmap.find(d=>'heatmap-kbd-date-'+d.date===cellId);
   assert(day && day.count>0);
   const [details]=await Promise.all([
     page.waitForResponse(r=>r.url().includes('/api/search?') && r.status()===200),
     cell.click()
   ]);
   assert.equal(new URL(details.url()).searchParams.get('scope'),'self');
   assert.equal(new URL(details.url()).searchParams.getAll('conversation_ids').length,1);
   assert.equal((await details.json()).total,day.count);
   await id('drawer-msg-row').first().waitFor();
   results.personal.detail=day.count;
   await page.keyboard.press('Escape');
   await id('drawer-msg-row').first().waitFor({state:'hidden'});
   await nav('scheduler');
   await page.locator('.ca-run').first().click();
   await page.locator('.ca-run-list').getByText(/匹配已有消息/).first().waitFor();
   await id('job-new').click();
   await page.locator('#job-editor').waitFor();
   await id('job-new').click();
   await page.locator('#job-editor').waitFor({state:"hidden"});
   await nav('backup');
   for (const b of await page.locator('button.ca-disclose').all()) {
      await b.click();await wait(260);
      assert.equal(await b.getAttribute('aria-expanded'),'true');
      await b.click();await wait(270);
      assert.equal(await b.getAttribute('aria-expanded'),'false');
   }
   results.settings=true;
   await nav('messages');
   await id('conv-item-1').click();await theme("light");await page.mouse.move(710,5);await wait(560);
   await capture('light');
   await theme('dark');
   if(!(await page.evaluate(async()=> (await window.desktopBridge.getInfo()).hideExcerpts))) await id("toggle-excerpts").click();
   await wait(250);
   assert(!(await page.locator('.ca-excerpt').first().innerText()).includes('测试记录'));
   results.excerptsHidden=true;
   fs.writeFileSync(path.join(qa,'checks.json'),JSON.stringify(results,null,2));

   } else {
   await app.evaluate(({BrowserWindow})=>BrowserWindow.getAllWindows()[0].setSize(1280,820));
   await wait(250);
   assert(await page.evaluate(async()=> (await window.desktopBridge.getInfo()).hideExcerpts));
   assert((await id("conv-item-1").innerText()).includes('私聊'));
   results.preferenceAfterRestart=true;
   await id('toggle-excerpts').click();
   await nav("bookmarks");
   await page.locator('[data-testid^=bookmark-]').first().waitFor();
   results.bookmarksAfterRestart = await page.locator('[data-testid^=bookmark-]').count();
   await page.locator('.ca-saved-row button[aria-label="取消收藏"]').first().click();
   await page.locator('[data-testid^=bookmark-]').first().waitFor({state:'hidden'});
   results.removed=true;
   await wait(800);
   await page.evaluate(()=>{
     const orig=window.fetch;
     let polls=0;
     window.syncMock={stale:true, calls:0, submissions:0, scenario:"initial"};
     const mock=window.syncMock;
     const task={task_id:'mock25',status:'running',total_targets:2,completed_targets:0,
       current_target:'测试会话',inserted_messages:0,matched_messages:0,media_ready:0,media_missing:0,
       conversation_ids:[],batches:[],errors:[],created_job_ids:[]};
     const status={available:true,connected:false,client_running:true};
     window.fetch=(url,ops)=>{
       if(!String(url).includes('/collectors/'))return orig(url,ops);
       const u=String(url).split("?")[0];
       const platform=u.includes('wechat')?'wechat':'qq';
       const wx=platform==='wechat';
       const isQQRefresh=!wx && u.endsWith("/connect") && JSON.parse(ops.body).archive_after_refresh;
       if(isQQRefresh) {
         mock.calls++;
         if(mock.scenario==="failure")return Promise.resolve(new Response(JSON.stringify({detail:"测试刷新失败"}),{status:400,statusText:'Bad Request'}));
         mock.stale=false;
       }
       let data=u.endsWith('/status')?{wechat:status,qq:status}:u.endsWith('/sessions')?{
         account_avatar_key:!wx && mock.scenario==="account" ? "different" : "fixture_"+platform,
         snapshot_state:wx?undefined:(mock.stale?"stale":"current"),
         snapshot_at_ms:1756046900000,
         items:!wx && mock.scenario==="missing"?[]:[{platform,external_chat_id:'sample_'+platform,chat_type:'group',
            title:wx?'周末徒步小队':(mock.stale?'合成群聊':'合成群聊 · 更新后'),message_count:wx?93:2,last_time_ms:mock.stale?1756046900000:1756133300000}]
       }:u.endsWith('/connect')?{...status,connected:true,self_name:"小周",qq_refresh_id:isQQRefresh?"fixture-"+mock.calls:null}:null;
       if(isQQRefresh) return new Promise(resolve=>setTimeout(()=>resolve(new Response(JSON.stringify(data))),520));
       if(u.endsWith('/archive-now')) {
         mock.submissions++;window.testRequest=JSON.parse(ops.body);
         data=task;
       }
       if(u.endsWith('/tasks/mock25')){
          if(!polls++)return Promise.reject(Error('test disconnect'));
          data={...task,status:'completed',completed_targets:2,conversation_ids:[3,2],
            batches:[{batch_id:12,title:"周末徒步小队",inserted_count:0,total_records:111,last_message_ms:1756046900000}]};
       }
       if(!data) throw Error("Unknown collector call");
       return Promise.resolve(new Response(JSON.stringify(data),{headers:{"Content-Type":"application/json"}}));
     };
   });
   await nav("collect");
   await id('connect-wechat').click();await wait(330);
   await id('session-picker').getByText('周末徒步小队',{exact:true}).click();
   await id('connect-qq').click();await wait(330);
   await id('session-picker').getByText('合成群聊',{exact:true}).click();
   assert((await id('status-qq').innerText()).includes("快照已过期"));
   assert.equal(await page.evaluate(()=>window.syncMock.calls),0);
   assert((await id('confirm-archive').innerText()).includes('2'));
   const cb=page.locator('input[aria-controls="collector-media-types"]');
   if(await cb.isChecked())await cb.click();
   await wait(250);
   await cb.click();await wait(280);
   assert.equal(await page.locator('#collector-media-types label').count(),4);
   const confirm=id('confirm-archive');
   await confirm.scrollIntoViewIfNeeded();
   assert(await confirm.isEnabled());
   assert.equal(await confirm.innerText(),"刷新并归档 · 2");
   await page.mouse.move(780,3);
   await capture('submit-simulated');
   await page.evaluate(()=>window.syncMock.scenario="failure");
   await confirm.click();
   await page.getByText("测试刷新失败",{exact:true}).waitFor();
   assert.equal(await page.evaluate(()=>window.syncMock.submissions),0);
   assert.equal(await id("session-picker").locator('label input.sr-only:checked').count(),2);
   assert(await confirm.isEnabled());
   await page.evaluate(()=>window.syncMock.scenario="success");
   await confirm.click();
   assert(await confirm.isDisabled());
   await capture("refreshing-simulated");
   await page.getByText("重新查询",{exact:true}).waitFor();
   const request=await page.evaluate(()=>window.testRequest);
   assert.equal(request.targets.length,2);
   assert.equal(request.qq_refresh_id,"fixture-2");
   assert.equal(request.qq_account_key,"fixture_qq");
   assert.equal(request.targets.find(s=>s.platform==="qq").title,"合成群聊 · 更新后");
   assert.equal(request.include_media,true);
   assert.equal(await page.evaluate(()=>window.syncMock.submissions),1);
   assert(!(await id('status-qq').innerText()).includes("快照已过期"));
   await page.getByText("重新查询",{exact:true}).click();
   await page.getByText("立即浏览已归档消息",{exact:true}).waitFor();
   await wait(450);
   assert(await id('session-picker').isVisible());
   assert((await id("archive-coverage").innerText()).includes("本次读到"));
   await page.getByText("已核对，无新增消息",{exact:false}).waitFor();
   await capture("coverage-simulated");
   await page.getByText("立即浏览已归档消息",{exact:true}).click();
   await id("messages-pager-label").waitFor();
   await wait(450);
   const counts=(await id("messages-pager-label").innerText()).match(/\d+/g);
   assert(counts && counts[1]===counts[2] && Number(counts[0])>1);
   results.lastPage=counts;
   await nav("collect");
   for(const scenario of ["account","missing"]){
     await page.evaluate(()=>{window.syncMock.scenario="initial"; window.syncMock.stale=true});
     await id('connect-qq').click();await wait(330);
     await id('session-picker').getByText('合成群聊',{exact:true}).click();
     await page.evaluate(s=>window.syncMock.scenario=s,scenario);
     await confirm.click();
     await page.getByText(scenario==="account"?"QQ 账号已变化":"刷新后未找到",{exact:false}).waitFor();
     assert.equal(await page.evaluate(()=>window.syncMock.submissions),1);
   }
   results.refreshMock=await page.evaluate(()=>window.syncMock);
   results.simulated='Refresh with QQ+WeChat, retry, retained selection, progress recovery, last page, account mismatch and missing group';
   fs.writeFileSync(path.join(qa,'restart.json'),JSON.stringify(results,null,2));

   }
   assert.deepEqual(results.errors,[]);
   console.log(test,"passed");
 }catch(e){
   await page?.screenshot({path:path.join(qa,'failure.png')}).catch(()=>{});
   throw e;
 }finally{await app.close()}
}
(async()=>{
 const stages=process.argv.includes('--sync-only') ? ['sync'] :
   process.argv.includes('--interactions-only') ? ['interactions'] :
   process.argv.includes('--history-only') ? ['long-history'] :
   process.argv.includes('--appearance-only') ? ['appearance','appearance-restart'] :
   ['sync','views','interactions','restart','appearance','appearance-restart','long-history'];
 for(const stage of stages) await session(stage);
})().catch(e=>{console.error(e);process.exitCode=1})
