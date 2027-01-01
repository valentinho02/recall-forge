/* No real account, model calls or external push. Simulate the authenticated API
   at phone viewport size and verify persistent UI / state transitions. */
const {chromium}=require("playwright");
const http=require("http"),fs=require("fs"),path=require("path"),assert=require("assert");
const root=path.resolve(__dirname,"../web"),V="a".repeat(64);
const nativeMode=process.env.NATIVE_ALARM_TEST==="1";
const cards=[0,1].map(i=>({question_id:"q_"+i,subject:"특허법",question_text:"문제 "+(i+1)+"의 핵심은 ____.",question_status:"approved",queue_type:"new",difficulty:"medium",question_version:V}));
const catalog=[{subject:"특허법",total:2,new:2,due:0,future:0,chunks:2,generated:2,eligible_chunks:2}];
const stats={due_reviews:0,new:2,review_count:0,accuracy:null,available_questions:2,subjects:[{subject:"특허법",available_questions:2,new:2,due_reviews:0,accuracy:null}]};
let checkpoint=null,revision=0,alarms=[],pushKey=null,keys=[],reviewCalls=0,nextId=0;
const storedQuestion={prompt:"정의의 핵심은?",options:["자연법칙, 기술적 사상","오답","틀린 답","다른 답"],subject:"특허법",answer_index:0};
const publicAlarm=a=>({...a,question:a.active?{prompt:storedQuestion.prompt,options:storedQuestion.options,subject:storedQuestion.subject}:undefined,correct_text:a.active&&a.phase==="transcribe"?storedQuestion.options[storedQuestion.answer_index]:undefined});
const makeAlarm=b=>({...b,alarm_id:"00000000-0000-4000-8000-"+String(++nextId).padStart(12,"0"),phase:"scheduled",enabled:true,active:false,index:0,total:b.question_count,due_at:new Date(Date.now()+3600000).toISOString(),push_enabled:false,legacy:false,last_notice:null});
(async()=>{
 const server=http.createServer((req,res)=>{
   const url=new URL(req.url,"http://localhost");
   const f=path.join(root,url.pathname==="/"?"index.html":url.pathname.slice(1));
   if(!fs.existsSync(f)||!fs.statSync(f).isFile()){res.writeHead(404);res.end();return}
   res.writeHead(200,{"Content-Type":f.endsWith(".js")?"application/javascript":f.endsWith(".css")?"text/css":"text/html"});res.end(fs.readFileSync(f));
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser,page;
 const errors=[];
 try{
   browser=await chromium.launch({headless:true,args:["--no-sandbox"],...(process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{})});
   page=await browser.newPage({viewport:{width:390,height:844},serviceWorkers:"block"});
   page.setDefaultTimeout(15000);page.on("pageerror",e=>errors.push(e.message));page.on("dialog",d=>d.accept());
   // Simulate iOS audio routing and capture Web Audio calls. This tests the
   // control logic; real speaker volume/mute behavior needs an actual iPhone.
   await page.addInitScript(()=>{
     const metrics=globalThis.__alarmAudioTest={starts:[],peak:0,immediateStops:0};
     Object.defineProperty(navigator,"audioSession",{configurable:true,value:{type:"ambient"}});
     const param=(report=()=>{})=>({setValueAtTime:report,linearRampToValueAtTime:report,exponentialRampToValueAtTime:report});
     globalThis.AudioContext=class{
       state="running";destination={};
       get currentTime(){return performance.now()/1000}
       resume(){this.state="running";return Promise.resolve()}
       close(){this.state="closed";return Promise.resolve()}
       createGain(){return {gain:param(v=>{metrics.peak=Math.max(metrics.peak,v)}),connect(){},disconnect(){}}}
       createOscillator(){
         const context=this;
         return {frequency:param(),type:"sine",connect(){},disconnect(){},
           start(when){metrics.starts.push({type:this.type,when})},
           stop(when){if(when<=context.currentTime+0.001)metrics.immediateStops++}};
       }
     };
   });
   if(nativeMode)await page.addInitScript(()=>{
     globalThis.__nativeAlarm={calls:[],allow:false,authorization:"notDetermined",fail:false};
     const bridge={postMessage:async payload=>{
       const state=globalThis.__nativeAlarm;
       state.calls.push(structuredClone(payload));
       if(payload.action==="authorize"){
         state.authorization=state.allow?"authorized":"denied";
         return {authorization:state.authorization,registered:[],errors:{}};
       }
       if(payload.action==="clear")return {authorization:state.authorization,registered:[],errors:{}};
       if(payload.action==="sync"){
         const ids=payload.alarms.filter(a=>a.enabled).map(a=>a.alarm_id);
         return {authorization:state.authorization,registered:state.authorization==="authorized"&&!state.fail?ids:[],
                 errors:state.fail?{device:"등록 실패"}:{}};
       }
       throw Error("unknown bridge action");
     }};
     Object.defineProperty(window,"webkit",{configurable:true,value:{messageHandlers:{recallForgeAlarm:bridge}}});
   });
   await page.route("**/api/**",async route=>{
     const req=route.request(),u=new URL(req.url()),method=req.method();let data;
     switch(u.pathname){
       case "/api/auth/me":data={username:"fixture",api_key_saved:true,study_session_supported:true};break;
       case "/api/dashboard":data={mode:"study",stats,subject_catalog:catalog,activity:[],weak_questions:[],history:[]};break;
       case "/api/topics":data={subjects:catalog,topics:[{id:V,subject:"특허법",name:"총칙",total:2,new:2,due:0,future:0}]};break;
       case "/api/queue":data={questions:cards};break;
       case "/api/study-session":
         if(method==="PUT"){const b=req.postDataJSON();if(b.revision>=revision){revision=b.revision;checkpoint=b.state}data={saved:true}}
         else data={state:checkpoint,revision};break;
       case "/api/reviews":
         reviewCalls++;assert.equal(req.postDataJSON().answer,"작성하다가 나감");
         assert.equal(req.postDataJSON().attempt_id,checkpoint.attempt);
         data={verdict:"incorrect",rating:"again",recorded:true,question_id:"q_0",reference_answer:"자연법칙을 이용한 기술적 사상의 창작으로서 고도",reason:"키워드 누락",next_due_at_kst:"2026-12-31T23:50:00+09:00"};break;
       case "/api/keywords/q_0":
         if(method==="PUT"){keys=req.postDataJSON().keywords;assert.deepEqual(keys,["자연법칙","기술적 사상","창작","고도"])}
         data={keywords:keys};break;
       case "/api/alarm":
         if(method==="POST"){
           const b=req.postDataJSON();assert(!("questions" in b));assert.equal(b.question_count,1);
           const a=makeAlarm(b);alarms.push(a);data={alarm:publicAlarm(a)};
         }else data={alarms:alarms.map(publicAlarm),push_key:pushKey};break;
       case "/api/alarm/answer":{
         const b=req.postDataJSON(),alarm=alarms.find(a=>a.alarm_id===b.alarm_id),q=storedQuestion;
         assert.equal(b.occurrence_id,alarm.occurrence_id);let completed=false;
         if(alarm.phase==="choice"&&b.choice!==q.answer_index)alarm.phase="transcribe";
         else if(alarm.phase==="choice"||b.transcription===q.options[q.answer_index]){
           alarm.index++;completed=alarm.index===alarm.total;
           if(completed){alarm.phase=alarm.weekdays.length?"scheduled":"completed";alarm.enabled=!!alarm.weekdays.length;alarm.active=false;alarm.index=0;alarm.due_at=new Date(Date.now()+86400000).toISOString()}
         }
         data={alarm:publicAlarm(alarm),completed};break;}
       default:{
         const a=alarms.find(a=>u.pathname==="/api/alarm/"+a.alarm_id);
         if(!a)throw Error("unexpected API "+u.pathname);
         if(method==="PUT"){Object.assign(a,req.postDataJSON());data={alarm:publicAlarm(a)}}
         else if(method==="PATCH"){a.enabled=req.postDataJSON().enabled;a.phase=a.enabled?"scheduled":"disabled";data={alarm:publicAlarm(a)}}
         else if(method==="DELETE"){alarms=alarms.filter(x=>x!==a);data={deleted:true}}
         else throw Error("unexpected method "+method);
       }
     }
     await route.fulfill({json:data});
   });
   const base="http://127.0.0.1:"+server.address().port;
   await page.goto(base);await page.getByRole("button",{name:"주제 선택",exact:true}).click();
   await page.locator('[data-topic="'+V+'"]').waitFor();
   await page.locator('[data-action="start-selected"]').click();
   await page.locator("#answer").waitFor();
   await Promise.all([page.waitForResponse(r=>r.url().endsWith("/api/study-session")&&r.request().postDataJSON()?.state?.answer==="작성하다가 나감"),
     page.locator("#answer").fill("작성하다가 나감")]);
   const attempt=checkpoint.attempt;
   await page.reload();
   await page.locator("#answer").waitFor();assert.equal(await page.locator("#answer").inputValue(),"작성하다가 나감");
   assert.equal(checkpoint.attempt,attempt);
   await page.locator('#answerForm button[type="submit"]').click();
   await page.getByText(/기억 안 남\(Again\)으로 자동 기록/).waitFor();
   await page.getByRole("button",{name:"키워드 지정 / 수정"}).click();
   await page.locator("#keywordInput").fill("자연법칙, 기술적 사상, 창작, 고도");
   await page.getByRole("button",{name:"키워드 저장"}).click();await page.getByText(/다음 채점부터 적용됩니다/).waitFor();
   await page.getByRole("button",{name:"다음 문제",exact:true}).click();
   await page.locator("#answer").waitFor();
   await Promise.all([page.waitForResponse(r=>r.url().endsWith("/api/study-session")&&r.request().postDataJSON()?.state?.answer==="둘째 문제 초안"),
     page.locator("#answer").fill("둘째 문제 초안")]);
   await page.reload();await page.locator("#answer").waitFor();
   assert.equal(await page.locator("#answer").inputValue(),"둘째 문제 초안");
   assert.equal(reviewCalls,1);
   await page.locator('[data-nav="alarm"]:visible').first().click();
   await page.locator("#alarmSetup").waitFor();
   assert.equal(await page.locator("#alarmTime").inputValue(),"07:00");
   assert.equal(await page.locator("#alarmCount").inputValue(),"1");
   assert.equal(await page.locator('[name="prompt0"]').count(),0);
   if(nativeMode){
     await page.getByText("iPhone 시스템 알람",{exact:true}).first().waitFor();
     await page.getByRole("button",{name:"알람 저장",exact:true}).click();
     await page.getByText(/알람 권한을 허용해야 합니다/).waitFor();
     assert.equal(alarms.length,0);
     await page.evaluate(()=>{__nativeAlarm.allow=true});
     await page.getByRole("button",{name:"시스템 알람 권한 허용",exact:true}).click();
     await page.getByText("권한 허용됨",{exact:true}).waitFor();
   }else{
   await page.getByRole("button",{name:"알람음 테스트 (3초)",exact:true}).click();
   await page.getByRole("button",{name:"테스트 중지",exact:true}).waitFor();
   assert.equal(await page.evaluate(()=>navigator.audioSession.type),"playback");
   assert(await page.evaluate(()=>__alarmAudioTest.peak>=0.6&&__alarmAudioTest.peak<1));
   assert(await page.evaluate(()=>__alarmAudioTest.starts.length>=3&&__alarmAudioTest.starts.every(x=>x.type==="square")));
   // Automatic preview timeout restores the original session and stops sound.
   await page.getByRole("button",{name:"알람음 테스트 (3초)",exact:true}).waitFor();
   assert.equal(await page.evaluate(()=>navigator.audioSession.type),"ambient");
   const initialStops=await page.evaluate(()=>__alarmAudioTest.immediateStops);
   await page.getByRole("button",{name:"알람음 테스트 (3초)",exact:true}).click();
   await page.getByRole("button",{name:"테스트 중지",exact:true}).click();
   assert.equal(await page.evaluate(()=>navigator.audioSession.type),"ambient");
   assert(await page.evaluate(n=>__alarmAudioTest.immediateStops>n,initialStops));
   assert.equal(await page.locator("#alarmTime").inputValue(),"07:00");
   }
   await page.locator("#alarmSubject").selectOption("특허법");
   await page.getByRole("button",{name:"평일",exact:true}).click();
   await page.getByRole("button",{name:"알람 저장",exact:true}).click();
   await page.locator(".alarm-list-item").waitFor();
   if(nativeMode){
     await page.getByText(/iPhone 시스템 알람 등록됨/).waitFor();
     const sync=await page.evaluate(()=>__nativeAlarm.calls.filter(c=>c.action==="sync").at(-1));
     assert.equal(sync.alarms.length,1);
     assert(!("question" in sync.alarms[0]));assert(!("correct_text" in sync.alarms[0]));
     await page.evaluate(()=>{__nativeAlarm.fail=true});
   }
   const alarm=alarms[0];assert.deepEqual(alarm.weekdays,[0,1,2,3,4]);assert.equal(alarm.subject,"특허법");
   await page.getByRole("button",{name:"+ 알람 추가",exact:true}).click();
   await page.locator("#alarmTime").fill("08:00");
   await page.getByRole("button",{name:"알람 저장",exact:true}).click();
   await page.waitForFunction(()=>document.querySelectorAll(".alarm-list-item").length===2);
   if(nativeMode){
     await page.getByText(/서버에는 저장했지만 iPhone 시스템 알람은 등록되지 않았습니다/).waitFor();
     await page.evaluate(()=>{__nativeAlarm.fail=false});
     await page.getByRole("button",{name:"시스템 알람 다시 동기화",exact:true}).click();
     await page.waitForFunction(()=>document.querySelectorAll(".alarm-list-item")[1].innerText.includes("iPhone 시스템 알람 등록됨"));
   }
   const second=page.locator(".alarm-list-item").nth(1);
   await second.getByRole("switch").click();
   await page.waitForFunction(()=>document.querySelectorAll(".alarm-list-item")[1].querySelector('[role="switch"]').getAttribute("aria-checked")==="false");
   await second.getByRole("button",{name:"편집",exact:true}).click();
   await page.locator("#alarmTime").fill("09:00");
   await page.getByRole("button",{name:"알람 저장",exact:true}).click();
   await page.getByText("09:00",{exact:true}).waitFor();
   await second.getByRole("button",{name:"삭제",exact:true}).click();
   await page.waitForFunction(()=>document.querySelectorAll(".alarm-list-item").length===1);
   // Scheduler fires the alarm while the learner is in another view.
   alarm.active=true;alarm.phase="choice";alarm.occurrence_id="occurrence-1";alarm.due_at=new Date().toISOString();
   await page.locator('[data-nav="home"]:visible').first().click();
   await page.getByRole("heading",{name:"알람이 울리고 있어요",exact:true}).waitFor();
   if(!nativeMode)assert.equal(await page.evaluate(()=>navigator.audioSession.type),"playback");
   await page.locator('[data-alarm-choice="1"]').click();
   await page.locator("#alarmText").waitFor();
   await page.locator("#alarmText").fill("자연법칙,기술적 사상");
   await page.locator("#alarmTranscription button").click();
   await page.getByText(/정확한 철자, 띄어쓰기와 문장부호/).waitFor();
   assert.equal(alarm.phase,"transcribe");
   if(!nativeMode)assert.equal(await page.evaluate(()=>navigator.audioSession.type),"playback");
   await page.reload();await page.locator("#alarmText").waitFor();
   if(nativeMode)await page.evaluate(()=>{__nativeAlarm.authorization="authorized";__nativeAlarm.allow=true});
   if(!nativeMode)await page.getByRole("button",{name:"알람 소리 켜기",exact:true}).click();
   if(!nativeMode)assert.equal(await page.evaluate(()=>navigator.audioSession.type),"playback");
   await page.locator("#alarmText").fill("자연법칙, 기술적 사상");
   await page.locator("#alarmTranscription button").click();
   await page.getByText(/모든 문제를 완료했어요/).waitFor();
   assert.equal(alarm.phase,"scheduled");assert.equal(alarm.enabled,true);
   if(nativeMode){
     const completion=await page.evaluate(()=>__nativeAlarm.calls.filter(c=>c.action==="sync"&&c.completed.length).at(-1));
     assert(completion.completed.includes(alarm.alarm_id));
   }else{
     assert.equal(await page.evaluate(()=>navigator.audioSession.type),"ambient");
     assert(await page.evaluate(()=>__alarmAudioTest.immediateStops>0));
   }
   await page.locator('[data-nav="study"]:visible').first().click();
   await page.locator("#answer").waitFor();assert.equal(await page.locator("#answer").inputValue(),"둘째 문제 초안");
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   assert.deepStrictEqual(errors,[]);
   console.log("Mobile loud alarm, preview timeout, media-session restoration, strict transcription, persistent checkpoint and keyword rubric passed.");
 }catch(e){if(page)console.error((await page.locator("body").innerText()).slice(0,4000));throw e}
 finally{if(browser)await browser.close();await new Promise(r=>server.close(r))}
})().catch(e=>{console.error(e);process.exitCode=1});
