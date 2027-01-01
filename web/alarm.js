"use strict";
// Server owns schedules and quiz occurrences. The PWA only rings in foreground,
// and receives generic Web Push reminders in background.
globalThis.RecallAlarm=(()=>{
 let alarms=[],current=null,pushKey=null,subscription=null,loaded=false,working=false,refreshing=false,
   message="",draft=null,audio=null,soundTimer=null,owner=null;
 let previewTimer=null,previewing=false,previousSession=null;
 const liveTones=new Set();
 const nativeBridge=()=>window.webkit?.messageHandlers?.recallForgeAlarm;
 const isNative=()=>!!nativeBridge();
 let nativeState=null,nativeQueue=Promise.resolve();
 function nativeRequest(payload){
   const call=nativeQueue.catch(()=>{}).then(()=>nativeBridge().postMessage(payload));
   nativeQueue=call.catch(()=>{});
   return call;
 }
 function deviceRows(){
   // Never send question/answer text or credentials into the iOS bridge.
   return alarms.map(({alarm_id,label,hour,minute,timezone_name,weekdays,enabled,due_at,active})=>
     ({alarm_id,label,hour,minute,timezone_name,weekdays,enabled,due_at,active}));
 }
 async function syncNative(completed=[]){
   if(!isNative()||!account||!loaded)return null;
   const identity=account;
   let state;
   try{
     state=await nativeRequest({action:"sync",account:identity.username,alarms:deviceRows(),completed});
   }catch(e){
     state={authorization:"unknown",registered:[],errors:{device:"기기 알람 동기화 실패. 다시 시도하세요."}};
   }
   if(identity!==account)return null;
   const changed=JSON.stringify(nativeState)!==JSON.stringify(state);
   nativeState=state;
   if(changed&&!working&&!current&&route()==="alarm"){collectDraft();draw()}
   return state;
 }
 async function requireNativePermission(){
   if(!isNative())return;
   const state=await nativeRequest({action:"authorize"});
   if(state?.authorization!=="authorized"){
     nativeState=state;
     throw new Error("iPhone 설정에서 RecallForge의 알람 권한을 허용해야 합니다.");
   }
 }
 async function nativeAuthorize(){
   if(working||!isNative())return;collectDraft();working=true;message="";
   const identity=account;
   try{await requireNativePermission();await syncNative();if(account===identity)message="기기 시스템 알람 동기화를 완료했습니다."}
   catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw()}}
 }
 async function clearNative(){
   if(isNative())await nativeRequest({action:"clear"});
   nativeState=null;
 }
 function deviceStatus(a){
   if(!isNative())return a.push_enabled?"일반 푸시 알림 켜짐":"앱 실행 중 알림";
   if(nativeState?.registered?.includes(a.alarm_id))return "iPhone 시스템 알람 등록됨";
   if(nativeState?.errors?.[a.alarm_id])return nativeState.errors[a.alarm_id];
   return "기기 미등록 · 시스템 알람 동기화 필요";
 }
 function nativePanel(){
   if(!isNative())return '<div class="notice">웹/PWA 알림은 앱이 닫히거나 무음 모드일 때 기상 알람으로 보장되지 않습니다. iOS 26 이상은 RecallForge iPhone 앱의 시스템 알람을 사용하세요.</div>';
   const errors=Object.values(nativeState?.errors||{});
   return '<article class="card alarm-card"><div class="card-header"><h2>iPhone 시스템 알람</h2><span class="pill">'+(nativeState?.authorization==="authorized"?"권한 허용됨":"권한 확인 필요")+'</span></div>'+
     '<p class="help">시스템에 등록된 알람은 앱이 꺼져 있어도 울립니다. 상단 30초 테스트로 잠금·무음 상태에서 확인하세요.</p>'+
     (errors.length?notice(errors.join(" / ")):"")+
     '<button class="secondary" data-alarm="native-authorize" '+disabled()+'>'+(nativeState?.authorization==="authorized"?"시스템 알람 다시 동기화":"시스템 알람 권한 허용")+'</button></article>'
 }
 const pad=n=>String(n).padStart(2,"0"), days=["월","화","수","목","금","토","일"];
 const zone=()=>Intl.DateTimeFormat().resolvedOptions().timeZone||"Asia/Seoul";
 const time=a=>pad(a.hour)+":"+pad(a.minute);
 const disabled=()=>working?"disabled":"";
 function repeatText(v){return v.length===7?"매일":v.join()==="0,1,2,3,4"?"평일":v.join()==="5,6"?"주말":v.length?v.map(i=>days[i]).join(" · "):"한 번만"}
 function newDraft(){return {id:null,time:"07:00",label:"기상 알람",weekdays:[],subject:"",question_count:1,timezone_name:zone(),push_enabled:false}}
 function editDraft(a){return {id:a.alarm_id,time:time(a),label:a.label,weekdays:[...a.weekdays],subject:a.subject,question_count:a.question_count,timezone_name:a.timezone_name,push_enabled:a.push_enabled}}
 function reset(){
   cancelPreview();stopSound();if(audio){audio.close().catch(()=>{});audio=null}alarms=[];current=null;pushKey=null;subscription=null;draft=null;loaded=false;working=false;refreshing=false;message="";owner=null;nativeState=null;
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
   if(current){cancelPreview();if(!isNative())startSound();if(!busy&&route()!=="alarm"){navigate("alarm");return}}
   else if(!previewing)stopSound();
 }
 function update(a){alarms=alarms.filter(v=>v.alarm_id!==a.alarm_id).concat(a).sort((a,b)=>time(a).localeCompare(time(b)));sync()}
 function alarmRow(a){
   const id=esc(a.alarm_id);
   return '<article class="card alarm-card alarm-list-item"><div class="alarm-list-head"><div><div class="alarm-list-time">'+time(a)+'</div><strong>'+esc(a.label)+'</strong></div>'+
     '<button type="button" role="switch" aria-checked="'+a.enabled+'" aria-label="'+esc(a.label)+' '+time(a)+' 알람 '+(a.enabled?'끄기':'켜기')+'" class="alarm-switch" data-alarm="toggle" data-id="'+id+'" '+disabled()+'><span></span></button></div>'+
     '<p class="alarm-meta">'+esc(repeatText(a.weekdays))+' · '+esc(a.subject||"전체 과목")+' · '+a.question_count+'문제'+(a.legacy?' · 기존 알람':' · 쉬운 문제 우선')+'</p>'+
     (a.enabled&&a.due_at?'<p class="help">다음 알람: '+esc(new Date(a.due_at).toLocaleString("ko-KR",{timeZone:a.timezone_name,month:"long",day:"numeric",weekday:"short",hour:"numeric",minute:"2-digit"}))+' · '+esc(deviceStatus(a))+'</p>':'')+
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
     (isNative()?'<section class="alarm-push"><h3>iPhone 시스템 알람</h3><p class="help">저장 시 기기에도 실제 예약을 등록합니다. 알람 목록에서 등록 상태를 확인하세요.</p></section>':
       '<section class="alarm-push"><h3>휴대폰 알림</h3><p class="help">iPhone은 홈 화면에 설치한 앱에서 알림을 허용하세요. 푸시 알림은 약 2분 간격으로 재전송합니다. 잠금 화면의 알림 소리는 iOS 알림·무음·집중 모드 설정을 따릅니다.</p>'+
     '<button class="secondary" type="button" data-alarm="push" '+(working||subscription||!pushKey||!canPush()?'disabled':'')+'>'+(subscription?"이 기기 알림 허용됨":draft.push_enabled?"이 기기에 알림 다시 연결":"이 기기 백그라운드 알림 허용")+'</button>'+
     (!pushKey||!canPush()?'<p class="help">이 환경은 백그라운드 푸시를 지원하지 않습니다.</p>':'')+'</section>')+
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
       notice(message)+'<div class="action-row">'+(isNative()?'<span class="help">문제를 완료하면 기기 알람을 중지합니다.</span>':'<button class="secondary" data-alarm="sound">'+(!audio||audio.state!=="running"?"알람 소리 켜기":"알람 소리 다시 재생")+'</button>')+
       '<button class="text-link" data-alarm="cancel" '+disabled()+'>비상 알람 중단</button></div></article>';
   }
   return h+nativePanel()+'<div class="alarm-toolbar"><button class="primary" data-alarm="add" '+(working||alarms.length>=20||draft?'disabled':'')+'>+ 알람 추가</button>'+
     (isNative()?'':'<button class="secondary" data-alarm="preview">'+(previewing?"테스트 중지":"알람음 테스트 (3초)")+'</button>')+'</div>'+
     (draft?setup():notice(message))+
     (!alarms.length&&!draft?'<div class="card empty">설정된 알람이 없어요.</div>':'')+
     alarms.map(alarmRow).join("")+
     (isNative()?'<p class="help">시스템 중지 버튼은 iOS가 제어합니다. 문제 풀기 버튼으로 미완료 학습 문제를 열 수 있습니다. 문제 채점에는 인터넷이 필요합니다.</p>':'<p class="help">웹 알람 소리는 앱이 열린 상태에서만 재생될 수 있습니다. 기상용으로는 iPhone 시스템 알람 앱을 사용하세요.</p>')
 }
 // On iOS 17+, playback uses the media audio session rather than the
 // default ambient Web Audio session (which respects the silent switch).
 // Claim it only while actually ringing, never during ordinary study.
 function claimPlayback(){
   if(previousSession)return;
   try{
     const session=navigator.audioSession;if(!session)return;
     const type=session.type;
     session.type="playback";
     previousSession={session,type};
   }catch{} // Other browsers keep their normal media behavior.
 }
 function restorePlayback(){
   const old=previousSession;previousSession=null;
   if(old)try{if(old.session.type==="playback")old.session.type=old.type}catch{}
 }
 async function unlockSound(){
   if(isNative())return false;
   try{
     const Audio=window.AudioContext||window.webkitAudioContext;
     if(!Audio)return false;
     if(current?.active||previewing)claimPlayback();
     if(!audio||audio.state==="closed")audio=new Audio();
     const context=audio;
     if(context.state!=="running")await context.resume();
     if(audio!==context||context.state!=="running")return false;
     if(current?.active||previewing)startSound();
     return true;
   }catch{return false}
 }
 function tone(context,when,from,to){
   const oscillator=context.createOscillator(),gain=context.createGain();
   // Three separated, harmonically rich sweeps. Bounded peak with a short
   // attack/release prevents digital clipping and startling clicks.
   oscillator.type="square";
   oscillator.frequency.setValueAtTime(from,when);
   oscillator.frequency.linearRampToValueAtTime(to,when+0.22);
   gain.gain.setValueAtTime(0.001,when);
   gain.gain.linearRampToValueAtTime(0.66,when+0.025);
   gain.gain.setValueAtTime(0.66,when+0.19);
   gain.gain.exponentialRampToValueAtTime(0.001,when+0.245);
   const entry={oscillator,gain};
   function cleanup(){liveTones.delete(entry);try{oscillator.disconnect();gain.disconnect()}catch{}}
   oscillator.onended=cleanup;
   oscillator.connect(gain);gain.connect(context.destination);liveTones.add(entry);
   try{oscillator.start(when);oscillator.stop(when+0.25)}catch{cleanup()}
 }
 function pulse(){
   if(!audio||audio.state!=="running")return;
   const t=audio.currentTime;
   try{
     tone(audio,t+0.005,850,1350);
     tone(audio,t+0.34,1350,850);
     tone(audio,t+0.675,850,1450);
   }catch{}
 }
 function startSound(){
   if(!audio||audio.state!=="running")return;
   claimPlayback();
   if(soundTimer!==null)return;
   pulse();soundTimer=setInterval(pulse,1050);
 }
 function stopSound(){
   if(soundTimer!==null){clearInterval(soundTimer);soundTimer=null}
   for(const {oscillator,gain} of liveTones){
     try{oscillator.stop(audio?.currentTime||0)}catch{}
     try{oscillator.disconnect();gain.disconnect()}catch{}
   }
   liveTones.clear();restorePlayback();
 }
 function cancelPreview(){
   if(previewTimer!==null){clearTimeout(previewTimer);previewTimer=null}
   previewing=false;
 }
 function finishPreview(){
   if(!previewing)return;
   collectDraft();cancelPreview();
   if(!current?.active)stopSound();
   if(!current?.active)draw();
 }
 async function preview(){
   if(current?.active)return;
   collectDraft();
   if(previewing){finishPreview();return}
   previewing=true;message="";
   // Bound the preview even if the browser delays or denies audio unlock.
   previewTimer=setTimeout(finishPreview,3000);
   const identity=account,timer=previewTimer;
   const unlocking=unlockSound();draw();
   const playable=await unlocking;
   if(account!==identity||!previewing||previewTimer!==timer)return;
   if(!playable){message="알람음을 재생하지 못했습니다. 화면을 연 상태에서 다시 눌러주세요.";finishPreview();return}
   draw();
 }
 async function replay(){
   if(!current?.active)return;
   const identity=account;
   const playable=await unlockSound();
   if(account!==identity||!current?.active)return;
   if(!playable){message="소리가 차단됐어요. 미디어 음량과 오디오 출력 기기를 확인하고 다시 눌러주세요.";draw()}
 }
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
     if(isNative())await syncNative(old&&!next?[old.alarm_id]:[]);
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
   if(!isNative()&&!subscription&&!draft.push_enabled&&!confirm("백그라운드 알림 없이 예약할까요? 앱에서 나가면 알람이 울리지 않을 수 있습니다."))return;
   void unlockSound();working=true;message="";
   const identity=account,d=draft,[hour,minute]=d.time.split(":").map(Number);
   try{
     if(isNative())await requireNativePermission();
     if(account!==identity)return;
     const body={hour,minute,label:d.label,weekdays:d.weekdays,subject:d.subject,question_count:d.question_count,timezone_name:d.timezone_name};
     if(subscription)body.subscription=subscription;
     const result=await api(d.id?"alarm/"+d.id:"alarm",{method:d.id?"PUT":"POST",body:JSON.stringify(body),timeoutMs:15000});
     if(account===identity){
       draft=null;update(result.alarm);loaded=true;
       if(isNative()){
         const state=await syncNative();
         if(account!==identity)return;
         message=state?.registered?.includes(result.alarm.alarm_id)||!result.alarm.enabled
           ?"알람을 저장했습니다.":"서버에는 저장했지만 iPhone 시스템 알람은 등록되지 않았습니다. 동기화 상태를 확인하세요.";
       }else message="알람을 저장했습니다.";
     }
   }catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw()}}
 }
 async function submit(answer){
   if(working||!current?.active)return;
   void unlockSound();working=true;message="";
   const identity=account,before=current;
   try{
     const result=await api("alarm/answer",{method:"POST",body:JSON.stringify({alarm_id:before.alarm_id,occurrence_id:before.occurrence_id,index:before.index,...answer}),timeoutMs:12000});
     if(account!==identity)return;
     update(result.alarm);
     if(result.alarm.phase==="transcribe"&&before.phase==="transcribe")message="정확한 철자, 띄어쓰기와 문장부호를 다시 확인하세요.";
     if(isNative())await syncNative(result.completed?[before.alarm_id]:[]);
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
     if(isNative()&&action==="toggle"&&!a.enabled)await requireNativePermission();
     if(account!==identity)return;
     const base="alarm/"+a.alarm_id;
     const result=await api(base+(action==="cancel"?"/skip":""),{method:action==="delete"?"DELETE":action==="cancel"?"POST":"PATCH",...(action==="toggle"?{body:JSON.stringify({enabled:!a.enabled})}:{})});
     if(account===identity){
       if(action==="delete"){alarms=alarms.filter(x=>x.alarm_id!==a.alarm_id);if(draft?.id===a.alarm_id)draft=null;sync();message="알람을 삭제했습니다."}
       else {update(result.alarm);message=action==="cancel"?"이번 알람을 중단했습니다.":result.alarm.enabled?"알람을 켰습니다.":"알람을 껐습니다."}
       if(isNative()){
         const state=await syncNative(action==="cancel"?[a.alarm_id]:[]);
         if(account!==identity)return;
         if(Object.keys(state?.errors||{}).length)message="서버 변경 완료. 기기 알람 동기화 상태를 확인하세요.";
       }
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
     case "native-authorize":void nativeAuthorize();break;
     case "sound":void replay();break;
     case "preview":void preview();break;
     case "cancel":void change("cancel",current);break;
     case "toggle":case "delete":void change(b.dataset.alarm,a);break;
   }
 });
 document.addEventListener("submit",e=>{
   if(route()!=="alarm"||!account)return;
   if(e.target.id==="alarmSetup"){e.preventDefault();void save()}
   if(e.target.id==="alarmTranscription"){e.preventDefault();void submit({transcription:$("alarmText").value})}
 });
 document.addEventListener("visibilitychange",()=>{
   if(document.visibilityState==="visible"){
     if(current?.active&&audio)void unlockSound();
     void refresh();
   }else if(previewing)finishPreview();
 });
 navigator.serviceWorker?.addEventListener("message",e=>{if(e.data?.type==="quiz-alarm"){void refresh();if(account)navigate("alarm")}});
 window.addEventListener("hashchange",()=>{if(route()!=="alarm"&&previewing)finishPreview()});
 setInterval(()=>{if(document.visibilityState==="visible")void refresh()},5000);
 return {page,refresh,reset,clearNative};
})();
