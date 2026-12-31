/* No real account, model calls or external push. Simulate the authenticated API
   at phone viewport size and verify persistent UI / state transitions. */
const {chromium}=require("playwright");
const http=require("http"),fs=require("fs"),path=require("path"),assert=require("assert");
const root=path.resolve(__dirname,"../web"),V="a".repeat(64);
const cards=[0,1].map(i=>({question_id:"q_"+i,subject:"특허법",question_text:"문제 "+(i+1)+"의 핵심은 ____.",question_status:"approved",queue_type:"new",difficulty:"medium",question_version:V}));
const catalog=[{subject:"특허법",total:2,new:2,due:0,future:0,chunks:2,generated:2,eligible_chunks:2}];
const stats={due_reviews:0,new:2,review_count:0,accuracy:null,available_questions:2,subjects:[{subject:"특허법",available_questions:2,new:2,due_reviews:0,accuracy:null}]};
let checkpoint=null,revision=0,alarm=null,pushKey=null,keys=[],reviewCalls=0,storedAlarmQuestions=[];
const publicAlarm=()=>alarm?{...alarm,question:alarm.active?{prompt:storedAlarmQuestions[alarm.index].prompt,options:storedAlarmQuestions[alarm.index].options}:undefined,correct_text:alarm.active&&alarm.phase==="transcribe"?storedAlarmQuestions[alarm.index].options[storedAlarmQuestions[alarm.index].answer_index]:undefined}:null;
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
         if(method==="PUT"){
           const b=req.postDataJSON();storedAlarmQuestions=b.questions;alarm={alarm_id:"fixture-alarm",phase:"choice",active:false,index:0,total:b.questions.length,due_at:b.due_at,push_enabled:false};
         }data={alarm:publicAlarm(),push_key:pushKey};break;
       case "/api/alarm/answer":{
         const b=req.postDataJSON(),q=storedAlarmQuestions[alarm.index];
         if(alarm.phase==="choice"&&b.choice!==q.answer_index)alarm.phase="transcribe";
         else if(alarm.phase==="choice"||b.transcription===q.options[q.answer_index]){
           alarm.index++;alarm.phase=alarm.index===alarm.total?"completed":"choice";alarm.active=alarm.phase!=="completed";
         }
         data={alarm:publicAlarm()};break;}
       default:throw Error("unexpected API "+u.pathname);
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
   await page.locator('[name="prompt0"]').fill("정의의 핵심은?");
   for(const [i,value] of ["자연법칙, 기술적 사상","오답","틀린 답","다른 답"].entries())await page.locator('[name="option0-'+i+'"]').fill(value);
   await page.getByRole("button",{name:"알람 예약",exact:true}).click();
   await page.getByRole("heading",{name:"예약 완료",exact:true}).waitFor();
   // Scheduler fires the alarm while the learner is in another view.
   alarm.active=true;alarm.due_at=new Date().toISOString();
   await page.locator('[data-nav="home"]:visible').first().click();
   await page.getByRole("heading",{name:"알람이 울리고 있어요",exact:true}).waitFor();
   await page.locator('[data-alarm-choice="1"]').click();
   await page.locator("#alarmText").waitFor();
   await page.locator("#alarmText").fill("자연법칙,기술적 사상");
   await page.locator("#alarmTranscription button").click();
   await page.getByText(/정확한 철자, 띄어쓰기와 문장부호/).waitFor();
   assert.equal(alarm.phase,"transcribe");
   await page.reload();await page.locator("#alarmText").waitFor();
   await page.locator("#alarmText").fill("자연법칙, 기술적 사상");
   await page.locator("#alarmTranscription button").click();
   await page.getByText(/모든 문제를 완료했어요/).waitFor();
   assert.equal(alarm.phase,"completed");
   await page.locator('[data-nav="study"]:visible').first().click();
   await page.locator("#answer").waitFor();assert.equal(await page.locator("#answer").inputValue(),"둘째 문제 초안");
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
   assert.deepStrictEqual(errors,[]);
   console.log("Mobile quiz alarm, strict transcription, persistent checkpoint, keyword rubric and automatic Again passed.");
 }catch(e){if(page)console.error((await page.locator("body").innerText()).slice(0,4000));throw e}
 finally{if(browser)await browser.close();await new Promise(r=>server.close(r))}
})().catch(e=>{console.error(e);process.exitCode=1});
