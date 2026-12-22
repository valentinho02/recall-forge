// Scheduled review regression: Upstage auth failure, explicit key replacement,
// delayed stats, same-attempt recovery, all verdicts, and exact session counts.
const {chromium}=require("playwright");
const http=require("http"),fs=require("fs"),path=require("path"),assert=require("assert");
const root=path.resolve(__dirname,"../web");
const V="a".repeat(64);
const cards=Array.from({length:4},(_,i)=>({question_id:"q_fixture_"+i,subject:"민법",question_text:"학습 문제 "+(i+1)+"의 답은 ____이다.",question_status:"approved",queue_type:"new",difficulty:"medium",question_version:V}));
const counts={correct:0,partial:0,incorrect:0};
let recorded=0,credentialsChanged=false,authFailures=0,reviewRequests=0,failedPayload=null,firstPayload=null,heldDashboard=false;
let releaseDashboard;const dashboardGate=new Promise(r=>releaseDashboard=r);
const at="2026-12-24T09:00:00+09:00";
const catalog=()=>[{subject:"민법",chunks:8,eligible_chunks:8,review_chunks:0,generated:4,shared_drafts:0,personal_drafts:0,total:4,new:4-recorded,due:0,future:recorded}];
const summary=()=>({mode:"test",stats:{due_reviews:0,new:4-recorded,review_count:recorded,accuracy:recorded?counts.correct/recorded:null,available_questions:4,subjects:[{subject:"민법",available_questions:4,new:4-recorded,due_reviews:0,accuracy:recorded?counts.correct/recorded:null}]},subject_catalog:catalog(),activity:Array.from({length:7},(_,i)=>({day:"2026-12-"+(16+i),count:i===6?recorded:0})),weak_questions:[],history:[]});
(async()=>{
 const server=http.createServer((req,res)=>{
   const name=req.url==="/"? "index.html":req.url.slice(1).split("?")[0];
   const f=path.join(root,name);
   if(!fs.existsSync(f)||!fs.statSync(f).isFile()){res.writeHead(404);res.end();return;}
   res.writeHead(200,{"Content-Type":name.endsWith(".js")?"application/javascript":name.endsWith(".css")?"text/css":"text/html"});res.end(fs.readFileSync(f));
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser,page;
 try{
   browser=await chromium.launch({headless:true,args:["--no-sandbox"]});
   page=await browser.newPage({viewport:{width:390,height:844},serviceWorkers:"block"});page.setDefaultTimeout(12000);
   const errors=[];page.on("pageerror",e=>{errors.push(e.message);console.error("pageerror",e.message)});
   await page.route("**/api/**",async route=>{
     const req=route.request(),url=new URL(req.url());let data;
     switch(url.pathname){
     case "/api/auth/me":data={username:"fixture",api_key_saved:true};break;
     case "/api/dashboard":
       if(recorded===1&&!heldDashboard){heldDashboard=true;await dashboardGate;}
       data=summary();break;
     case "/api/topics":data={subjects:catalog(),topics:[{id:V,subject:"민법",name:"총칙",total:4,new:4-recorded,due:0,future:recorded}]};break;
     case "/api/queue":assert.equal(url.searchParams.get("practice"),"false");data={questions:cards};break;
     case "/api/account/api-key":assert.equal(req.method(),"PUT");assert.equal(req.postDataJSON().api_key,"fixture-replacement-key");credentialsChanged=true;data={api_key_saved:true};break;
     case "/api/reviews":{
       reviewRequests++;const payload=req.postDataJSON();
       assert.equal(payload.practice,false);
       if(!credentialsChanged){
         authFailures++;assert.equal(payload.question_id,cards[0].question_id);assert.equal(payload.answer,"첫 답안");
         firstPayload=payload;
         await route.fulfill({status:503,headers:{"X-RecallForge-Error":"upstage_auth"},json:{detail:"Upstage가 등록된 API 키를 인증하지 못했습니다."}});return;
       }
       if(payload.question_id===cards[0].question_id){assert.equal(payload.attempt_id,firstPayload.attempt_id);assert.equal(payload.answer,firstPayload.answer);}
       if(payload.question_id===cards[1].question_id&&!failedPayload){
         failedPayload=payload;
         await route.fulfill({status:503,json:{detail:"일시적인 연결 오류"}});return;
       }
       if(payload.question_id===cards[1].question_id)assert.deepStrictEqual(payload,failedPayload);
       const verdict=["correct","incorrect","partial","uncertain"][cards.findIndex(q=>q.question_id===payload.question_id)];
       const saved=verdict!=="uncertain";
       if(saved){recorded++;counts[verdict]++;}
       data={verdict,recorded:saved,question_id:payload.question_id,reason:"테스트 채점 이유",feedback:"복습 설명",reference_answer:"모범 답안",next_due_at_kst:saved?at:null};break;}
     default:throw Error("Unexpected route: "+url.pathname);
     }
     await route.fulfill({json:data});
   });
   await page.goto("http://127.0.0.1:"+server.address().port);
   await page.getByRole("button",{name:"주제 선택",exact:true}).click();
   await page.locator('[data-topic="'+V+'"]').waitFor();
   await page.locator('[data-action="start-selected"]').click();
   const answer=()=>page.locator("#answer"),feedback=()=>page.locator("#gradeFeedback");
   const completed=async n=>assert.equal(await page.locator("#quizCompleted").innerText(),n+" / 4");
   const submit=()=>page.locator('#answerForm button[type="submit"]').click();
   await answer().fill("첫 답안");await submit();
   await page.getByText("채점을 완료하지 못했습니다.",{exact:true}).waitFor();
   assert.equal(await answer().inputValue(),"첫 답안");await completed(0);
   assert(await page.locator('#answerForm button[type="submit"]').isDisabled());
   assert.equal(authFailures,1);assert.equal(recorded,0);
   await page.getByRole("button",{name:"API 키 설정 열기",exact:true}).click();
   await page.getByText("인증 실패",{exact:true}).waitFor();
   await page.locator("#apiKey").fill("fixture-replacement-key");
   await page.getByRole("button",{name:"키 저장",exact:true}).click();
   await page.getByText(/API 키 저장 완료/).waitFor();
   await page.getByRole("button",{name:"복습으로 돌아가기",exact:true}).click();
   assert.equal(await answer().inputValue(),"첫 답안");
   await submit();
   await feedback().waitFor();await completed(1);
   assert((await feedback().innerText()).includes("복습 기록 저장 완료"));
   assert.equal(recorded,1);
   // No dashboard response is available yet, but grading result and count are.
   assert.equal(await answer().count(),0);
   await page.getByRole("button",{name:"다음 문제",exact:true}).click();
   assert.equal(await answer().inputValue(),"");
   await answer().fill("둘째 답안");
   releaseDashboard();
   // Let the delayed read finish while the learner is composing the next answer.
   await page.waitForFunction(()=>document.getElementById("navDue")?.textContent==="3");
   assert.equal(await answer().inputValue(),"둘째 답안");
   await submit();
   await page.getByText("일시적인 연결 오류",{exact:true}).waitFor();
   assert.equal(await answer().getAttribute("readonly"),"");await completed(1);
   assert.equal(await answer().inputValue(),"둘째 답안");
   await page.getByRole("button",{name:"같은 답안 재시도",exact:true}).click();
   await feedback().waitFor();await completed(2);assert((await feedback().innerText()).includes("오답"));
   await page.getByRole("button",{name:"다음 문제",exact:true}).click();
   assert.equal(await answer().inputValue(),"");await answer().fill("셋째 답안");await submit();
   await feedback().waitFor();await completed(3);assert((await feedback().innerText()).includes("부분정답"));
   await page.getByRole("button",{name:"다음 문제",exact:true}).click();
   assert.equal(await answer().inputValue(),"");await answer().fill("넷째 답안");await submit();
   await feedback().waitFor();await completed(3);assert((await feedback().innerText()).includes("복습 기록에 반영하지 않았습니다."));
   await page.getByRole("button",{name:"다음 문제",exact:true}).click();
   await page.getByText("3문제 복습 완료",{exact:true}).waitFor();
   await page.getByText("정답 1 · 부분정답 1 · 오답 1",{exact:true}).waitFor();
   await page.getByText("검토 필요 1 · 건너뜀 0",{exact:true}).waitFor();
   assert.equal(recorded,3);assert.equal(authFailures,1);assert.equal(reviewRequests,6);
   assert.deepStrictEqual(errors,[]);
   console.log("Scheduled grading: unauthorized key recovery, instant count, delayed dashboard, exact retry, four verdicts and completion OK");
 }catch(e){if(page)console.error("Screen:",(await page.locator("body").innerText()).slice(0,3000));throw e}
 finally{releaseDashboard();if(browser)await browser.close();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
