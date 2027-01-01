"use strict";
const $=id=>document.getElementById(id);
const esc=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
// Display only; grading, stored source and question fingerprints keep their original strings.
const mathText=(value,subject="",blank=false)=>globalThis.RecallMath
  ? globalThis.RecallMath.render(value,subject,blank)
  : (blank?esc(value).replace(/____/g,'<span class="blank">?</span>'):esc(value));
const dt=new Intl.DateTimeFormat("ko-KR",{month:"long",day:"numeric",weekday:"long",timeZone:"Asia/Seoul"});
const shortDate=new Intl.DateTimeFormat("ko-KR",{month:"numeric",day:"numeric",hour:"2-digit",minute:"2-digit",timeZone:"Asia/Seoul"});
const titles={home:"오늘의 학습",study:"오늘의 복습",weak:"취약 개념",stats:"학습 통계",settings:"계정 설정",scope:"PDF로 문제 만들기",personal:"내 문제 검수",photos:"사진 문제",discarded:"버린 문제",alarm:"문제 알람"};
const labels={correct:"정답",partial:"부분정답",incorrect:"오답",uncertain:"검토 필요"};
const difficulty={easy:"쉬움",medium:"보통",hard:"어려움"};
const symbols={"민법":"法","특허법":"特","상표법":"商","디자인보호법":"設","물리":"物","화학":"化","생물":"生","지구과학":"地"};
let dashboard=null, session=null, busy=false, queueLoading=false, loading=true, error="", filter="전체";
let photoList=[], photoLoaded=false, photoNotice="", discardList=[], discardLoaded=false, discardNotice="";
let keyRejected=false, keyVerified=false, dashboardRequest=0, dashboardWarning="", statsNotice="";
let account=null, authMode="login", topics=[], catalog=[], chosenSubject="", chosenTopics=new Set(),
  questionLimit=10, practice=false, topicLoaded=false, topicLoading=false, topicRequest=0, topicLoadError="", authError="";
function showAccountUI(){ $("authScreen").hidden=!!account; $("appShell").hidden=!account; $("mobileNav").hidden=!account; }
function resetAccount(){
 clearTimeout(checkpointTimer);checkpointRevision=0;checkpointWarning="";keywordEditor=null;globalThis.RecallAlarm?.reset();
 importJobs=[];photoList=[];photoLoaded=false;photoNotice="";discardList=[];discardLoaded=false;discardNotice=""; keyRejected=false;keyVerified=false;dashboardRequest++;dashboardWarning="";personalQuestions=[];personalPreview=null;personalLoaded=false;personalNotice="";weakResult=null;scopeData=null;scopeSelected.clear();scopeResults=null;directResult=null;scopeQuestions=[];scopeLoaded=false;scopeNotice="";scopeTask="";scopeProgress=null;scopeJobId=null;statsNotice="";account=null;dashboard=null;session=null;topics=[];catalog=[];chosenTopics.clear();topicLoaded=false;topicLoading=false;topicRequest++;topicLoadError="";chosenSubject="";questionLimit=10;practice=false; }
function authPage(){
 const register=authMode==="register";
 $("authScreen").innerHTML='<div class="auth-card"><div class="auth-brand"><span class="brand-mark">RF</span><strong>RecallForge</strong></div><h1>'+(register?"회원가입":"로그인")+'</h1><form id="authForm"><label for="username">아이디</label><input id="username" name="username" autocomplete="username" required maxlength="32" minlength="3" autocapitalize="none" spellcheck="false"><label for="password">비밀번호</label><input id="password" type="password" name="password" autocomplete="'+(register?"new-password":"current-password")+'" required '+(register?'minlength="10"':'')+' maxlength="128">'+(register?'<p class="help">10자 이상 입력하세요.</p>':'')+notice(authError)+'<button class="primary auth-submit" '+(busy?"disabled":"")+' type="submit">'+(busy?"처리 중…":register?"가입하기":"로그인")+'</button></form><button class="text-link auth-switch" data-action="auth-switch">'+(register?"이미 계정이 있어요 · 로그인":"계정이 없나요? · 회원가입")+'</button><button class="secondary install-trigger auth-install" type="button" data-install>휴대폰 앱 설치</button></div>';
}
function pdfAutomationSettings(){
 return '<article class="card account-card"><div class="card-header"><h2>MCP 연동</h2></div>'+
 '<p class="help">Claude 또는 ChatGPT의 MCP 도구에서 작성한 학습 자료를 자동 등록합니다. 문제 생성에 본인의 Upstage API 키가 사용되며 토큰은 90일 후 만료됩니다.</p>'+
 '<p class="help">서버 URL: <code>'+esc(location.origin+'/mcp')+'</code> · 인증: Bearer 연동 토큰</p>'+
 '<div class="action-row"><button class="secondary" data-action="pdf-token-create" '+(!account.api_key_saved?"disabled":"")+'>연동 토큰 발급</button><button class="secondary" data-action="pdf-token-revoke">연동 해제</button></div>'+
 '<p id="pdfTokenMessage" class="help"></p><input id="pdfTokenValue" class="field" readonly hidden autocomplete="off" spellcheck="false" aria-label="PDF 연동 토큰"><p class="help">토큰은 비밀번호처럼 보관하세요. 재발급하면 기존 토큰은 무효화됩니다.</p></article>';
}
async function updatePdfToken(create){
 if(!confirm(create?"외부 서비스에 학습 자료 자동 등록 권한을 부여합니다. Upstage 비용이 발생하며 기존 연동 토큰은 폐기됩니다. 진행할까요?":"기존 자동 연동 토큰을 폐기할까요?"))return;
 busy=true;
 try{
   const result=await api("account/pdf-token"+(create?"?confirmed=true":""),{method:create?"POST":"DELETE"});
   if(route()!=="settings"||!account)return;
   const input=$("pdfTokenValue");
   input.value=create?result.token:"";input.hidden=!create;
   $("pdfTokenMessage").textContent=create?"토큰을 복사해 연동 프로그램에 입력하세요. 이 화면을 벗어나면 다시 표시되지 않습니다.":"연동 토큰을 폐기했습니다.";
   if(create){input.focus();input.select()}
 }catch(e){if($("pdfTokenMessage"))$("pdfTokenMessage").textContent=e.message}
 finally{busy=false}
}
function settingsPage(){
 return header("계정 설정")+'<article class="card account-card install-trigger"><div class="card-header"><h2>휴대폰 앱 설치</h2></div><p class="help">홈 화면에서 RecallForge를 바로 열고 학습하세요.</p><button class="primary" type="button" data-install>앱 설치 안내</button></article>'+'<article class="card account-card"><div class="card-header"><h2>사용자</h2><span class="pill">'+esc(account.username)+'</span></div><button class="secondary" data-action="logout">로그아웃</button></article><article class="card account-card"><div class="card-header"><h2>Upstage API 키</h2><span class="light-pill">'+(keyRejected?"인증 실패":keyVerified?"연결 확인됨":account.api_key_saved?"저장됨":"미등록")+'</span></div><p class="help">본인의 API 키로 PDF 분석, 문제 생성, 채점을 진행합니다. 키를 등록하거나 변경해 주세요. 저장만으로 키의 유효성이 확인되는 것은 아닙니다.</p>'+ (keyRejected?notice("Upstage 인증에 실패했습니다. 유효한 키를 다시 등록하세요."):"") +'<form id="keyForm"><label class="answer-label" for="apiKey">API 키</label><input id="apiKey" type="password" class="field" placeholder="'+(account.api_key_saved?"새 키 입력":"Upstage API 키 입력")+'" autocomplete="off" spellcheck="false" required minlength="10" maxlength="512"><div class="action-row"><button class="primary" '+(busy?"disabled":"")+' type="submit">키 저장</button>'+(account.api_key_saved?'<button class="secondary" type="button" data-action="delete-key">키 삭제</button>':'')+'</div></form>'+notice(error)+(session?'<div class="action-row"><button class="secondary" data-nav="study">복습으로 돌아가기</button></div>':"")+'</article>'+pdfAutomationSettings();
}
function catalogSubjects(){
 // Older servers still return topic/stat rows. New servers include the entire
 // active source corpus; counts always describe playable questions, not chunks.
 const fallback=(dashboard?.stats?.subjects||[]).map(s=>({subject:s.subject,total:s.available_questions,
   due:s.due_reviews,new:s.new,future:Math.max(0,s.available_questions-s.due_reviews-s.new)}));
 const all=new Map((topicLoaded?catalog:dashboard?.subject_catalog||fallback).map(s=>[s.subject,s]));
 return [...all.values()].sort((a,b)=>a.subject.localeCompare(b.subject,"ko"));
}
function subjectState(s){
 if(s.total>0)return (s.due+s.new)+"개 대기";
 if(s.personal_drafts>0&&dashboard?.mode==="study")return "내 문제 검수 필요";
 if(s.shared_drafts>0&&dashboard?.mode==="study")return "공용 문제 승인 필요";
 if(s.generated>0)return "문항 검수 필요";
 if(s.chunks>0&&!s.eligible_chunks)return "원문 검수 필요";
 return "문제 미생성";
}
function missingQuestions(s){
 if(!s)return '<p class="notice">아직 복습할 문제가 없습니다.</p><button class="secondary" data-nav="scope">PDF로 문제 만들기</button><button class="secondary" data-nav="personal">내 문제 검수</button>';
 if(s.total>0)return "";
 let message;
 if(s.personal_drafts>0&&dashboard?.mode==="study")message="생성한 개인 문제를 검수하고 승인해야 복습할 수 있습니다.";
 else if(s.shared_drafts>0&&dashboard?.mode==="study")message="공용 문제가 생성됐지만 아직 승인되지 않았습니다. 관리자의 검수가 필요합니다.";
 else if(s.generated>0)message="생성된 문제가 현재 검수 기준 또는 출제 조건을 충족하지 않습니다.";
 else if(s.chunks>0&&!s.eligible_chunks)message="자료는 있지만 자동 출제 가능한 원문이 없습니다. 원문 수식·표·텍스트를 먼저 검수해야 합니다.";
 else message="자료가 저장되어 있지만 아직 복습 문제가 생성되지 않았습니다.";
 return '<div class="availability-notice"><strong>'+esc(s.subject)+' · '+esc(subjectState(s))+'</strong><p>'+esc(message)+'</p>'+(s.chunks!=null?'<p class="help">자료 청크 '+s.chunks+'개 · 출제 후보 '+(s.eligible_chunks||0)+'개</p>':'')+'<div class="action-row">'+
   (s.personal_drafts>0?'<button class="secondary" data-nav="personal">내 문제 검수</button>':'')+
   (s.eligible_chunks>0?'<button class="secondary" data-nav="scope">PDF로 문제 만들기</button>':'')+'</div></div>';
}
async function loadTopics(){
 if(!account||topicLoaded||topicLoading||queueLoading)return;
 const request=++topicRequest;topicLoading=true;topicLoadError="";topics=[];
 if(route()==="study"&&!session)render();
 try{
   const result=await api("topics");
   if(request!==topicRequest)return;
   topics=result.topics||[];
   catalog=result.subjects||[];
   // A legacy endpoint without subject metadata still offers every returned topic.
   if(!catalog.length&&topics.length){
     const groups=new Map();
     for(const t of topics){const a=groups.get(t.subject)||{subject:t.subject,total:0,due:0,new:0,future:0};
       for(const k of ["total","due","new","future"])a[k]+=t[k]||0;groups.set(t.subject,a);}
     catalog=[...groups.values()];
   }
   topicLoaded=true;
   const ids=new Set(topics.map(t=>t.id));
   chosenTopics=new Set([...chosenTopics].filter(t=>ids.has(t)));
   if(chosenSubject&&!catalogSubjects().some(s=>s.subject===chosenSubject)){chosenSubject="";chosenTopics.clear();}
 }catch(e){if(request===topicRequest)topicLoadError=e.message}
 finally{if(request===topicRequest){topicLoading=false;if(route()==="study"&&!session)render()}}
}
function studyPicker(){
 const all=catalogSubjects(), subject=all.find(s=>s.subject===chosenSubject);
 const available=topics.filter(t=>!chosenSubject||t.subject===chosenSubject);
 const total=available.filter(t=>chosenTopics.size===0||chosenTopics.has(t.id)).reduce((n,t)=>n+(practice?t.total:t.due+t.new),0);
 const waiting=topicLoading||(!topicLoaded&&!topicLoadError);
 const list=available.map(t=>{const count=practice?t.total:t.due+t.new;
   return '<label class="topic-option"><input type="checkbox" data-topic="'+esc(t.id)+'" '+(chosenTopics.has(t.id)?"checked ":"")+(waiting||!count?"disabled":"")+'><span class="topic-name">'+(!chosenSubject?'<small class="topic-subject">'+esc(t.subject)+'</small>':'')+esc(t.name)+'</span><span class="topic-count">'+count+'문제</span></label>'}).join("");
 let detail="";
 if(waiting)detail='<p class="notice" role="status">과목 및 주제를 불러오는 중…</p>';
 else if(topicLoadError)detail=notice(topicLoadError)+'<button class="secondary" data-action="reload-topics">다시 조회</button>';
 else if(!available.length)detail=missingQuestions(subject);
 else if(!total&&!practice)detail='<p class="notice">지금 이 범위에는 예정된 복습이나 신규 문제가 없습니다. 자유 복습에서는 이미 학습한 문제도 풀 수 있습니다.</p>';
 const options=all.map(s=>'<option value="'+esc(s.subject)+'" '+(s.subject===chosenSubject?"selected":"")+'>'+esc(s.subject)+' · '+esc(s.total>0?(practice?s.total+"문제":(s.due+s.new)+"개 대기"):subjectState(s))+'</option>').join("");
 return '<article class="card study-picker"><div class="card-header"><h2>복습할 주제</h2></div><label class="answer-label" for="subjectSelect">과목</label><select class="field" id="subjectSelect"><option value="">전체 과목</option>'+options+'</select><label class="answer-label topic-label">세부 주제 <span class="help">선택하지 않으면 전체</span></label>'+(list?'<div class="topic-list">'+list+'</div>':'')+
 detail+'<div class="study-options"><div><label class="answer-label" for="limitSelect">문제 수</label><select class="field" id="limitSelect">'+[5,10,20,30].map(n=>'<option value="'+n+'" '+(n===questionLimit?"selected":"")+'>'+n+'문제</option>').join("")+'</select></div><div><label class="answer-label" for="practiceSelect">복습 방식</label><select class="field" id="practiceSelect"><option value="scheduled" '+(!practice?"selected":"")+'>예정된 복습 + 신규</option><option value="practice" '+(practice?"selected":"")+'>자유 복습</option></select></div></div><p class="help">'+(practice?"모든 문제를 연습할 수 있으며 복습 주기와 정답률은 변경되지 않습니다.":"복습 기한이 된 문제와 아직 풀지 않은 문제만 출제합니다.")+'</p>'+notice(error)+'<div class="action-row"><span class="help">선택 범위 '+(topicLoaded?total:"–")+'문제</span><button class="primary" data-action="start-selected" '+(!topicLoaded||!total||busy||topicLoading?"disabled":"")+'>복습 시작</button></div></article>';
}

const route=()=>titles[location.hash.slice(1)]?location.hash.slice(1):"home";
const date=v=>v&&Number.isFinite(Date.parse(v))?shortDate.format(new Date(v)):"-";
function header(title,sub=""){return '<div class="page-title"><div><h1>'+esc(title)+'</h1>'+(sub?'<p class="subtitle">'+esc(sub)+'</p>':'')+'</div></div>'}
function empty(title,button="홈으로",action="home"){return '<div class="card empty"><div><h2>'+esc(title)+'</h2><button class="primary" data-nav="'+action+'">'+esc(button)+'</button></div></div>'}
function notice(message){return message?'<div class="notice" role="alert">'+esc(message)+'</div>':''}
async function api(path,options={}){
 const {timeoutMs=0,...request}=options;
 const controller=timeoutMs?new AbortController():null;
 const timer=controller?setTimeout(()=>controller.abort(),timeoutMs):null;
 try{
   const response=await fetch("/api/"+path,{cache:"no-store",...request,
      ...(controller?{signal:controller.signal}:{}),headers:{"Content-Type":"application/json",...request.headers}});
   let data=null;try{data=await response.json()}catch{}
   if(!response.ok){
     if(response.status===401&&account&&!path.startsWith("auth/")){resetAccount();authError="로그인 세션이 만료되었습니다.";render()}
     const e=new Error(typeof data?.detail==="string"?data.detail:"요청 실패 ("+response.status+")");
     e.status=response.status;e.code=response.headers.get("X-RecallForge-Error")||"";
     if(e.code==="upstage_auth"){keyRejected=true;keyVerified=false;}
     throw e;
   }
   if(!data||typeof data!=="object")throw new Error("서버 응답을 확인할 수 없습니다.");
   return data;
 }catch(e){
   if(controller?.signal.aborted){const timeout=new Error("서버 응답이 지연되고 있습니다. 같은 요청으로 다시 시도할 수 있습니다.");timeout.code="timeout";throw timeout;}
   if(e instanceof TypeError){const network=new Error("서버 연결이 끊겼습니다. 연결을 확인한 후 다시 시도하세요.");network.code="network";throw network;}
   throw e;
 }finally{if(timer!==null)clearTimeout(timer)}
}
function updateDashUI(){
 $("modeLabel").textContent=dashboard.mode==="test"?"테스트 모드":"학습 모드";
 $("navDue").textContent=dashboard.stats.due_reviews+dashboard.stats.new;
}
async function refresh(){
 const seq=++dashboardRequest,owner=account;
 const data=await api("dashboard",{timeoutMs:15000});
 if(seq!==dashboardRequest||owner!==account)return;
 dashboard=data;dashboardWarning="";updateDashUI();
}
async function refreshReviewStats(){
 const seq=++dashboardRequest,owner=account;
 try{
   const data=await api("dashboard",{timeoutMs:10000});
   if(seq!==dashboardRequest||owner!==account||!account)return;
   dashboard=data;dashboardWarning="";topicLoaded=false;updateDashUI();
 }catch(e){
   if(seq!==dashboardRequest||owner!==account||!account)return;
   dashboardWarning="학습 통계를 갱신하지 못했습니다. 채점 결과는 변경되지 않습니다.";
 }
 // The next answer may already be in the textarea. Never rerender it when a
 // previous card's slower statistics request returns.
 if(account&&!busy&&(["home","stats","weak"].includes(route())||(route()==="study"&&session?.result&&!keywordEditor)))render();
}
function dashboardStatus(){return dashboardWarning?'<div class="availability-notice" role="status">'+esc(dashboardWarning)+' <button class="text-link" data-action="refresh-dashboard">통계 다시 조회</button></div>':"";}

// Store the current private study checkpoint on the authenticated server, never
// in the service-worker cache or localStorage. A revision prevents stale writes.
let checkpointRevision=0,checkpointTimer=null,checkpointWarning="",keywordEditor=null;
function activeSession(){return !!(session&&session.index<session.questions.length)}
function checkpointState(){
 if(!activeSession())return null;
 return {...session};
}
async function persistStudy(){
 clearTimeout(checkpointTimer);checkpointTimer=null;
 if(!account?.study_session_supported)return true;
 const owner=account;
 checkpointRevision=Math.max(Date.now(),checkpointRevision+1);
 const body=JSON.stringify({state:checkpointState(),revision:checkpointRevision});
 try{
   await api("study-session",{method:"PUT",body,keepalive:new TextEncoder().encode(body).length<60000,timeoutMs:10000});
   if(account===owner)checkpointWarning="";return true;
 }catch(e){
   if(account===owner)checkpointWarning="이어풀기 저장 실패 · 연결 후 다시 시도하세요.";
   if(account===owner&&$("checkpointStatus"))$("checkpointStatus").textContent=checkpointWarning;
   return false;
 }
}
function scheduleCheckpoint(){clearTimeout(checkpointTimer);checkpointTimer=setTimeout(()=>void persistStudy(),350)}
async function restoreStudy(){
 if(!account?.study_session_supported||session)return;
 const owner=account;
 try{
   const data=await api("study-session",{timeoutMs:10000});
   if(account!==owner)return;
   checkpointRevision=Math.max(checkpointRevision,Number(data.revision)||0);
   const v=data.state;
   if(v&&Array.isArray(v.questions)&&v.index>=0&&v.index<v.questions.length&&v.counts&&Array.isArray(v.outcomes)){
     session=v;chosenSubject=v.subject||"";practice=!!v.practice;
     if(!location.hash||route()==="home")location.hash="study";
   }
 }catch(e){if(account===owner)checkpointWarning="이전 복습을 불러오지 못했습니다. 연결을 확인하세요."}
}
function resumeButton(){return activeSession()?'<button class="primary" data-nav="study">이어서 풀기</button>':'<button class="primary" data-action="pick">주제 선택</button>'}
function clearStudy(){
 if(activeSession()&&!confirm("진행 중인 복습을 끝내고 새 범위를 선택할까요? 이미 저장된 채점 기록은 유지됩니다."))return false;
 session=null;keywordEditor=null;void persistStudy();return true;
}
function keywordPanel(q,reference){
 if(!q||q.question_type==="photo"||!reference)return "";
 const opened=keywordEditor?.id===q.question_id;
 return '<section class="keyword-box"><h3>내 정답 키워드</h3><p class="help">모범답안에서 핵심 표현을 지정하면 다음 채점부터 AI가 키워드 중심으로 평가해요. 다른 사용자에게는 적용되지 않아요.</p>'+
 (opened?'<form id="keywordForm"><label class="answer-label" for="keywordInput">핵심 키워드 (쉼표 또는 줄바꿈으로 구분)</label><textarea id="keywordInput" class="answer-input" rows="3" maxlength="960" placeholder="자연법칙, 기술적 사상, 창작, 고도" '+(keywordEditor.loading?"disabled":"")+'>'+esc(keywordEditor.value)+'</textarea>'+
 '<div class="action-row"><button class="secondary" type="button" data-action="keyword-close">닫기</button><button class="primary" type="submit" '+(keywordEditor.loading?"disabled":"")+'>키워드 저장</button></div></form>'+notice(keywordEditor.message):
 '<button class="secondary" data-action="keyword-open">키워드 지정 / 수정</button>')+'</section>';
}
function keywordQuestion(){return route()==="personal"?personalPreview:session?.result?session.questions[session.index]:null}
async function openKeywords(){
 const q=keywordQuestion();if(!q)return;
 const editor={id:q.question_id,value:"",message:"",loading:true};keywordEditor=editor;render();
 try{const r=await api("keywords/"+encodeURIComponent(q.question_id)+"?question_version="+q.question_version);if(keywordEditor===editor)editor.value=r.keywords.join(", ")}
 catch(e){if(keywordEditor===editor)editor.message=e.message}
 finally{editor.loading=false;if(keywordEditor===editor)render()}
}
async function saveKeywords(){
 const q=keywordQuestion(),editor=keywordEditor;if(!q||!editor||editor.loading)return;
 editor.value=$("keywordInput").value;
 const keywords=editor.value.split(/[,\n]+/).map(v=>v.trim()).filter(Boolean);
 if(keywords.length>12){editor.message="키워드는 최대 12개입니다.";render();return}
 editor.loading=true;render();
 try{const r=await api("keywords/"+encodeURIComponent(q.question_id),{method:"PUT",body:JSON.stringify({question_version:q.question_version,keywords})});
  if(keywordEditor===editor){editor.value=r.keywords.join(", ");editor.message=r.keywords.length?"저장 완료 · 다음 채점부터 적용됩니다.":"키워드 기준을 해제했습니다."}}
 catch(e){if(keywordEditor===editor)editor.message=e.message}
 finally{editor.loading=false;if(keywordEditor===editor)render()}
}
document.addEventListener("input",e=>{
 if(session&&!session.pending&&!session.result&&["answer","manualAnswer"].includes(e.target.id)){
   session.answer=e.target.value;scheduleCheckpoint();
 }
});
document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="hidden"&&checkpointTimer)void persistStudy()});
window.addEventListener("pagehide",()=>{if(checkpointTimer)void persistStudy()});
function navigate(to){
 if(!titles[to])to="home";error="";
 // A changed route is rendered/loaded only by hashchange, avoiding duplicate
 // renders that could discard a newly selected PDF while the page is loading.
 if(location.hash!=="#"+to){location.hash=to;return}
 render();
 if(to==="study"&&!session)loadTopics();
 if(to==="scope")loadScopeQuestions();
 if(to==="personal")loadPersonal();
 if(to==="photos"||to==="discarded")loadExtras();
 if(to==="alarm")globalThis.RecallAlarm?.refresh(true);
}
function metric(label,value,unit,caption,icon){return '<article class="metric"><div class="metric-top"><span>'+esc(label)+'</span><span class="metric-icon" aria-hidden="true">'+icon+'</span></div><div class="metric-value">'+esc(value)+(unit?'<span>'+esc(unit)+'</span>':'')+'</div>'+(caption?'<p class="metric-caption">'+esc(caption)+'</p>':'')+'</article>'}
function accuracy(s){return s.accuracy===null?"–":Math.round(s.accuracy*100)}
function metrics(s){return '<div class="grid metrics">'+metric("복습 대기",s.due_reviews,"문제","","◷")+metric("신규 문제",s.new,"문제","","＋")+metric("정답률",accuracy(s),s.accuracy===null?"":"%",(s.accuracy_reset_at_kst?"초기화 이후 ":"누적 ")+s.review_count+"회","◎")+'</div>'}
function weakMini(){const a=dashboard.weak_questions.slice(0,3);return a.length?a.map(q=>'<div class="weak-item"><span class="weak-icon">◎</span><span class="weak-details"><strong>'+mathText(q.concept,q.subject)+'</strong><small>'+esc(q.subject)+'</small></span><span class="weak-score">'+(q.incorrect_count+q.partial_count)+'회</span></div>').join(""):'<p class="notice">취약 개념 없음</p>'}
function subjects(){return dashboard.stats.subjects}
function subjectCards(){return catalogSubjects().map(s=>{const reviewed=s.total-s.new,percent=s.total?Math.round(reviewed/s.total*100):0;return '<button class="subject" data-subject="'+esc(s.subject)+'"><div class="subject-top"><span class="subject-symbol">'+esc(symbols[s.subject]||"學")+'</span><span class="subject-count">'+esc(subjectState(s))+'</span></div><strong>'+esc(s.subject)+'</strong><small>'+esc(s.total?reviewed+' / '+s.total+'문제 학습':s.chunks!=null?'자료 '+s.chunks+'청크 · 복습 0문제':'복습 0문제')+'</small><div class="bar"><i style="width:'+percent+'%"></i></div></button>'}).join("")}
function home(){
 const s=dashboard.stats,todo=s.due_reviews+s.new,today=dashboard.activity.at(-1)?.count||0,progress=(todo+today)?Math.round(today/(todo+today)*100):0;
 return header("오늘의 학습")+dashboardStatus()+notice(checkpointWarning)+metrics(s)+'<div class="overview"><article class="hero"><div class="hero-copy"><span class="hero-label">오늘의 복습</span><h2>'+todo+'문제</h2><p>복습 '+s.due_reviews+' · 신규 '+s.new+'</p>'+resumeButton()+'</div><div class="ring" style="--pct:'+progress+'%"><div class="ring-content"><strong>'+today+'</strong><small>오늘 학습 횟수</small></div></div></article><article class="card"><div class="card-header"><h2>취약 개념</h2><button class="text-link" data-nav="weak">전체 보기</button></div><div class="weak-compact">'+weakMini()+'</div></article></div><article class="card"><div class="card-header"><h2>공부한 PDF</h2><button class="primary" data-nav="scope">문제 만들기</button></div><p class="help">PDF를 올려 과목에 관계없이 빈칸 문제를 만들고 복습하세요.</p><div class="action-row"><button class="secondary" data-nav="personal">내 문제 검수</button><button class="secondary" data-nav="photos">사진 문제 등록</button></div></article><div class="section-title"><h2>과목별 학습</h2></div><div class="subject-grid">'+subjectCards()+'</div>'+(!s.available_questions?notice("학습 가능한 문제가 없습니다. 문제 생성 및 승인 상태를 확인하세요."):"");
}
function uuid(){if(crypto.randomUUID)return crypto.randomUUID();const x=crypto.getRandomValues(new Uint8Array(16));x[6]=(x[6]&15)|64;x[8]=(x[8]&63)|128;const h=Array.from(x,z=>z.toString(16).padStart(2,"0")).join("");return h.slice(0,8)+"-"+h.slice(8,12)+"-"+h.slice(12,16)+"-"+h.slice(16,20)+"-"+h.slice(20)}
async function startStudy(subject="",id="",selected=[],free=false,limit=10){
 if(busy)return;if(activeSession()&&!clearStudy())return;busy=true;queueLoading=true;error="";session=null;keywordEditor=null;navigate("study");render();
 try{const params=new URLSearchParams({limit:String(limit),new_limit:String(limit),practice:String(free)});for(const t of selected)params.append("topic",t);if(subject)params.set("subject",subject);if(id)params.set("question_id",id);
 const result=await api("queue?"+params);if(!result.questions.length){error=free?"선택한 범위에 학습 가능한 문제가 없습니다.":"지금 복습할 문제가 없습니다. 다른 과목을 선택하거나 자유 복습을 이용하세요.";topicLoaded=false;return;}session={questions:result.questions,index:0,done:0,skipped:0,uncertain:0,outcomes:[],counts:{correct:0,partial:0,incorrect:0},subject,practice:free,attempt:uuid(),answer:"",rating:"good",result:null,pending:null,reviewError:"",started:Date.now()};void persistStudy();}
 catch(e){error=e.message}
 finally{queueLoading=false;busy=false;render();if(route()==="study"&&!session&&!topicLoaded)loadTopics()}
}
function quizQueue(){
 const statuses={correct:"정답",partial:"부분정답",incorrect:"오답",uncertain:"검토 필요",skipped:"건너뜀"};
 return '<aside class="card"><div class="card-header"><h2>이번 복습</h2><span class="pill" id="quizCompleted">'+session.done+' / '+session.questions.length+'</span></div><div class="queue-list">'+session.questions.map((q,i)=>{
 const state=session.outcomes[i],clazz=state?(state==="skipped"||state==="uncertain"?"skipped":"done"):i===session.index?"current":"";
 return '<div class="queue-entry '+clazz+'"><span class="queue-dot"></span><span>'+esc(q.subject)+' · '+(i+1)+'번'+(state?' · '+statuses[state]:'')+'</span></div>'}).join("")+'</div></aside>';
}
function gradeResult(){
 const r=session.result, when=date(r.next_due_at_kst),subject=session.questions[session.index].subject;
 const state=r.verdict==="uncertain"?"채점이 불확실하여 복습 기록에 반영하지 않았습니다.":r.practice?"자유 복습 · 복습 주기 유지":r.recorded?"복습 기록 저장 완료"+((r.verdict==="incorrect"||r.verdict==="partial")&&r.rating==="again"?" · 기억 안 남(Again)으로 자동 기록":"")+(when!=="-"?" · 다음 복습: "+when:""):"복습 기록을 확인할 수 없습니다.";
 return '<div class="feedback '+esc(r.verdict)+'" id="gradeFeedback" role="status" tabindex="-1"><h3 class="feedback-title">'+esc(labels[r.verdict])+'</h3><p>입력한 답: '+mathText(session.answer,subject)+'</p>'+(r.reference_answer?'<p>모범 답: <span class="reference">'+mathText(r.reference_answer,subject)+'</span></p>':'')+(r.reason?'<p>'+mathText(r.reason,subject)+'</p>':'')+(r.feedback?'<p>'+mathText(r.feedback,subject)+'</p>':'')+'<p class="grade-state">'+esc(state)+'</p></div>'+keywordPanel(session.questions[session.index],r.reference_answer)+dashboardStatus()+'<div class="action-row"><button class="primary" data-action="next">다음 문제</button></div>';
}
function reviewForm(){
 const blocked=keyRejected||!account.api_key_saved, pending=!!session.pending;
 const rates=[["again","기억 안 남"],["hard","헷갈림"],["good","보통"],["easy","쉽게 기억"]];
 return '<form id="answerForm"><label class="answer-label" for="answer">정답</label><textarea id="answer" class="answer-input" rows="2" placeholder="정답 입력 · 모르면 모르겠다" spellcheck="false" required maxlength="1000" '+(busy||pending?'readonly':'')+'>'+esc(session.answer)+'</textarea><p class="help">기억 난이도</p><div class="ratings" role="group" aria-label="기억 난이도">'+rates.map(([r,name])=>'<button type="button" class="rating '+(session.rating===r?"active":"")+'" data-rating="'+r+'" aria-pressed="'+(session.rating===r)+'" '+(busy||pending?"disabled":"")+'><strong>'+name+'</strong></button>').join("")+'</div>'+
 (busy?'<div class="grade-pending" role="status" aria-live="polite"><span class="grade-spinner" aria-hidden="true"></span><div><strong>답안을 채점하고 있습니다.</strong><p>AI 응답과 복습 기록을 확인 중이에요. 중복 제출하지 마세요.</p></div></div>':'')+
 (session.reviewError?'<div class="grade-error" role="alert"><strong>채점을 완료하지 못했습니다.</strong><p>'+esc(session.reviewError)+'</p>'+(pending?'<p>입력한 답을 보존했습니다. 같은 요청으로 재시도하면 중복 기록을 방지합니다.</p>':'')+'</div>':'')+
 (blocked?'<div class="grade-error" role="alert"><p>'+esc(keyRejected?"Upstage가 저장된 API 키를 거부했습니다. 유효한 키로 변경해야 채점할 수 있습니다.":"Upstage API 키를 먼저 등록하세요.")+'</p><button class="secondary" type="button" data-nav="settings">API 키 설정 열기</button></div>':'')+
 '<div class="action-row"><button type="button" class="secondary" data-action="skip" '+(busy?'disabled':'')+'>나중에 풀기</button><button class="primary" type="submit" '+(busy||blocked?'disabled':'')+'>'+(busy?"채점 중…":pending?"같은 답안 재시도":session.reviewError?"다시 채점":session.practice?"채점하기":"채점 및 기록")+'</button></div></form>';
}
function photoImage(q){return '<img class="question-photo" src="/api/photos/'+encodeURIComponent(q.question_id)+'/image" alt="등록된 원본 문제 사진">'}
function manualPhotoForm(){const pending=!!session.pending;
 return '<p class="help">자동 정답을 확정하지 못한 사진입니다. 직접 풀이한 뒤 스스로 채점하세요.</p><label class="answer-label" for="manualAnswer">답안 (선택)</label><textarea class="answer-input" id="manualAnswer" rows="2" maxlength="1000" '+(busy||pending?'readonly':'')+'>'+esc(session.answer)+'</textarea>'+
 notice(session.reviewError)+'<div class="action-row"><button class="secondary" data-action="skip">나중에 풀기</button>'+
 (pending?'<button class="primary" data-photo-grade="'+esc(session.pending.verdict)+'">같은 답안 재시도</button>':
 [["correct","맞았어요"],["partial","일부 맞음"],["incorrect","틀렸어요"]].map(([v,label])=>'<button class="secondary" data-photo-grade="'+v+'" '+(busy?'disabled':'')+'>'+label+'</button>').join(""))+'</div>';
}
function discardControl(){return '<div class="discard-area"><button class="text-link discard-button" data-action="discard-question" '+(busy||session.pending?'disabled':'')+'>이 문제 버리기</button><p class="help">정답·오답 여부가 아니라, 문제의 질이 떨어진다고 생각할 때만 눌러주세요.</p>'+notice(session.discardError)+'</div>'}
function study(){
 const prefix=header("오늘의 복습",session?.subject||"")+'<p id="checkpointStatus" class="help" role="status">'+esc(checkpointWarning)+'</p>';
 if(!session)return prefix+studyPicker();
 const q=session.questions[session.index];if(!q)return prefix+'<div class="card empty"><div><h2>'+esc(session.done?session.done+"문제 복습 완료":"복습 완료")+'</h2><p>정답 '+session.counts.correct+' · 부분정답 '+session.counts.partial+' · 오답 '+session.counts.incorrect+'</p><p>검토 필요 '+session.uncertain+' · 건너뜀 '+session.skipped+'</p><button class="primary" data-nav="home">홈으로</button> <button class="secondary" data-action="pick">주제 다시 선택</button></div></div>';
 const complete=session.done+session.uncertain+session.skipped,progress=Math.round(complete/session.questions.length*100);
 return prefix+'<div class="study-layout"><section class="card study-card"><div class="study-progress"><div class="bar"><i style="width:'+progress+'%"></i></div><span>채점 완료 '+session.done+' / '+session.questions.length+'</span></div><div class="quiz-meta"><span class="chapter">'+esc(q.subject)+' · '+(session.index+1)+'번</span><span class="light-pill">'+(session.practice?"자유 복습":q.queue_type==="new"?"신규":"복습")+'</span><span class="light-pill">'+esc(difficulty[q.difficulty]||q.difficulty)+'</span>'+(q.question_status==="draft"?'<span class="light-pill">'+(q.personal_review_status==="approved"?"내가 승인함":"검토 전")+'</span>':'')+'</div><h2 class="question">'+mathText(q.question_text,q.subject,true)+'</h2>'+
 (q.question_type==="photo"?photoImage(q)+(q.photo_auto_grade?'<p class="help">사진 원본 · 자동 생성된 정답과 비교하여 채점</p>':''):"")+
 (session.result?gradeResult():q.question_type==="photo"&&!q.photo_auto_grade?manualPhotoForm():reviewForm())+discardControl()+'</section>'+quizQueue()+'</div><div class="action-row"><button class="secondary" data-action="pick">새 복습 선택</button><button class="secondary" data-action="resume-later">나중에 이어 풀기</button></div>';
}
function validReviewResult(r,s,q){
 if(!r||!Object.hasOwn(labels,r.verdict)||typeof r.recorded!=="boolean")return false;
 if(r.question_id&&r.question_id!==q.question_id)return false;
 if(s.practice)return r.practice===true&&!r.recorded;
 return r.practice!==true&&(r.verdict==="uncertain"?!r.recorded:r.recorded);
}
async function submitAnswer(manualVerdict=null){
 const s=session;if(!s||s.result||busy)return;
 const q=s.questions[s.index];if(!q)return;
 const photo=q.question_type==="photo", manual=photo&&!q.photo_auto_grade;
 if(!manual&&(keyRejected||!account?.api_key_saved))return;
 if(!s.pending){
   s.answer=$(manual?"manualAnswer":"answer").value.trim();
   if(!manual&&!s.answer){s.reviewError="답안을 입력하세요. 모르면 ‘모르겠다’라고 입력할 수 있습니다.";render();return;}
   s.pending={question_version:q.question_version,attempt_id:s.attempt,answer:s.answer,
      practice:s.practice,duration_ms:Math.min(86400000,Math.max(0,Date.now()-s.started))};
   if(photo){if(manual)s.pending.verdict=manualVerdict}
   else{ s.pending.question_id=q.question_id;s.pending.self_rating=s.rating; }
 }
 busy=true;s.reviewError="";render();
 let successful=false;
 try{
   if(!await persistStudy())throw new Error("이어풀기 저장에 실패했습니다. 연결을 확인한 후 같은 답안으로 다시 시도하세요.");
   if(session!==s)return;
   const r=await api(photo?"photos/"+encodeURIComponent(q.question_id)+"/review":"reviews",{method:"POST",body:JSON.stringify(s.pending),timeoutMs:80000});
   if(session!==s)return;
   if(!validReviewResult(r,s,q))throw new Error("채점 응답을 확인할 수 없습니다. 같은 요청으로 다시 조회하세요.");
   s.result=r;s.pending=null;s.outcomes[s.index]=r.verdict;
   if(r.verdict==="uncertain")s.uncertain++;
   else{s.done++;s.counts[r.verdict]++;}
   successful=true;if(!manual)keyVerified=true;topicLoaded=false;
 }catch(e){
   if(session!==s)return;
   s.reviewError=e.message+(e.code==="upstage_auth"?" 복습 기록은 추가되지 않았습니다.":"");
   // These explicit responses are known to occur before review recording.
   // Unknown failures retain the exact original payload for idempotent retry.
   if(e.code==="upstage_auth"||e.code==="upstage_quota"||e.status===400||e.status===422)s.pending=null;
 }finally{
   if(session===s)void persistStudy();
   busy=false;render();
   if(successful&&session===s){
     if(route()==="study")$("gradeFeedback")?.focus({preventScroll:false});
     if(s.result.recorded)void refreshReviewStats();
   }
 }
}

function weakPage(){const list=dashboard.weak_questions.filter(q=>filter==="전체"||q.subject===filter);return header("취약 개념")+weakControls()+'<div class="filter-row">'+["전체",...subjects().map(s=>s.subject)].map(s=>'<button class="filter '+(s===filter?"active":"")+'" data-filter="'+esc(s)+'">'+esc(s)+'</button>').join("")+'</div>'+(list.length?'<div class="grid weak-grid">'+list.map(q=>{const due=!q.due_at_kst||Date.parse(q.due_at_kst)<=Date.now();return '<article class="card weak-card"><div class="subject-label">'+esc(q.subject)+'</div><h3>'+mathText(q.concept,q.subject)+'</h3><p>오답 '+q.incorrect_count+'회 · 부분정답 '+q.partial_count+'회 · 어려운 회상 '+q.hard_count+'회</p><div class="bottom"><span>'+esc(due?"복습 대기":date(q.due_at_kst))+'</span><button class="secondary" data-weak="'+esc(q.question_id)+'" '+(due?"":"disabled")+'>복습하기</button></div></article>'}).join("")+'</div>':empty("취약 개념 없음"))}
function chart(){const days=dashboard.activity,max=Math.max(1,...days.map(d=>d.count));return '<div class="chart" role="img" aria-label="최근 7일 학습 횟수">'+days.map((d,i)=>'<div class="chart-col"><span class="chart-count">'+d.count+'</span><div class="chart-bar" style="height:'+Math.max(3,Math.round(d.count/max*155))+'px"></div><span class="chart-label">'+(i===6?"오늘":new Intl.DateTimeFormat("ko-KR",{weekday:"short",timeZone:"Asia/Seoul"}).format(new Date(d.day+"T12:00:00+09:00")))+'</span></div>').join("")+'</div>'}
function statsPage(){const s=dashboard.stats;return header("학습 통계")+dashboardStatus()+metrics(s)+
 '<article class="card accuracy-reset"><div><h2>정답률 초기화</h2><p class="help">'+(s.accuracy_reset_at_kst?'집계 시작: '+esc(date(s.accuracy_reset_at_kst))+' · ':'')+'현재 학습 자료의 정답률을 다시 집계합니다. 복습 일정과 기존 학습 기록은 유지됩니다.</p></div><button class="secondary reset-accuracy-button" data-action="reset-accuracy" '+(busy?"disabled":"")+'>초기화</button></article>'+notice(statsNotice)+'<div class="stat-layout"><article class="card"><div class="card-header"><h2>최근 7일 학습량</h2></div>'+chart()+'</article><article class="card"><div class="card-header"><h2>과목별 정답률</h2></div>'+subjects().map(x=>'<div class="stat-subject"><div class="stat-subject-head"><span>'+esc(x.subject)+'</span><span>'+(x.accuracy===null?"학습 전":accuracy(x)+"%")+'</span></div><div class="bar"><i style="width:'+(x.accuracy===null?0:accuracy(x))+'%"></i></div></div>').join("")+'</article></div><article class="card history"><div class="card-header"><h2>최근 학습 기록</h2></div>'+(dashboard.history.length?dashboard.history.map(e=>'<div class="history-row"><div>'+mathText(e.student_answer,e.subject)+'<small>'+esc(e.subject)+'</small></div><span class="verdict '+esc(e.verdict)+'">'+esc(labels[e.verdict])+'</span><span class="time">'+date(e.reviewed_at_kst)+'</span></div>').join(""):notice("학습 기록 없음"))+'</article>'}
function render(){showAccountUI();if(!account){authPage();return}const r=route();$("profileName").textContent=account.username;$("breadcrumb").textContent=titles[r];$("todayDate").textContent=dt.format(new Date());$("navDue").textContent=dashboard?(dashboard.stats.due_reviews+dashboard.stats.new):"–";document.querySelectorAll("[data-nav]").forEach(b=>{b.classList.toggle("active",b.dataset.nav===r);if(b.matches("button")){if(b.dataset.nav===r)b.setAttribute("aria-current","page");else b.removeAttribute("aria-current")}});
 if(r==="alarm"){$("main").innerHTML=globalThis.RecallAlarm?.page()||header("문제 알람");document.title="RecallForge · 문제 알람";return}if(r==="photos"||r==="discarded"){$("main").innerHTML=extraPage(r);document.title="RecallForge · "+titles[r];return}if(r==="settings"){$("main").innerHTML=settingsPage();return}if(r==="personal"){$("main").innerHTML=personalPage();document.title="RecallForge · "+titles[r];return}if(r==="scope"){$("main").innerHTML=scopePage();updateScopeControls();document.title="RecallForge · "+titles[r];return}if(!dashboard){$("main").innerHTML=header("오늘의 학습")+(loading?'<div class="card empty">데이터를 불러오는 중…</div>':notice(error)+'<button class="primary" data-action="retry">다시 연결</button>');return}
 $("main").innerHTML=(r==="home"?home():r==="study"?study():r==="weak"?weakPage():statsPage());document.title="RecallForge · "+titles[r];
}
async function resetAccuracy(){
 if(busy||!account)return;
 if(!confirm("현재 학습 자료의 전체·과목별 정답률을 초기화할까요? 기존 문제, 복습 일정, 오답 기록은 그대로 유지됩니다. 초기화 이후 채점부터 새 통계에 반영됩니다."))return;
 busy=true;statsNotice="";render();
 let confirmed=false;
 try{
   const result=await api("stats/reset-accuracy",{method:"POST",body:JSON.stringify({confirmed:true})});
   if(result.reset!==true)throw new Error("초기화 결과를 확인할 수 없습니다.");
   confirmed=true;
   // Immediately clear only the displayed counters. Replace with canonical
   // server data on refresh, without touching due/new, history or weak concepts.
   const zero=s=>({...s,accuracy:null,review_count:0,correct_count:0,partial_count:0,incorrect_count:0,again_count:0,hard_count:0,
       accuracy_reset_at_kst:result.accuracy_reset_at_kst});
   dashboardRequest++;
   if(dashboard)dashboard={...dashboard,stats:{...zero(dashboard.stats),subjects:dashboard.stats.subjects.map(zero)}};
   statsNotice="정답률을 초기화했습니다. 앞으로의 채점 결과부터 집계합니다.";
   await refresh();
 }catch(e){statsNotice=confirmed?"정답률을 초기화했습니다. 서버 통계를 다시 조회해 주세요.":e.message}
 finally{busy=false;render()}
}
async function discardCurrent(){
 const s=session,q=s?.questions[s.index];if(!q||busy||s.pending)return;
 if(!confirm("문제의 질이 낮아 내 복습 목록에서 제외할까요? 정답·오답 여부와 관계없이 판단해 주세요. 다른 사용자의 문제에는 영향이 없습니다."))return;
 busy=true;s.discardError="";render();let ok=false;
 try{await api("questions/"+encodeURIComponent(q.question_id)+"/discard",{method:"POST",body:JSON.stringify({question_version:q.question_version})});ok=true;}
 catch(e){s.discardError=e.message}
 finally{busy=false;if(ok&&session===s){
   topicLoaded=false;photoLoaded=false;discardLoaded=false;scopeLoaded=false;personalLoaded=false;
   if(s.result){advance()}else{
     s.questions.splice(s.index,1);s.outcomes.splice(s.index,1);s.result=null;s.pending=null;s.reviewError="";s.answer="";s.rating="good";s.attempt=uuid();s.started=Date.now();
   }
   void persistStudy();void refreshReviewStats();
 }render()}
}
function advance(){
 if(busy||!session)return;
 if(!session.result){
   if(session.pending&&!confirm("채점 저장 여부가 아직 확인되지 않았습니다. 이 문제를 건너뛸까요? 기록 여부는 통계에서 확인할 수 있습니다."))return;
   session.skipped++;session.outcomes[session.index]="skipped";
 }
 keywordEditor=null;session.index++;session.result=null;session.pending=null;session.reviewError="";session.discardError="";session.answer="";session.rating="good";session.attempt=uuid();session.started=Date.now();error="";void persistStudy();render();
}

document.addEventListener("click",async e=>{
 const b=e.target.closest("button,a[data-nav]");if(!b||b.disabled||busy)return;
 if(b.dataset.action==="auth-switch"){authMode=authMode==="login"?"register":"login";authError="";render();return}
 if(!account)return;
 if(b.dataset.nav){e.preventDefault();if(b.dataset.nav!=="study"&&route()==="study"&&checkpointTimer)void persistStudy();navigate(b.dataset.nav);return}
 if(b.dataset.subject){if(!clearStudy())return;chosenSubject=b.dataset.subject;chosenTopics.clear();practice=false;session=null;topicLoaded=false;navigate("study");return}
 if(b.dataset.weak){startStudy("",b.dataset.weak);return}
 if(b.dataset.personalPreview){await openPersonalPreview(b.dataset.personalPreview);return}
 if(b.dataset.scopeQuiz){startStudy("",b.dataset.scopeQuiz,[],b.dataset.free==="true",1);return}
 if(b.dataset.filter){filter=b.dataset.filter;render();return}
 if(b.dataset.photoGrade){await submitAnswer(b.dataset.photoGrade);return}
 if(b.dataset.restore){await restoreDiscard(b.dataset.restore);return}
 if(b.dataset.rating&&session){session.answer=$("answer").value;session.rating=b.dataset.rating;void persistStudy();render();return}
 switch(b.dataset.action){
 case "start":case "pick":if(!clearStudy())break;chosenSubject="";chosenTopics.clear();practice=false;topicLoaded=false;navigate("study");break;
 case "start-selected":startStudy(chosenSubject,"",[...chosenTopics],practice,questionLimit);break;
 case "resume-later":await persistStudy();navigate("home");break;
 case "reload-topics":topicLoaded=false;loadTopics();break;
 case "pdf-token-create":await updatePdfToken(true);break;
 case "pdf-token-revoke":await updatePdfToken(false);break;
 case "scope-reload":scopeLoaded=false;loadScopeQuestions();break;
 case "scope-generate":await generateScope();break;
 case "weak-generate":await generateWeak();break;
 case "keyword-open":await openKeywords();break;
 case "keyword-close":keywordEditor=null;render();break;
 case "personal-back":keywordEditor=null;personalPreview=null;personalNotice="";render();await loadPersonal();break;
 case "personal-refresh":personalLoaded=false;await loadPersonal();break;
 case "personal-approve":await decidePersonal("approved");break;
 case "personal-reject":await decidePersonal("rejected");break;
 case "discard-question":await discardCurrent();break;
 case "extras-reload":photoLoaded=false;discardLoaded=false;await loadExtras();break;
 case "next":case "skip":advance();break;
 case "retry":boot();break;
 case "refresh-dashboard":void refreshReviewStats();break;
 case "reset-accuracy":await resetAccuracy();break;
 case "pdf-resume":await resumeDirectPdf();break;
 case "logout":
   busy=true;try{await persistStudy();await globalThis.RecallAlarm?.clearNative();await api("auth/logout",{method:"POST"});resetAccount();authError="";location.hash="home"}catch(e){error=e.message}finally{busy=false;render()}break;
 case "delete-key":
   if(!confirm("저장한 API 키를 삭제할까요?"))return;
   busy=true;try{await api("account/api-key",{method:"DELETE"});account.api_key_saved=false;keyRejected=false;keyVerified=false;error="키를 삭제했습니다."}catch(e){error=e.message}finally{busy=false;render()}break;
 }
});
document.addEventListener("change",e=>{
 if(e.target.id==="subjectSelect"){chosenSubject=e.target.value;chosenTopics.clear();render()}
 if(e.target.dataset.scopeTopic){if(e.target.checked){if(scopeSelected.size>=scopeData.max_topics){e.target.checked=false;return}scopeSelected.add(e.target.dataset.scopeTopic)}else scopeSelected.delete(e.target.dataset.scopeTopic);updateScopeControls();return}
 if(e.target.id==="allowPartial"){updateScopeControls();return}
 if(e.target.dataset.topic){if(e.target.checked){if(chosenTopics.size>=100){e.target.checked=false;error="세부 주제는 최대 100개까지 선택할 수 있습니다.";}else{chosenTopics.add(e.target.dataset.topic);error="";}}else{chosenTopics.delete(e.target.dataset.topic);error="";}render()}
 if(e.target.id==="limitSelect"){questionLimit=Number(e.target.value);render()}
 if(e.target.id==="practiceSelect"){practice=e.target.value==="practice";chosenTopics.clear();render()}
});
document.addEventListener("submit",async e=>{
 e.preventDefault();if(busy)return;
 if(e.target.id==="photoForm"){await uploadPhoto();return;}
 if(e.target.id==="pdfForm"){if(e.submitter?.id==="legacyScope")await analyzePdf();else await generateDirectPdf();return;}
 if(e.target.id==="authForm"){
   const username=$("username").value,password=$("password").value;$("password").value="";
   busy=true;authError="";render();
   try{account=await api("auth/"+authMode,{method:"POST",body:JSON.stringify({username,password})});await refresh();await restoreStudy();location.hash=activeSession()?"study":account.api_key_saved?"home":"settings";void globalThis.RecallAlarm?.refresh()}
   catch(err){authError=err.message;if(account){error=err.message;location.hash="settings"}}
   finally{busy=false;render()}return;
 }
 if(e.target.id==="keyForm"){
   const api_key=$("apiKey").value.trim();$("apiKey").value="";busy=true;error="";render();
   try{await api("account/api-key",{method:"PUT",body:JSON.stringify({api_key})});account.api_key_saved=true;keyRejected=false;keyVerified=false;if(session)session.reviewError="";error="API 키 저장 완료. 복습으로 돌아가 다시 채점하세요."}
   catch(err){error=err.message}finally{busy=false;render()}return;
 }
 if(e.target.id==="keywordForm"){await saveKeywords();return;}
 if(e.target.id==="answerForm")await submitAnswer();
});
window.addEventListener("hashchange",()=>{render();if(account&&route()==="study"&&!session)loadTopics();if(account&&route()==="scope")loadScopeQuestions();if(account&&route()==="personal")loadPersonal();if(account&&["photos","discarded"].includes(route()))loadExtras();if(account&&route()==="alarm")globalThis.RecallAlarm?.refresh(true);window.scrollTo(0,0)});
async function boot(){
 loading=true;error="";busy=true;authError="";render();
 try{account=await api("auth/me");await refresh();await restoreStudy();if(!account.api_key_saved&&!activeSession()&&route()!=="alarm")location.hash="settings";void globalThis.RecallAlarm?.refresh()}
 catch(e){if(!account){authError=e.message==="로그인이 필요합니다."?"":e.message;}else{error=e.message}}
 finally{loading=false;busy=false;render();if(account&&route()==="study"&&!session)loadTopics();if(account&&route()==="scope")loadScopeQuestions();if(account&&route()==="personal")loadPersonal();if(account&&["photos","discarded"].includes(route()))loadExtras()}
}
// PDF scope UI: only the opaque job identifier is retained in sessionStorage; no PDF, key or source text.
let scopeData=null, scopeSelected=new Set(), scopeResults=null, directResult=null, scopeQuestions=[],
    scopeLoaded=false, scopeNotice="", scopeTask="", scopeProgress=null, scopeJobId=null;
function savedPdfJob(){
 if(!account)return null;
 if(scopeJobId)return scopeJobId;
 try{return sessionStorage.getItem("rf-pdf-job:"+account.username)}catch{return null}
}
function setPdfJob(id){
 scopeJobId=id;
 if(!account)return;
 try{const key="rf-pdf-job:"+account.username;if(id)sessionStorage.setItem(key,id);else sessionStorage.removeItem(key)}catch{}
}
async function loadScopeQuestions(){
 if(!account||busy)return;
 if(savedPdfJob()){await resumeDirectPdf();return}
 if(scopeLoaded){await refreshImportJobs();render();return}
 busy=true;render();
 try{scopeQuestions=(await api("scope/questions")).questions;scopeLoaded=true;await refreshImportJobs()}
 catch(e){scopeNotice=e.message}
 finally{busy=false;render()}
}
let importJobs=[];
async function refreshImportJobs(){
 const owner=account;
 try{
   const result=await api("account/pdf-imports");
   if(account===owner)importJobs=result.jobs||[];
 }catch(e){if(account===owner)importJobs=[]}
}
function automationHistory(){
 if(!importJobs.length)return "";
 return '<article class="card"><div class="card-header"><h2>외부 자료 등록 기록</h2></div>'+
 importJobs.map(j=>'<div class="weak-item" style="display:block"><strong>'+esc(j.filename)+'</strong><p class="help">'+
 esc(j.state==="ready"?(j.result?.created??0)+"개 문제 등록 완료":j.state==="running"?"처리 중 "+(j.progress_percent??0)+"%":j.message||"처리 중단")+'</p>'+
 (j.result?.subject&&j.state==="ready"?'<button class="secondary" data-subject="'+esc(j.result.subject)+'">이 과목 복습</button>':"")+'</div>').join("")+'</article>';
}
function scopePage(){
 const mode=dashboard?.mode;
 const pending=!!savedPdfJob(),disabled=busy||pending||!mode||!account.api_key_saved||keyRejected;
 const status=(scopeProgress!==null?'<div class="pdf-progress" role="status"><div class="pdf-progress-head"><strong>'+esc(scopeTask||(directResult?"출제 완료":"진행 상태"))+'</strong><b>'+scopeProgress+'%</b></div><progress max="100" value="'+scopeProgress+'" aria-label="PDF 출제 진행률"></progress><p class="help">완료된 작업량 기준 예상 진행률입니다.</p></div>':scopeTask?notice(scopeTask):"")+
 notice(scopeNotice)+(pending&&!busy?'<button type="button" class="secondary" data-action="pdf-resume">진행률 다시 확인</button>':"");
 let html=header("PDF로 문제 만들기")+
 '<div class="action-row"><button class="secondary" data-nav="photos">사진 문제 등록</button></div>'+
 '<article class="card account-card"><div class="card-header"><h2>학습 자료</h2></div>'+
 (!account.api_key_saved||keyRejected?notice(keyRejected?"Upstage 인증에 실패했습니다. 설정에서 유효한 키를 다시 등록하세요.":"설정에서 Upstage API 키를 먼저 등록하세요."):"")+
 '<form id="pdfForm"><label class="answer-label" for="studyPdf">PDF 파일</label><input class="field" id="studyPdf" type="file" accept="application/pdf,.pdf" required '+(disabled?"disabled":"")+'>'+
 '<p class="help">PDF 전체를 분석합니다. 20MB 이하 · 최대 300쪽 (범위 분석은 150쪽).</p>'+
 '<p class="help">일반 PDF는 업로드한 내용 자체에서 출제합니다. 기존 변리사 자료집에서 관련 문제를 찾으려면 범위 분석을 선택하세요.</p>'+
 '<label class="answer-label" for="directSubject">과목 (선택)</label><input class="field" id="directSubject" maxlength="50" placeholder="비워 두면 자동 분류" '+(disabled?"disabled":"")+'>'+
 '<label class="answer-label" for="directCount">자동 출제 문제 수</label><select class="field" id="directCount" '+(disabled?"disabled":"")+'><option value="1">1개</option><option value="3">3개</option><option value="5">5개</option><option value="10">10개</option><option value="20" selected>20개</option><option value="30">30개</option><option value="50">50개</option><option value="75">75개</option><option value="100">100개</option></select>'+'<p class="help">원문 근거가 충분한 단답·서술형 문제를 출제합니다. 부족한 문항은 추가 생성·검수를 시도하며 실제 생성 수는 요청보다 적을 수 있습니다.</p>'+
 '<label class="topic-option"><input id="pdfConsent" type="checkbox" required '+(disabled?"disabled":"")+'><span>PDF 전체를 Upstage로 전송하는 데 동의합니다. 문서 인식·임베딩·근거 검색·학습목표 설계·독립 풀이·검수 비용은 페이지, 텍스트 분량 및 요청 문제 수(추가 출제 포함)에 따라 발생합니다. 개인 자료로 추출 텍스트와 임베딩이 저장됩니다.</span></label>'+
 '<div class="action-row"><button class="primary" id="directGenerate" type="submit" '+(disabled?"disabled":"")+'>PDF에서 자동 출제</button><button class="secondary" id="legacyScope" type="submit" '+(disabled?"disabled":"")+'>범위 분석</button></div></form>'+status+'</article>';
 if(directResult){
   html+='<article class="card"><div class="card-header"><h2>자동 출제 결과</h2></div>'+
     '<p><strong>'+esc(directResult.subject)+'</strong> · '+esc(directResult.filename)+'</p>'+
     '<p>'+esc(directResult.created)+'개 문제 자동 검수 통과 및 복습 추가 (요청 '+esc(directResult.requested)+'개)'+(directResult.replayed?' · 기존 결과':'')+'</p>'+
     directResult.warnings.map(w=>notice(w)).join("")+
     (directResult.rejected&&Object.keys(directResult.rejected).length?'<p class="help">제외 내역: '+[["invalid_candidate","질문·근거 형식"],["duplicate","중복"],["quality_review_required","검수 불통과"],["no_grounded_candidate","유효 후보 없음 (묶음)"],["incomplete_generation","생성 응답 미완료"],["incomplete_qa","검수 응답 미완료"]].filter(([key])=>directResult.rejected[key]).map(([key,label])=>label+' '+esc(directResult.rejected[key])+'회').join(" · ")+'</p>':"")+
     '<p class="help">문서 인식 '+esc(directResult.parsed_pages??directResult.pages?.length??0)+'쪽 · 출제 가능한 '+esc(directResult.readable_pages??directResult.pages?.length??0)+'쪽 · Chat '+esc(directResult.chat_calls)+'회 · 임베딩 '+esc(directResult.embedding_calls)+'회</p>'+
     '<button class="secondary" data-subject="'+esc(directResult.subject)+'">이 과목 복습</button></article>';
 }
 if(scopeData){
   const ts=scopeData.topics;
   html+='<article class="card study-picker"><div class="card-header"><h2>출제할 주제</h2><span class="light-pill">'+ts.length+'개</span></div>'+
     '<p class="help">분석한 PDF 페이지: '+esc(scopeData.selected_pages.join(", "))+' · 최대 '+scopeData.max_topics+'개 선택</p>'+
     scopeData.warnings.map(w=>notice(w)).join("")+
     '<div class="topic-list">'+(ts.length?ts.map(t=>'<label class="topic-option"><input type="checkbox" data-scope-topic="'+esc(t.topic_id)+'" '+(scopeSelected.has(t.topic_id)?"checked ":"")+
       (busy||t.subject==="미분류"?"disabled":"")+'><span class="topic-name"><strong>'+esc(t.subject)+'</strong> · '+esc(t.topic)+'<small class="help"> · PDF '+esc(t.pages.join(", "))+'쪽</small></span></label>').join(""):notice("확인된 주제가 없습니다."))+'</div>'+
     (scopeData.status==="partial"?'<label class="topic-option"><input type="checkbox" id="allowPartial" '+(busy?"disabled":"")+'><span>일부 범위가 제외된 것을 확인했습니다. 검증된 주제만 출제합니다.</span></label>':"")+
     '<p class="help">주제별 최대 1문제. 원문 근거가 불충분하면 출제하지 않으며, 실제 학습 모드에서는 직접 검수 후 풀 수 있습니다.</p>'+
     '<div class="action-row"><span id="scopeCount" class="help"></span><button id="scopeGenerate" class="primary" data-action="scope-generate" '+(disabled||!scopeSelected.size||scopeData.status==="partial"?"disabled":"")+'>문제 생성</button></div></article>';
 }
 if(scopeResults){
   const statusText={created:"생성",reused:"기존 문항 배정",already_processed:"처리 완료",blocked:"검토 필요",skipped:"근거 부족"};
   html+='<article class="card"><div class="card-header"><h2>생성 결과</h2></div>'+
     scopeResults.warnings.map(w=>notice(w)).join("")+
     scopeResults.topics.map(t=>'<div class="weak-item"><div class="weak-details"><strong>'+esc(t.topic)+'</strong><small>'+esc(statusText[t.outcome]||t.outcome)+'</small></div></div>').join("")+'</article>';
 }
 html+=automationHistory();
 html+='<article class="card"><div class="card-header"><h2>내 자료 복습 문제</h2><button class="text-link" data-action="scope-reload" '+(busy?"disabled":"")+'>새로고침</button></div>'+
   (scopeQuestions.length?scopeQuestions.map(q=>'<article class="weak-item" style="display:block"><p><strong>'+esc(q.subject)+' · '+esc(q.scope_topic)+'</strong></p><p>'+mathText(q.question_text,q.subject,true)+'</p><p class="help">원문 '+esc(q.evidence_pages.join(", "))+(q.source?.endsWith(".md")?"구간":"쪽")+' · '+esc(personalStatus(q))+'</p><div class="action-row">'+questionActions(q)+'</div></article>').join(""):notice("아직 등록된 자료의 문제가 없습니다."))+'</article>';
 return html;
}
function updateScopeControls(){
 const button=$("scopeGenerate"),count=$("scopeCount");if(!button||!scopeData)return;
 const n=scopeSelected.size;
 if(count)count.textContent=n+"개 선택 · Chat 최대 "+(1+2*n)+"회, 임베딩 최대 1회";
 button.disabled=busy||!n||!dashboard?.mode||!account?.api_key_saved||keyRejected||
     (scopeData.status==="partial"&&!$("allowPartial")?.checked);
}
async function analyzePdf(){
 const file=$("studyPdf").files[0],pages="";
 if(!file||!$("pdfConsent").checked)return;
 if(file.size>20*1024*1024){scopeNotice="PDF는 20MB 이하로 선택하세요.";render();return;}
 busy=true;scopeProgress=null;scopeTask="학습 범위 분석 중…";scopeNotice="";directResult=null;scopeData=null;scopeSelected.clear();scopeResults=null;render();
 try{
   const params=new URLSearchParams({pages,confirmed:"true"});
   scopeData=await api("scope/analyze?"+params,{method:"POST",headers:{"Content-Type":"application/pdf"},body:file});
   scopeNotice="범위 분석 완료 · "+scopeData.api_calls+"회 호출";
 }catch(e){scopeNotice=e.message}
 finally{busy=false;scopeTask="";render()}
}
async function waitDirectPdf(jobId){
 const owner=account;
 while(account===owner&&account){
   let job;
   try{job=await api("scope/jobs/"+encodeURIComponent(jobId),{timeoutMs:15000})}
   catch(e){
     if(e.status===404){setPdfJob(null);throw new Error("처리 상태가 만료되었습니다. 내 자료 복습 문제를 확인하세요.")}
     // Keep the ID for retry rather than uploading and charging again.
     throw new Error("진행 상태를 확인하지 못했습니다. 진행률 다시 확인 버튼을 눌러 주세요.");
   }
   if(account!==owner)return null;
   if(job.state==="error"){setPdfJob(null);throw new Error(job.message)}
   if(job.state==="ready"){setPdfJob(null);scopeProgress=100;return job.result}
   const stage={inspecting:"PDF 확인",reading:"문서 인식",classifying:"과목 분류·자료 준비",generating:"문제 생성 및 자동 검수",refilling:"부족한 문제 추가 출제 및 검수",embedding:"학습 자료 임베딩",retrieving:"관련 근거 검색",saving:"문제 저장"}[job.stage]||"처리";
   const amount=job.total?" · "+job.done+" / "+job.total+(job.stage==="reading"||job.stage==="inspecting"?"쪽":(job.stage==="generating"||job.stage==="refilling")?"단계":""):"";
   scopeTask=stage+amount+" 처리 중";
   if(Number.isFinite(job.progress_percent))scopeProgress=Math.max(scopeProgress??0,Math.min(99,Math.max(0,Math.floor(job.progress_percent))));
   if(route()==="scope")render();
   await new Promise(resolve=>setTimeout(resolve,2000));
 }
 return null;
}
async function finishDirectPdf(result){
 if(!result||!account)return;
 directResult=result;scopeProgress=100;scopeTask="출제 완료";
 scopeNotice="자동 출제 완료";personalLoaded=false;topicLoaded=false;
 if(route()==="scope")render();
 try{scopeQuestions=(await api("scope/questions")).questions;scopeLoaded=true;await refresh()}
 catch(e){scopeNotice="문제 생성 완료. 복습 목록을 새로고침하세요."}
}
async function resumeDirectPdf(){
 const jobId=savedPdfJob();if(!jobId||busy)return;
 busy=true;scopeJobId=jobId;scopeNotice="";scopeTask="출제 진행률 확인 중…";scopeProgress=scopeProgress??0;render();
 try{await finishDirectPdf(await waitDirectPdf(jobId))}
 catch(e){scopeNotice=e.message;if(!savedPdfJob())scopeProgress=null}
 finally{busy=false;scopeTask="";render()}
}
async function generateDirectPdf(){
 const file=$("studyPdf").files[0],pages="";
 const subject=$("directSubject").value.trim(),count=$("directCount").value;
 if(!file||!$("pdfConsent").checked||busy||savedPdfJob())return;
 if(file.size>20*1024*1024){scopeNotice="PDF는 20MB 이하로 선택하세요.";render();return;}
 busy=true;scopeTask="PDF 업로드 중…";scopeProgress=null;scopeNotice="";scopeData=null;scopeSelected.clear();scopeResults=null;directResult=null;render();
 try{
   const params=new URLSearchParams({pages,subject,count,filename:file.name,confirmed:"true",background:"true"});
   let result=await api("scope/direct?"+params,{method:"POST",headers:{"Content-Type":"application/pdf"},body:file});
   if(result.job_id){
     setPdfJob(result.job_id);scopeProgress=0;
     result=await waitDirectPdf(result.job_id);
   }
   await finishDirectPdf(result);
 }catch(e){scopeNotice=e.message;if(!savedPdfJob())scopeProgress=null}
 finally{busy=false;scopeTask="";render()}
}
async function generateScope(){
 if(!scopeData||!scopeSelected.size||busy)return;
 const ids=[...scopeSelected],partial=!!$("allowPartial")?.checked;
 if(scopeData.status==="partial"&&!partial)return;
 if(!confirm("선택한 "+ids.length+"개 주제로 문제를 생성할까요? 본인 API 키로 검색·검수 비용이 발생합니다.\nChat 최대 "+(1+2*ids.length)+"회, 임베딩 최대 1회"))return;
 busy=true;scopeProgress=null;scopeTask="검색 및 문제 생성·검수 중…";scopeNotice="";scopeResults=null;render();
 try{
   scopeResults=await api("scope/generate",{method:"POST",body:JSON.stringify({scope_id:scopeData.scope_id,topic_ids:ids,allow_partial:partial,confirmed:true})});
   scopeNotice="문제 생성 완료";
   personalLoaded=false;topicLoaded=false;
   scopeQuestions=(await api("scope/questions")).questions;scopeLoaded=true;
   await refresh();
 }catch(e){scopeNotice=e.message}
 finally{busy=false;scopeTask="";scopeSelected.clear();render()}
}
let personalQuestions=[],personalPreview=null,personalLoaded=false,personalNotice="",weakResult=null;
function personalStatus(q){
 if(q.personal_review_status==="rejected")return "학습 제외";
 if(q.personal_review_status==="approved")return "승인됨";
 return q.review_status==="approved"?"승인됨":"검수 필요";
}
function canPlay(q){
 return q.personal_review_status!=="rejected"&&(dashboard?.mode==="test"||q.review_status==="approved"||q.personal_review_status==="approved");
}
function questionActions(q){
 const id=esc(q.question_id),own=q.question_scope!=="shared";
 return (own?'<button class="secondary" data-personal-preview="'+id+'">원문 검수</button>':"")+
   (canPlay(q)?'<button class="secondary" data-scope-quiz="'+id+'">복습</button><button class="text-link" data-scope-quiz="'+id+'" data-free="true">자유 복습</button>':"");
}
async function loadPersonal(){
 if(!account||busy||personalLoaded)return;
 busy=true;render();
 try{personalQuestions=(await api("personal")).questions;personalLoaded=true}
 catch(e){personalNotice=e.message}
 finally{busy=false;render()}
}
function personalPage(){
 let html=header("내 문제 검수")+notice(personalNotice);
 if(personalPreview){
   const q=personalPreview;
   return html+'<article class="card study-card"><button class="text-link" data-action="personal-back">← 목록으로</button>'+
    '<p class="subject-label">'+esc(q.subject)+'</p><h2 class="question">'+mathText(q.question_text,q.subject,true)+'</h2>'+
    '<div class="feedback"><h3>모범답안</h3><p>'+mathText(q.answer,q.subject)+'</p><h3>원문 근거 · '+esc(q.source)+' '+esc(q.evidence_pages.join(", "))+(q.source?.endsWith(".md")?"구간":"쪽")+'</h3><p style="white-space:pre-wrap">'+mathText(q.evidence,q.subject)+'</p></div>'+
    keywordPanel(q,q.answer)+notice(q.source_ok?"원문과 정답·조건·예외를 직접 확인하세요. 승인은 내 학습에만 적용됩니다.":"원문 검증 실패: 승인할 수 없습니다.")+
    '<div class="action-row"><button class="secondary" data-action="personal-reject" '+(busy?"disabled":"")+'>내 학습에서 제외</button><button class="primary" data-action="personal-approve" '+(busy||!q.source_ok?"disabled":"")+'>확인 후 승인</button></div></article>';
 }
 return html+'<div class="action-row"><button class="secondary" data-nav="discarded">버린 문제 보기</button></div><article class="card"><div class="card-header"><h2>개인화 문제</h2><button class="text-link" data-action="personal-refresh">새로고침</button></div>'+
  (personalQuestions.length?personalQuestions.map(q=>'<article class="weak-item" style="display:block"><p><strong>'+esc(q.subject)+'</strong> · '+esc(personalStatus(q))+'</p><p>'+mathText(q.question_text,q.subject,true)+'</p><div class="action-row">'+questionActions(q)+'</div></article>').join(""):notice(busy?"불러오는 중…":"개인화 문제 없음"))+'</article>';
}
async function openPersonalPreview(id){
 busy=true;keywordEditor=null;personalPreview=null;personalNotice="";navigate("personal");render();
 try{personalPreview=await api("personal/"+encodeURIComponent(id)+"/preview")}
 catch(e){personalNotice=e.message}
 finally{busy=false;render()}
}
async function decidePersonal(decision){
 if(!personalPreview||busy)return;
 if(!confirm(decision==="approved"?"원문과 정답을 확인했고 내 학습용으로 승인할까요?":"이 문제를 내 학습 목록에서 제외할까요?"))return;
 busy=true;render();
 try{
   await api("personal/"+encodeURIComponent(personalPreview.question_id)+"/decision",{method:"POST",body:JSON.stringify({question_version:personalPreview.question_version,decision})});
   personalPreview=null;personalNotice=decision==="approved"?"승인 완료":"학습 제외 완료";
   personalQuestions=(await api("personal")).questions;personalLoaded=true;
   scopeLoaded=false;topicLoaded=false;await refresh();
 }catch(e){personalNotice=e.message}
 finally{busy=false;render()}
}
function weakControls(){
 return '<article class="card"><div class="card-header"><h2>취약 개념 추가 출제</h2><button class="primary" data-action="weak-generate" '+(busy||!account.api_key_saved||keyRejected?"disabled":"")+'>문제 만들기</button></div><p class="help">두 번 이상 어려움을 겪은 주제 중 하나를 선택해 자동 출제합니다. 본인 API 키로 검색·생성·검수 비용이 발생합니다.</p>'+
  (weakResult?notice(weakResult)+'<button class="secondary" data-nav="personal">내 문제 검수</button>':"")+notice(error)+'</article>';
}
async function generateWeak(){
 if(busy||!confirm("취약 개념 문제 최대 1개를 만들까요? 임베딩 최대 1회, Chat 최대 2회가 발생합니다."))return;
 busy=true;error="";weakResult="추가 문제 생성 중…";render();
 try{
   const r=await api("personal/weak",{method:"POST",body:JSON.stringify({confirmed:true,limit:1})});
   weakResult=r.selected?r.results.map(x=>x.outcome==="created"||x.outcome==="reused"?"개인 문제 생성 완료":"검증 가능한 신규 문제 없음").join(" · "):"지금 추가 출제할 취약 개념이 없습니다.";
   personalLoaded=false;topicLoaded=false;await refresh();
 }catch(e){weakResult="";error=e.message}
 finally{busy=false;render()}
}
boot();
if("serviceWorker" in navigator && window.isSecureContext){
 window.addEventListener("load",()=>navigator.serviceWorker.register("/sw.js").catch(()=>{}));
}

async function loadExtras(){
 const r=route();if(!account||busy||(r==="photos"?photoLoaded:discardLoaded))return;
 busy=true;render();
 try{const data=await api(r==="photos"?"photos":"discards");if(r==="photos"){photoList=data.questions;photoLoaded=true}else{discardList=data.questions;discardLoaded=true}}
 catch(e){if(r==="photos")photoNotice=e.message;else discardNotice=e.message}
 finally{busy=false;render()}
}
function extraPage(r){
 if(r==="discarded")return header("버린 문제")+notice(discardNotice)+'<article class="card"><p class="help">내 복습에서만 제외된 문항입니다. 복원하면 기존 학습 기록과 복습 주기를 다시 사용합니다.</p>'+
 (discardList.length?discardList.map(q=>'<div class="weak-item"><div class="weak-details"><strong>'+esc(q.subject)+'</strong><p>'+mathText(q.question_text,q.subject,true)+'</p></div><button class="secondary" data-restore="'+esc(q.question_id)+'">복원</button></div>').join(""):notice("버린 문제 없음"))+
 '<button class="secondary" data-action="extras-reload">새로고침</button></article>';
 const blocked=busy||!account.api_key_saved||keyRejected;
 return header("사진 문제")+notice(photoNotice)+'<article class="card account-card"><div class="card-header"><h2>사진 등록</h2></div>'+
 (!account.api_key_saved||keyRejected?'<p class="help">정답·해설 자동 생성에는 Upstage API 키가 필요합니다.</p><button class="secondary" data-nav="settings">API 키 설정</button>':"")+
 '<form id="photoForm"><label class="answer-label" for="photoFile">문제 사진 (한 장에 한 문제)</label><input class="field" id="photoFile" type="file" accept="image/jpeg,image/png,.jpg,.jpeg,.png" required '+(blocked?'disabled':'')+'><p class="help">JPG, PNG · 최대 8MB. 원본 사진은 그대로 저장합니다.</p>'+
 '<label class="answer-label" for="photoSubject">과목</label><input class="field" id="photoSubject" maxlength="50" required '+(blocked?'disabled':'')+'><label class="answer-label" for="photoTitle">문제 이름 (선택)</label><input class="field" id="photoTitle" maxlength="120" placeholder="사진 문제" '+(blocked?'disabled':'')+'>'+
 '<label class="topic-option"><input type="checkbox" id="photoConsent" required '+(blocked?'disabled':'')+'><span>모든 가입 사용자에게 원본 사진을 공유하고, Upstage에 사진과 추출 텍스트를 전송합니다. 인식 1회 및 Chat 최대 2회 비용이 발생합니다. 개인정보가 없고 공유할 권리가 있는 사진만 등록하세요.</span></label>'+
 '<div class="action-row"><button class="primary" type="submit" '+(blocked?'disabled':'')+'>'+(busy?"처리 중…":"등록 및 정답 생성")+'</button></div></form></article>'+
 '<article class="card"><div class="card-header"><h2>공용 사진 문제</h2><button class="text-link" data-action="extras-reload">새로고침</button></div>'+
 (photoList.length?photoList.map(q=>'<div class="weak-item"><div class="weak-details"><strong>'+esc(q.subject)+' · '+esc(q.question_text)+'</strong><small>'+esc(q.discarded?"내 복습에서 제외":q.has_reference?"자동 채점 가능":"정답 미확정 · 직접 채점")+'</small></div>'+
 (q.discarded?'<button class="secondary" data-restore="'+esc(q.question_id)+'">복원</button>':'<button class="secondary" data-scope-quiz="'+esc(q.question_id)+'" data-free="false">복습하기</button><button class="text-link" data-scope-quiz="'+esc(q.question_id)+'" data-free="true">자유 복습</button>')+'</div>').join(""):notice("등록된 사진 문제가 없습니다."))+'</article>';
}
async function uploadPhoto(){
 const file=$("photoFile").files[0];if(!file||!$("photoConsent").checked)return;
 if(file.size>8*1024*1024){photoNotice="사진은 최대 8MB입니다.";render();return}
 const subject=$("photoSubject").value.trim(),title=$("photoTitle").value.trim();
 busy=true;photoNotice="사진 인식 · 정답 생성 · 자동 검수 중…";render();
 try{
   const encoded=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(",")[1]);reader.onerror=reject;reader.readAsDataURL(file)});
   const result=await api("photos",{method:"POST",body:JSON.stringify({image:encoded,subject,title,consent:true}),timeoutMs:220000});
   photoNotice=result.auto_grade?"등록 완료 · 자동 정답 및 해설 생성됨":"사진 등록 완료 · 정답을 확정하지 못해 직접 채점으로 제공됩니다.";
   photoLoaded=false;topicLoaded=false;void refreshReviewStats();
 }catch(e){photoNotice=e.message||"사진을 읽을 수 없습니다."}
 finally{busy=false;render();await loadExtras()}
}
async function restoreDiscard(id){
 if(busy)return;busy=true;render();
 try{await api("discards/"+encodeURIComponent(id),{method:"DELETE"});photoLoaded=false;discardLoaded=false;topicLoaded=false;discardNotice="복원했습니다.";photoNotice="복원했습니다.";void refreshReviewStats()}
 catch(e){discardNotice=e.message;photoNotice=e.message}
 finally{busy=false;render();await loadExtras()}
}
