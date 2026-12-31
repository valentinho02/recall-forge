const {chromium}=require("playwright");
const http=require("http"),fs=require("fs"),path=require("path"),assert=require("assert");
const root=path.resolve(__dirname,"../web");
const T="t_"+"a".repeat(24);
const stats={due_reviews:0,new:1,review_count:3,accuracy:2/3,available_questions:1,subjects:[{subject:"민법",available_questions:1,new:1,due_reviews:0,accuracy:2/3}]};
const question={question_id:"q_scope",subject:"민법",scope_topic:"소멸시효",question_text:"기간은 ____이다.",review_status:"draft",question_scope:"personal",evidence_pages:[15]};
(async()=>{
  const server=http.createServer((req,res)=>{
    const name=req.url==="/"?"index.html":req.url.slice(1).split("?")[0];
    const f=path.join(root,name);
    if(!fs.existsSync(f)||!fs.statSync(f).isFile()){res.writeHead(404);res.end();return;}
    res.writeHead(200,{"Content-Type":name.endsWith(".js")?"application/javascript":name.endsWith(".css")?"text/css":"text/html"});
    res.end(fs.readFileSync(f));
  });
  await new Promise(r=>server.listen(0,"127.0.0.1",r));
  const port=server.address().port;
  let browser,page;
  try{
    browser=await chromium.launch({headless:true,args:["--no-sandbox"]});
    page=await browser.newPage({viewport:{width:390,height:844},serviceWorkers:"block"});
    let statsReset=false, generated=false, analyzed=false, queue=false, approved=false, direct=false, jobPoll=0, photo=false, discarded=false, photoGraded=false, errors=[];
    page.on("pageerror",e=>{errors.push(e.message);console.error("pageerror",e.message)});
    page.on("dialog",d=>d.accept());
    await page.route("**/api/**",async route=>{
      const request=route.request(),u=new URL(request.url());let data; console.log(request.method(),u.pathname);
      switch(u.pathname){
        case "/api/auth/me":data={username:"inho",api_key_saved:true};break;
        case "/api/dashboard":data={mode:"study",stats:statsReset?{...stats,review_count:0,accuracy:null,accuracy_reset_at_kst:"2026-12-23T15:00:00+09:00",subjects:stats.subjects.map(x=>({...x,accuracy:null}))}:stats,activity:[{day:"2026-12-23",count:3}],weak_questions:[],history:[]};break;
        case "/api/stats/reset-accuracy":
          assert.deepStrictEqual(request.postDataJSON(),{confirmed:true});statsReset=true;
          data={reset:true,accuracy_reset_at_kst:"2026-12-23T15:00:00+09:00"};break;
        case "/api/account/pdf-imports":data={jobs:[{job_id:"fixture-external",filename:"external.pdf",state:"ready",result:{created:5,subject:"운영체제"}}]};break;
        case "/api/account/pdf-token":
          if(request.method()==="POST"){
            assert.equal(u.searchParams.get("confirmed"),"true");
            data={token:"rf_pdf_"+"a".repeat(43),expires_in_days:90};
          }else{ assert.equal(request.method(),"DELETE");data={revoked:true};}
          break;
        case "/api/scope/questions":data={questions:[...(generated?[{...question,personal_review_status:approved?"approved":null}]:[]),...(direct?[{...question,question_id:"q_pdf",subject:"운영체제",scope_topic:"가상 메모리",personal_review_status:"approved"}]:[])]};break;
        case "/api/personal":data={questions:generated?[{...question,personal_review_status:approved?"approved":null}]:[]};break;
        case "/api/personal/q_scope/preview":data={...question,question_version:"a".repeat(64),answer:"테스트 답",source:"fixture.pdf",evidence:"테스트 근거",source_ok:true};break;
        case "/api/personal/q_scope/decision":
          assert.equal(request.postDataJSON().decision,"approved");
          assert.equal(request.postDataJSON().question_version,"a".repeat(64));
          approved=true;data={question_id:"q_scope",decision:"approved"};break;
        case "/api/scope/direct":
          assert.equal(request.headers()["content-type"],"application/pdf");
          assert.equal(u.searchParams.get("subject"),"운영체제");
          assert.equal(u.searchParams.get("count"),"100");
          assert.equal(u.searchParams.get("background"),"true");
          data={job_id:"fixture-job",state:"running"};break;
        case "/api/scope/jobs/fixture-job":
          if(++jobPoll===1){data={state:"running",stage:"refilling",done:2,total:8,progress_percent:76};break}
          direct=true;data={state:"ready",result:{subject:"운영체제",filename:"systems.pdf",requested:100,created:1,
            warnings:[],chat_calls:2,embedding_calls:1,parsed_pages:23,readable_pages:23}};break;
        case "/api/scope/analyze":
          assert.equal(request.headers()["content-type"],"application/pdf");
          assert.equal(u.searchParams.get("pages"),"");
          analyzed=true;
          data={scope_id:"a".repeat(32),status:"partial",warnings:["일부 범위 제외"],selected_pages:[15,16],
                api_calls:1,max_topics:5,topics:[{topic_id:T,subject:"민법",topic:"소멸시효",pages:[15]}]};break;
        case "/api/scope/generate":
          assert.deepStrictEqual(request.postDataJSON().topic_ids,[T]);
          assert.equal(request.postDataJSON().allow_partial,true);
          generated=true;data={topics:[{topic:"소멸시효",outcome:"created",question_id:"q_scope"}],warnings:[]};break;
        case "/api/photos":
          if(request.method()==="POST"){
            assert.equal(request.postDataJSON().consent,true);
            assert.equal(request.postDataJSON().subject,"수학");
            assert(request.postDataJSON().image.length>10);photo=true;
            data={question_id:"q_photo",subject:"수학",auto_grade:true};
          }else data={questions:photo?[{question_id:"q_photo",subject:"수학",question_text:"계산 문제",has_reference:true,discarded}]:[]};
          break;
        case "/api/photos/q_photo/image":
          await route.fulfill({contentType:"image/png",body:Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a1ZkAAAAASUVORK5CYII=","base64")});return;
        case "/api/photos/q_photo/review":
          assert.equal(request.postDataJSON().answer,"4");assert(!request.postDataJSON().verdict);
          photoGraded=true;data={question_id:"q_photo",verdict:"correct",recorded:true,reference_answer:"4",feedback:"2+2=4",reason:"맞습니다."};break;
        case "/api/questions/q_photo/discard":
          assert.equal(request.postDataJSON().question_version,"a".repeat(64));discarded=true;data={discarded:true};break;
        case "/api/discards":
          data={questions:discarded?[{question_id:"q_photo",subject:"수학",question_text:"계산 문제"}]:[]};break;
        case "/api/discards/q_photo":
          assert.equal(request.method(),"DELETE");discarded=false;data={restored:true};break;
        case "/api/queue":
          if(u.searchParams.get("question_id")==="q_photo"){
             data={questions:[{question_id:"q_photo",subject:"수학",question_text:"계산 문제",question_type:"photo",photo_auto_grade:true,question_status:"approved",queue_type:"new",difficulty:"medium",question_version:"a".repeat(64)}]};break;
          }
          assert.equal(u.searchParams.get("question_id"),"q_scope");queue=true;
          data={questions:[{...question,question_status:"draft",queue_type:"new",difficulty:"medium",question_version:"a".repeat(64)}]};break;
        default:throw new Error("unexpected endpoint "+u.pathname);
      }
      await route.fulfill({json:data});
    });
    await page.goto("http://127.0.0.1:"+port);
    await page.evaluate(()=>location.hash="stats");
    await page.getByRole("button",{name:"초기화",exact:true}).click();
    await page.getByText("초기화 이후 0회",{exact:true}).waitFor();
    assert(statsReset);
    await page.locator("button[data-nav=home]:visible").click();
    await page.getByRole("button",{name:"문제 만들기",exact:true}).click();
    // Wait for initial history loading; setInputFiles can set disabled inputs,
    // unlike a human user, and a pending render would discard the selected file.
    await page.waitForFunction(()=>{const el=document.getElementById("studyPdf");return el&&!el.disabled});
    await page.getByText("external.pdf",{exact:true}).waitFor();
    await page.locator("#studyPdf").setInputFiles({name:"study.pdf",mimeType:"application/pdf",buffer:Buffer.from("%PDF-1.7 mock")});
    await page.locator("#pdfConsent").check();
    assert.equal(await page.locator("#studyPdf").evaluate(el=>el.files.length),1);
    assert.equal(await page.locator("#scopePages").count(),0);
    const analyzedResponse=page.waitForResponse(r=>r.url().includes("/api/scope/analyze"),{timeout:10000});
    await page.getByRole("button",{name:"범위 분석",exact:true}).click();
    const ar=await analyzedResponse;assert.equal(ar.status(),200);
    await page.locator("[data-scope-topic]").check();
    assert.equal(await page.locator("#scopeGenerate").isDisabled(),true);
    await page.locator("#allowPartial").check();
    assert.equal(await page.locator("#scopeGenerate").isDisabled(),false);
    await page.locator("#scopeGenerate").click();
    await page.locator("[data-personal-preview]").first().waitFor();
    assert(analyzed&&generated);
    assert.equal(await page.locator("[data-scope-quiz]").count(),0);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await page.locator("[data-personal-preview]").first().click();
    await page.getByRole("button",{name:"확인 후 승인"}).click();
    await page.locator("[data-scope-quiz]").first().click();
    assert(approved);
    await page.locator(".question").waitFor(); assert((await page.locator(".question").textContent()).includes("기간은"));
    assert(queue);assert.deepStrictEqual(errors,[]);
    await page.locator("button[data-nav=home]:visible").click();
    await page.getByRole("button",{name:"문제 만들기",exact:true}).click();
    await page.waitForFunction(()=>{const el=document.getElementById("studyPdf");return el&&!el.disabled});
    await page.locator("#studyPdf").setInputFiles({name:"systems.pdf",mimeType:"application/pdf",buffer:Buffer.from("%PDF-1.7 mock")});
    await page.locator("#directSubject").fill("운영체제");
    await page.locator("#directCount").selectOption("100");
    await page.locator("#pdfConsent").check();
    await page.getByRole("button",{name:"PDF에서 자동 출제",exact:true}).click();
    await page.locator('progress[value="76"]').waitFor();
    await page.reload();
    await page.getByRole("heading",{name:"자동 출제 결과",exact:true}).waitFor();
    await page.locator('progress[value="100"]').waitFor();
    await page.locator('[data-scope-quiz="q_pdf"]').first().waitFor();
    assert(direct);assert.deepStrictEqual(errors,[]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.equal(await page.locator("#directSubject").getAttribute("placeholder"),"비워 두면 자동 분류");
    await page.getByRole("button",{name:"사진 문제 등록",exact:true}).click();
    await page.waitForFunction(()=>{const f=document.getElementById("photoFile");return f&&!f.disabled});
    await page.locator("#photoFile").setInputFiles({name:"question.png",mimeType:"image/png",buffer:Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a1ZkAAAAASUVORK5CYII=","base64")});
    await page.locator("#photoSubject").fill("수학");await page.locator("#photoConsent").check();
    await page.getByRole("button",{name:"등록 및 정답 생성",exact:true}).click();
    await page.getByRole("button",{name:"복습하기",exact:true}).waitFor();
    await page.getByRole("button",{name:"복습하기",exact:true}).click();
    await page.locator(".question-photo").waitFor();await page.locator("#answer").fill("4");
    await page.getByRole("button",{name:"채점 및 기록",exact:true}).click();
    await page.locator("#gradeFeedback").waitFor();assert(photoGraded);
    await page.getByRole("button",{name:"이 문제 버리기",exact:true}).click();
    await page.getByText("1문제 복습 완료",{exact:true}).waitFor();assert(discarded);
    await page.goto("http://127.0.0.1:"+port+"/#discarded");
    await page.getByRole("button",{name:"복원",exact:true}).click();
    await page.getByText("버린 문제 없음",{exact:true}).waitFor();assert(!discarded);
    assert.deepStrictEqual(errors,[]);
    await page.goto("http://127.0.0.1:"+port+"/#settings");
    await page.getByRole("button",{name:"연동 토큰 발급",exact:true}).click();
    await page.locator("#pdfTokenValue").waitFor({state:"visible"});
    assert.equal(await page.locator("#pdfTokenValue").inputValue(),"rf_pdf_"+"a".repeat(43));
    await page.getByRole("button",{name:"연동 해제",exact:true}).click();
    await page.locator("#pdfTokenValue").waitFor({state:"hidden"});
    assert.deepStrictEqual(errors,[]);
    console.log("Mobile browser flow: PDF, shared photo upload, grading, discard and restore OK");
  }catch(e){if(page)console.error("Screen:",(await page.locator("body").innerText()).slice(0,2500));throw e}finally{if(browser)await browser.close();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
