/* Regression browser fixture: no real student data, no paid requests. */
const {chromium}=require("playwright");
const http=require("http"),fs=require("fs"),path=require("path"),assert=require("assert");
const root=path.resolve(__dirname,"../web");
const T="a".repeat(64),P="b".repeat(64);
const subjects=["민법","특허법","상표법","디자인보호법","물리","화학","생물","지구과학"];
const catalog=subjects.map(subject=>({subject,chunks:5,eligible_chunks:4,review_chunks:1,
 generated:0,shared_drafts:0,personal_drafts:0,total:0,new:0,due:0,future:0,
 ...(subject==="민법"?{total:2,new:2,generated:2}:subject==="물리"?{total:1,future:1,generated:1}:
 subject==="디자인보호법"?{eligible_chunks:0,review_chunks:5}:subject==="상표법"?{generated:1,shared_drafts:1}:subject==="특허법"?{generated:1,personal_drafts:1}:{})}));
const stats={due_reviews:0,new:2,review_count:0,accuracy:null,available_questions:3,subjects:[
 {subject:"민법",available_questions:2,new:2,due_reviews:0,accuracy:null},
 {subject:"물리",available_questions:1,new:0,due_reviews:0,accuracy:null}]};
const topics=[{id:T,subject:"민법",name:"민법총칙",total:2,due:0,new:2,future:0},
 {id:P,subject:"물리",name:"운동 법칙",total:1,due:0,new:0,future:1}];
const q={question_id:"q_physics",subject:"물리",question_text:String.raw`힘은 ____과 가속도의 곱이다. 알짜힘 mg - kv = ma 이고, (mg-kv_{t}=0)인 경우 v_{t} = \frac{mg}{k} 이다. 낙하 속도는 v = v_{t}(1−e^{−\frac{k}{m}t}) 이다.`,question_status:"approved",queue_type:"review",difficulty:"medium",question_version:T};
(async()=>{
 const server=http.createServer((req,res)=>{
  const name=req.url==="/"? "index.html":req.url.slice(1).split("?")[0];
  const f=path.join(root,name);
  if(!fs.existsSync(f)||!fs.statSync(f).isFile()){res.writeHead(404);res.end();return}
  res.writeHead(200,{"Content-Type":name.endsWith(".js")?"application/javascript":name.endsWith(".css")?"text/css":"text/html"});
  res.end(fs.readFileSync(f));
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser,page;
 try{
  browser=await chromium.launch({headless:true,args:["--no-sandbox"]});
  page=await browser.newPage({viewport:{width:390,height:844},serviceWorkers:"block"});
  const errors=[],requests=[];let failTopics=false;
  page.on("pageerror",e=>{errors.push(e.message);console.error("pageerror",e.message)});
  await page.route("**/api/**",async route=>{
    const req=route.request(),u=new URL(req.url());let data;
    requests.push(u.pathname);
    switch(u.pathname){
    case "/api/auth/me":data={username:"fixture",api_key_saved:true};break;
    case "/api/dashboard":data={mode:"study",stats,subject_catalog:catalog,activity:Array.from({length:7},(_,i)=>({day:"2026-12-"+String(16+i),count:0})),weak_questions:[],history:[]};break;
    case "/api/topics":
      if(failTopics){failTopics=false;await route.fulfill({status:503,json:{detail:"일시적인 연결 오류"}});return;}
      data={topics,subjects:catalog};break;
    case "/api/queue":
      assert.equal(u.searchParams.get("subject"),"물리");
      assert.equal(u.searchParams.get("practice"),"true");
      assert.equal(u.searchParams.get("topic"),P);
      data={questions:[q]};break;
    case "/api/reviews":
      assert.equal(req.postDataJSON().practice,true);
      assert.equal(req.postDataJSON().answer,String.raw`질량 (m = \frac{F}{a})`);
      data={verdict:"correct",reference_answer:"질량",reason:String.raw`F=ma 이므로 m = \frac{F}{a}`,feedback:String.raw`a = \frac{dv}{dt}`,practice:true,recorded:false};break;
    case "/api/account/pdf-imports":data={jobs:[]};break;
    case "/api/personal":case "/api/scope/questions":data={questions:[]};break;
    default:throw Error("Unexpected route "+u.pathname);
    }
    await route.fulfill({json:data});
  });
  await page.goto("http://127.0.0.1:"+server.address().port);
  await page.locator(".subject-grid").waitFor();
  assert.equal(await page.locator(".subject-grid [data-subject]").count(),8);
  // Source-only subjects are navigable, never counted as quiz questions.
  await page.locator('[data-subject="화학"]').click();
  await page.locator(".availability-notice").getByText("화학 · 문제 미생성",{exact:true}).waitFor();
  assert.equal(await page.locator("#subjectSelect option").count(),9);
  assert(await page.locator('[data-action="start-selected"]').isDisabled());
  assert(await page.getByRole("button",{name:"PDF로 문제 만들기",exact:true}).isVisible());
  await page.locator("#subjectSelect").selectOption("디자인보호법");
  await page.locator(".availability-notice").getByText("디자인보호법 · 원문 검수 필요",{exact:true}).waitFor();
  assert(await page.locator('[data-action="start-selected"]').isDisabled());
  await page.locator("#subjectSelect").selectOption("상표법");
  await page.locator(".availability-notice").getByText("상표법 · 공용 문제 승인 필요",{exact:true}).waitFor();
  await page.locator("#subjectSelect").selectOption("특허법");
  await page.locator(".availability-notice").getByText("특허법 · 내 문제 검수 필요",{exact:true}).waitFor();
  assert(await page.getByRole("button",{name:"내 문제 검수",exact:true}).isVisible());
  await page.locator("#subjectSelect").selectOption("물리");
  await page.getByText(/지금 이 범위에는 예정된 복습/).waitFor();
  assert(await page.locator('[data-action="start-selected"]').isDisabled());
  await page.locator("#practiceSelect").selectOption("practice");
  await page.locator('[data-topic="'+P+'"]').check();
  await page.locator('[data-action="start-selected"]').click();
  await page.locator(".question").waitFor();
  assert((await page.locator(".question").innerText()).includes("가속도"));
  // Native MathML on the actual quiz, not literal TeX or a screenshot.
  const math=page.locator(".question math");
  assert(await math.count()>2);
  assert.equal(await page.locator(".question .blank").count(),1);
  assert(await page.locator(".question msub").count()>=3);
  assert(await page.locator(".question msup").count()>=1);
  assert(await page.locator(".question mfrac").count()>=2);
  assert(!(await page.locator(".question").innerText()).includes("v_{t}"));
  const fraction=await page.locator(".question mfrac").first().evaluate(el=>{
    const [a,b]=Array.from(el.children).map(x=>x.getBoundingClientRect());
    return {ns:el.namespaceURI,stacked:a.bottom<=b.top+2,dx:Math.abs(a.x+a.width/2-b.x-b.width/2)};
  });
  assert.equal(fraction.ns,"http://www.w3.org/1998/Math/MathML");
  assert(fraction.stacked&&fraction.dx<4,JSON.stringify(fraction));
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.locator("#answer").fill(String.raw`질량 (m = \frac{F}{a})`);
  await page.getByRole("button",{name:"채점하기",exact:true}).click();
  await page.getByText("자유 복습 · 복습 주기 유지",{exact:true}).waitFor();
  assert(await page.locator("#gradeFeedback mfrac").count()>=3);
  // Validate chemical scripts and injection escaping in the running renderer.
  const chemistry=await page.evaluate(()=>{
    const container=document.createElement("div");
    container.innerHTML=RecallMath.render(String.raw`H2O, CO_{2}, Ca^{2+}, <img src=x onerror=alert(1)>`,"화학");
    return {sub:container.querySelectorAll("math msub").length,sup:container.querySelectorAll("math msup").length,img:container.querySelectorAll("img").length};
  });
  assert.deepStrictEqual(chemistry,{sub:2,sup:1,img:0});
  await page.getByRole("button",{name:"다음 문제",exact:true}).click();
  await page.getByText("1문제 복습 완료",{exact:true}).waitFor();
  const visibleNav=async name=>page.locator('[data-nav="'+name+'"]:visible').first().click();
  await visibleNav("home");
  failTopics=true;
  await page.getByRole("button",{name:"주제 선택",exact:true}).click();
  await page.getByText("일시적인 연결 오류",{exact:true}).waitFor();
  assert.equal(await page.locator("#subjectSelect option").count(),9);
  assert(await page.locator('[data-action="start-selected"]').isDisabled());
  await page.getByRole("button",{name:"다시 조회",exact:true}).click();
  await page.locator('[data-topic="'+T+'"]').waitFor();
  assert.equal(await page.locator("#subjectSelect option").count(),9);
  await visibleNav("weak");
  await page.getByRole("heading",{name:"취약 개념",exact:true}).waitFor();
  await visibleNav("stats");
  await page.getByRole("heading",{name:"학습 통계",exact:true}).waitFor();
  await visibleNav("settings");
  await page.getByRole("heading",{name:"계정 설정",exact:true}).waitFor();
  assert(await page.getByText("연결 확인됨",{exact:true}).isVisible());
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  assert.deepStrictEqual(errors,[]);
  console.log("Review UI: 8 corpus subjects, zero/draft/source states, future card practice, answer grading, native MathML layout, raw answer preserved, retry and navigation OK");
 }catch(e){if(page)console.error("Screen:",(await page.locator("body").innerText()).slice(0,2500));throw e}
 finally{if(browser)await browser.close();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
