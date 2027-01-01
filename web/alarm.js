"use strict";
// Server owns schedules and quiz occurrences. The PWA only rings in foreground,
// and receives generic Web Push reminders in background.
globalThis.RecallAlarm=(()=>{
 let alarms=[],current=null,pushKey=null,subscription=null,loaded=false,working=false,refreshing=false,
   message="",draft=null,audio=null,soundTimer=null,owner=null;
 const pad=n=>String(n).padStart(2,"0"), days=["월","화","수","목","금","토","일"];
 const zone=()=>Intl.DateTimeFormat().resolvedOptions().timeZone||"Asia/Seoul";
 const time=a=>pad(a.hour)+":"+pad(a.minute);
 const disabled=()=>working?"disabled":"";
 function repeatText(v){return v.length===7?"매일":v.join()==="0,1,2,3,4"?"평일":v.join()==="5,6"?"주말":v.length?v.map(i=>days[i]).join(" · "):"한 번만"}
 function newDraft(){return {id:null,time:"07:00",label:"기상 알람",weekdays:[],subject:"",question_count:1,timezone_name:zone(),push_enabled:false}}
 function editDraft(a){return {id:a.alarm_id,time:time(a),label:a.label,weekdays:[...a.weekdays],subject:a.subject,question_count:a.question_count,timezone_name:a.timezone_name,push_enabled:a.push_enabled}}
 function reset(){
   stopSound();if(audio){audio.close().catch(()=>{});audio=null}alarms=[];current=null;pushKey=null;subscription=null;draft=null;loaded=false;working=false;refreshing=false;message="";owner=null;
 }
 function canPush(){return !!(window.isSecureContext&&"Notification" in window&&"serviceWorker" in navigator&&"PushManager" in window)}
 function draw(){if(account&&route()==="alarm")render()}
 function collectDraft(){
   const form=$("alarmSetup");if(!form||!draft)return;
   const data=new FormData(form);
   draft.time=String(data.get("alarmTime")||"");
   draft.label=String(data.get("label")||"");
   draft.subject=String(data.get("subject")||"");
   draft.question_count=Number(data.get("question_count")||1);
 }
 function sync(){
   current=alarms.filter(a=>a.active).sort((a,b)=>a.due_at.localeCompare(b.due_at))[0]||null;
   if(current){startSound();if(!busy&&route()!=="alarm"){navigate("alarm");return}}
   else stopSound();
 }
 function update(a){alarms=alarms.filter(v=>v.alarm_id!==a.alarm_id).concat(a).sort((a,b)=>time(a).localeCompare(time(b)));sync()}
 function alarmRow(a){
   const id=esc(a.alarm_id);
   return '<article class="card alarm-card alarm-list-item"><div class="alarm-list-head"><div><div class="alarm-list-time">'+time(a)+'</div><strong>'+esc(a.label)+'</strong></div>'+
     '<button type="button" role="switch" aria-checked="'+a.enabled+'" aria-label="'+esc(a.label)+' '+time(a)+' 알람 '+(a.enabled?'끄기':'켜기')+'" class="alarm-switch" data-alarm="toggle" data-id="'+id+'" '+disabled()+'><span></span></button></div>'+
     '<p class="alarm-meta">'+esc(repeatText(a.weekdays))+' · '+esc(a.subject||"전체 과목")+' · '+a.question_count+'문제'+(a.legacy?' · 기존 알람':' · 쉬운 문제 우선')+'</p>'+
     (a.enabled&&a.due_at?'<p class="help">다음 알람: '+esc(new Date(a.due_at).toLocaleString("ko-KR",{timeZone:a.timezone_name,month:"long",day:"numeric",weekday:"short",hour:"numeric",minute:"2-digit"}))+' · '+(a.push_enabled?'푸시 알림 켜짐':'앱 실행 중 알림')+'</p>':'')+
     (a.last_notice?'<p class="help">'+esc(a.last_notice)+'</p>':'')+
     '<div class="action-row"><button class="secondary" data-alarm="edit" data-id="'+id+'" '+disabled()+'>편집</button><button class="text-link" data-alarm="delete" data-id="'+id+'" '+disabled()+'>삭제</button></div></article>'
 }
 function setup(){
   const subjects=catalogSubjects().filter(s=>s.total>0).map(s=>s.subject);
   if(draft.subject&&!subjects.includes(draft.subject))subjects.push(draft.subject);
   return '<article class="card alarm-card"><h2>'+(draft.id?'알람 편집':'새 알람')+'</h2><form id="alarmSetup">'+
     '<label class="answer-label" for="alarmTime">시간</label><input class="field alarm-clock-input" type="time" id="alarmTime" name="alarmTime" required value="'+esc(draft.time)+'">'+
     '<label class="answer-label">반복</label><div class="alarm-days" role="group" aria-label="반복 요일">'+days.map((d,i)=>'<button type="button" data-alarm-day="'+i+'" aria-pressed="'+draft.weekdays.includes(i)+'" '+disabled()+'>'+d+'</button>').join("")+'</div>'+
     '<div class="action-row alarm-shortcuts">'+[['weekday','평일'],['weekend','주말'],['everyday','매일'],['once','한 번']].map(([k,v])=>'<button type="button" class="text-link" data-alarm="'+k+'" '+disabled()+'>'+v+'</button>').join("")+'</div>'+
     '<p class="help">'+esc(repeatText(draft.weekdays))+' · '+(draft.weekdays.length?'선택한 요일마다 반복':'다음 해당 시각에 한 번만 울림')+'</p>'+
     '<label class="answer-label" for="alarmLabel">이름</label><input class="field" id="alarmLabel" name="label" maxlength="60" value="'+esc(draft.label)+'">'+
     '<label class="answer-label" for="alarmSubject">출제 과목</label><select class="field" id="alarmSubject" name="subject"><option value="">전체 과목</option>'+subjects.map(s=>'<option value="'+esc(s)+'" '+(s===draft.subject?'selected':'')+'>'+esc(s)+'</option>').join("")+'</select>'+
     '<label class="answer-label" for="alarmCount">문제 수</label><select class="field" id="alarmCount" name="question_count">'+Array.from({length:10},(_,i)=>i+1).map(n=>'<option value="'+n+'" '+(n===draft.question_count?'selected':'')+'>'+n+'문제'+(n===1?' (추천)':'')+'</option>').join("")+'</select>'+
     '<p class="help">기존 학습 문제에서 쉬운 문항을 우선 자동 출제해요. 정답이면 바로 종료되고, 오답이면 정답을 정확히 받아써야 해요. 시간대: '+esc(draft.timezone_name)+'</p>'+
     '<section class="alarm-push"><h3>휴대폰 알림</h3><p class="help">iPhone은 홈 화면에 설치한 앱에서 알림을 허용하세요. 푸시 알림은 약 2분 간격으로 재전송하며 OS 설정에 따라 소리와 전달이 달라집니다.</p>'+
     '<button class="secondary" type="button" data-alarm="push" '+(working||subscription||!pushKey||!canPush()?'disabled':'')+'>'+(subscription?"이 기기 알림 허용됨":draft.push_enabled?"이 기기에 알림 다시 연결":"이 기기 백그라운드 알림 허용")+'</button>'+
     (!pushKey||!canPush()?'<p class="help">이 환경은 백그라운드 푸시를 지원하지 않습니다.</p>':'')+'</section>'+
     '<div class="action-row"><button class="primary" type="submit" '+disabled()+'>알람 저장</button><button class="secondary" type="button" data-alarm="close" '+disabled()+'>취소</button></div>'+notice(message)+'</form></article>'
 }
 function page(){
   const h=header("문제 알람");
   if(!loaded)return h+'<div class="card">'+notice(message||"알람을 불러오는 중…")+'<button class="secondary" data-alarm="refresh">다시 조회</button></div>';
   if(current?.active){
     const transcribe=current.phase==="transcribe",q=current.question;
     return h+'<article class="card alarm-card ringing" aria-live="polite"><div class="card-header"><h2>알람이 울리고 있어요</h2><span class="pill">'+(current.index+1)+' / '+current.total+'</span></div>'+
       '<p class="help">'+esc(current.label)+(q.subject?' · '+esc(q.subject):'')+'</p><h3 class="question">'+mathText(q.prompt,q.subject,true)+'</h3>'+
       (transcribe?'<div class="feedback incorrect"><strong>오답입니다. 정확하게 받아쓰세요.</strong><p class="alarm-reference">'+esc(current.correct_text)+'</p><p class="help">대소문자, 띄어쓰기, 문장부호까지 동일해야 완료돼요.</p></div>'+
         '<form id="alarmTranscription"><label class="answer-label" for="alarmText">정답 받아쓰기</label><input class="field" id="alarmText" name="text" required maxlength="300" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" '+disabled()+'><button class="primary alarm-wide" type="submit" '+disabled()+'>확인</button></form>':
         '<div class="alarm-choices">'+q.options.map((v,i)=>'<button class="secondary alarm-choice" data-alarm-choice="'+i+'" '+disabled()+'><span>'+String.fromCharCode(65+i)+'.</span> '+esc(v)+'</button>').join("")+'</div>')+
       notice(message)+'<div class="action-row">'+(!audio||audio.state!=="running"?'<button class="secondary" data-alarm="sound">알람 소리 켜기</button>':'<span class="help">문제를 완료하면 소리가 멈춰요.</span>')+
       '<button class="text-link" data-alarm="cancel" '+disabled()+'>비상 알람 중단</button></div></article>';
   }
   return h+'<div class="alarm-toolbar"><button class="primary" data-alarm="add" '+(working||alarms.length>=20||draft?'disabled':'')+'>+ 알람 추가</button><button class="secondary" data-alarm="sound">소리 준비</button></div>'+
     (draft?setup():notice(message))+
     (!alarms.length&&!draft?'<div class="card empty">설정된 알람이 없어요.</div>':'')+
     alarms.map(alarmRow).join("")+
     '<p class="help">반드시 일어나야 하는 날은 휴대폰 기본 알람과 함께 사용하세요. PWA는 잠금·무음·집중 모드에서 연속 소리를 보장하지 않습니다.</p>'
 }
 function unlockSound(){
   try{
     const Audio=window.AudioContext||window.webkitAudioContext;
     if(!Audio)return;
     if(!audio||audio.state==="closed")audio=new Audio();
     if(audio.state!=="running")audio.resume().then(()=>{if(current?.active){startSound();draw()}}).catch(()=>{});
   }catch{}
 }
 function pulse(){
   if(!audio||audio.state!=="running")return;
   try{
     const oscillator=audio.createOscillator(),gain=audio.createGain();
     // Keep the original ambient Web Audio behavior; strengthen only the alarm waveform.
     oscillator.type="square";oscillator.frequency.value=980;
     const t=audio.currentTime;gain.gain.setValueAtTime(0.001,t);gain.gain.exponentialRampToValueAtTime(0.66,t+0.025);
     gain.gain.setValueAtTime(0.66,t+0.23);
     gain.gain.exponentialRampToValueAtTime(0.001,t+0.30);
     oscillator.connect(gain);gain.connect(audio.destination);oscillator.start(t);oscillator.stop(t+0.31);
     oscillator.onended=()=>{oscillator.disconnect();gain.disconnect()};
   }catch{}
 }
 function startSound(){if(soundTimer!==null)return;pulse();soundTimer=setInterval(pulse,760)}
 function stopSound(){if(soundTimer!==null){clearInterval(soundTimer);soundTimer=null}}
 function closeNotifications(){
   navigator.serviceWorker?.getRegistration().then(async reg=>{
     for(const n of await reg?.getNotifications({tag:"recallforge-quiz-alarm"})||[])n.close();
   }).catch(()=>{});
 }
 async function refresh(force=false){
   if(!account||(!account.study_session_supported&&route()!=="alarm")||refreshing||working)return;
   if(owner!==account){reset();owner=account}
   const identity=account;refreshing=true;
   try{
     const data=await api("alarm",{timeoutMs:7000});
     if(account!==identity||working)return;
     const changed=JSON.stringify(alarms)!==JSON.stringify(data.alarms),wasLoaded=loaded;
     const old=current;
     if(route()==="alarm")collectDraft();
     alarms=data.alarms;pushKey=data.push_key;loaded=true;
     if(!wasLoaded&&!alarms.length)draft=newDraft();
     sync();
     if(old&&!current)closeNotifications();
     // Do not erase typed dictation because another schedule changed.
     const next=current;
     const activeChanged=old?.occurrence_id!==next?.occurrence_id||old?.phase!==next?.phase||old?.index!==next?.index;
     if(route()==="alarm"&&(!wasLoaded||activeChanged||(!next&&(changed||force))))draw();
   }catch(e){if(account===identity&&route()==="alarm"&&!loaded){message=e.message;draw()}}
   finally{if(account===identity)refreshing=false}
 }
 function toBytes(value){
   const str=atob(value.replace(/-/g,"+").replace(/_/g,"/")+"=".repeat((4-value.length%4)%4));
   return Uint8Array.from(str,c=>c.charCodeAt(0))
 }
 async function enablePush(){
   if(!canPush()||!pushKey||working)return;
   collectDraft();working=true;message="";
   const identity=account;
   try{
     // Permission request must happen in a direct user gesture (including iOS).
     const permission=await Notification.requestPermission();
     if(permission!=="granted")throw new Error("알림 권한을 허용해야 합니다. 휴대폰 설정을 확인하세요.");
     const registration=await Promise.race([navigator.serviceWorker.ready,new Promise((_,reject)=>setTimeout(()=>reject(new Error("앱을 새로 열고 다시 시도하세요.")),8000))]);
     const applicationServerKey=toBytes(pushKey);
     let sub=await registration.pushManager.getSubscription();
     if(sub&&sub.options?.applicationServerKey){
       const old=new Uint8Array(sub.options.applicationServerKey);
       if(old.length!==applicationServerKey.length||old.some((v,i)=>v!==applicationServerKey[i])){
         await sub.unsubscribe();sub=null;
       }
     }
     if(!sub)sub=await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey});
     if(account===identity){const v=sub.toJSON();subscription={endpoint:v.endpoint,keys:v.keys};message="이 기기의 알림을 허용했습니다."}
   }catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw()}}
 }
 async function save(){
   if(working||!draft)return;collectDraft();
   if(!/^([01]\d|2[0-3]):[0-5]\d$/.test(draft.time)){message="시간을 선택하세요.";draw();return}
   if(!subscription&&!draft.push_enabled&&!confirm("백그라운드 알림 없이 예약할까요? 앱에서 나가면 알람이 울리지 않을 수 있습니다."))return;
   unlockSound();working=true;message="";
   const identity=account,d=draft,[hour,minute]=d.time.split(":").map(Number);
   try{
     const body={hour,minute,label:d.label,weekdays:d.weekdays,subject:d.subject,question_count:d.question_count,timezone_name:d.timezone_name};
     if(subscription)body.subscription=subscription;
     const result=await api(d.id?"alarm/"+d.id:"alarm",{method:d.id?"PUT":"POST",body:JSON.stringify(body),timeoutMs:15000});
     if(account===identity){draft=null;update(result.alarm);message="알람을 저장했습니다.";loaded=true}
   }catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw()}}
 }
 async function submit(answer){
   if(working||!current?.active)return;
   unlockSound();working=true;message="";
   const identity=account,before=current;
   try{
     const result=await api("alarm/answer",{method:"POST",body:JSON.stringify({alarm_id:before.alarm_id,occurrence_id:before.occurrence_id,index:before.index,...answer}),timeoutMs:12000});
     if(account!==identity)return;
     update(result.alarm);
     if(result.alarm.phase==="transcribe"&&before.phase==="transcribe")message="정확한 철자, 띄어쓰기와 문장부호를 다시 확인하세요.";
     if(result.completed)message="모든 문제를 완료했어요. 알람이 종료됐습니다.";
     if(!current)closeNotifications();
   }catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw();if(current?.phase==="transcribe")$("alarmText")?.focus()}}
 }
 async function change(action,a){
   if(!a||working)return;
   if(action==="delete"&&!confirm("이 알람을 삭제할까요?"))return;
   if(action==="cancel"&&!confirm("이번 알람을 비상 중단할까요? 반복 예약은 유지됩니다."))return;
   collectDraft();working=true;message="";const identity=account;
   try{
     const base="alarm/"+a.alarm_id;
     const result=await api(base+(action==="cancel"?"/skip":""),{method:action==="delete"?"DELETE":action==="cancel"?"POST":"PATCH",...(action==="toggle"?{body:JSON.stringify({enabled:!a.enabled})}:{})});
     if(account===identity){
       if(action==="delete"){alarms=alarms.filter(x=>x.alarm_id!==a.alarm_id);if(draft?.id===a.alarm_id)draft=null;sync();message="알람을 삭제했습니다."}
       else {update(result.alarm);message=action==="cancel"?"이번 알람을 중단했습니다.":result.alarm.enabled?"알람을 켰습니다.":"알람을 껐습니다."}
       if(!current)closeNotifications();
     }
   }catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw()}}
 }
 document.addEventListener("click",e=>{
   const b=e.target.closest("button");if(!b||b.disabled||!account||route()!=="alarm")return;
   if(b.hasAttribute("data-alarm-choice")){void submit({choice:Number(b.dataset.alarmChoice)});return}
   if(working)return;
   if(b.hasAttribute("data-alarm-day")&&draft){collectDraft();const day=Number(b.dataset.alarmDay);draft.weekdays=draft.weekdays.includes(day)?draft.weekdays.filter(v=>v!==day):[...draft.weekdays,day].sort();draw();return}
   const a=alarms.find(x=>x.alarm_id===b.dataset.id);
   switch(b.dataset.alarm){
     case "refresh":void refresh(true);break;
     case "add":draft=newDraft();message="";draw();break;
     case "edit":if(a){draft=editDraft(a);message="";draw();$("alarmSetup")?.scrollIntoView({block:"start"})}break;
     case "close":draft=null;message="";draw();break;
     case "weekday":case "weekend":case "everyday":case "once":
       if(draft){collectDraft();draft.weekdays=({weekday:[0,1,2,3,4],weekend:[5,6],everyday:[0,1,2,3,4,5,6],once:[]})[b.dataset.alarm];draw()}break;
     case "push":void enablePush();break;
     case "sound":collectDraft();unlockSound();if(current?.active)startSound();message="알람 소리가 준비되었습니다.";draw();break;
     case "cancel":void change("cancel",current);break;
     case "toggle":case "delete":void change(b.dataset.alarm,a);break;
   }
 });
 document.addEventListener("submit",e=>{
   if(route()!=="alarm"||!account)return;
   if(e.target.id==="alarmSetup"){e.preventDefault();void save()}
   if(e.target.id==="alarmTranscription"){e.preventDefault();void submit({transcription:$("alarmText").value})}
 });
 document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")void refresh()});
 navigator.serviceWorker?.addEventListener("message",e=>{if(e.data?.type==="quiz-alarm"){void refresh();if(account)navigate("alarm")}});
 setInterval(()=>{if(document.visibilityState==="visible")void refresh()},5000);
 return {page,refresh,reset};
})();
