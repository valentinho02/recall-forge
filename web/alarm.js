"use strict";
// Quiz alarms are independent of FSRS and the paid LLM. Account state is
// authoritative; the SW only displays a generic reminder, never study text.
globalThis.RecallAlarm=(()=>{
 let current=null,pushKey=null,subscription=null,loaded=false,working=false,refreshing=false,
   message="",draft=null,audio=null,soundTimer=null,owner=null;
 const blankQuestion=()=>({prompt:"",options:["","","",""],answer_index:0});
 const pad=n=>String(n).padStart(2,"0");
 function localDateTime(date){return date.getFullYear()+"-"+pad(date.getMonth()+1)+"-"+pad(date.getDate())+"T"+pad(date.getHours())+":"+pad(date.getMinutes())}
 function newDraft(){return {time:localDateTime(new Date(Date.now()+5*60000)),questions:[blankQuestion()]}}
 function reset(){
   stopSound();if(audio){audio.close().catch(()=>{});audio=null}current=null;pushKey=null;subscription=null;draft=null;loaded=false;working=false;refreshing=false;message="";owner=null;
 }
 function canPush(){return !!(window.isSecureContext&&"Notification" in window&&"serviceWorker" in navigator&&"PushManager" in window)}
 function pending(){return current&&!["completed","cancelled"].includes(current.phase)}
 function sameActive(a,b){return a?.alarm_id===b?.alarm_id&&a?.phase===b?.phase&&a?.index===b?.index&&a?.active===b?.active}
 function draw(){if(account&&route()==="alarm")render()}
 function collectDraft(){
   const form=$("alarmSetup");if(!form)return;
   const data=new FormData(form);
   draft.time=String(data.get("alarmTime")||"");
   draft.questions=draft.questions.map((q,i)=>({prompt:String(data.get("prompt"+i)||""),
     options:[0,1,2,3].map(j=>String(data.get("option"+i+"-"+j)||"")),
     answer_index:Number(data.get("correct"+i)??0)}));
 }
 function questionForm(q,i){
   return '<fieldset class="alarm-question"><legend>문제 '+(i+1)+'</legend>'+
     '<label class="answer-label" for="alarmPrompt'+i+'">질문</label><input class="field" id="alarmPrompt'+i+'" name="prompt'+i+'" value="'+esc(q.prompt)+'" required maxlength="400" placeholder="예: 특허법 제2조의 핵심 키워드는?">'+
     '<p class="help">보기와 정답을 지정하세요.</p>'+q.options.map((v,j)=>
       '<div class="alarm-option-row"><label class="alarm-radio"><input type="radio" name="correct'+i+'" value="'+j+'" '+(q.answer_index===j?'checked':'')+' aria-label="'+(j+1)+'번을 정답으로 지정"> '+(j+1)+'번</label><input class="field" name="option'+i+'-'+j+'" aria-label="'+(j+1)+'번 보기" maxlength="300" required value="'+esc(v)+'" placeholder="'+(j+1)+'번 보기"></div>').join("")+
     (draft.questions.length>1?'<button type="button" class="text-link" data-alarm-remove="'+i+'">이 문제 삭제</button>':'')+'</fieldset>'
 }
 function page(){
   let h=header("문제 알람");
   if(!loaded)return h+'<div class="card">'+notice(message||"알람을 불러오는 중…")+'<button class="secondary" data-alarm="refresh">다시 조회</button></div>';
   if(pending()&&current.active){
      const transcribe=current.phase==="transcribe",q=current.question;
      return h+'<article class="card alarm-card ringing" aria-live="polite"><div class="card-header"><h2>알람이 울리고 있어요</h2><span class="pill">'+(current.index+1)+' / '+current.total+'</span></div>'+
        '<h3 class="question">'+esc(q.prompt)+'</h3>'+
        (transcribe?'<div class="feedback incorrect"><strong>오답입니다. 정확하게 받아쓰세요.</strong><p class="alarm-reference">'+esc(current.correct_text)+'</p><p class="help">대소문자, 띄어쓰기, 문장부호까지 동일해야 완료돼요.</p></div>'+
         '<form id="alarmTranscription"><label class="answer-label" for="alarmText">정답 받아쓰기</label><input class="field" id="alarmText" name="text" required maxlength="300" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" '+(working?'disabled':'')+'><button class="primary alarm-wide" type="submit" '+(working?'disabled':'')+'>확인</button></form>':
         '<div class="alarm-choices">'+q.options.map((v,i)=>'<button class="secondary alarm-choice" data-alarm-choice="'+i+'" '+(working?'disabled':'')+'><span>'+String.fromCharCode(65+i)+'.</span> '+esc(v)+'</button>').join("")+'</div>')+
        notice(message)+'<div class="action-row">'+(!audio||audio.state!=="running"?'<button class="secondary" data-alarm="sound">알람 소리 켜기</button>':'<span class="help">문제를 완료하면 소리가 멈춰요.</span>')+
        '<button class="text-link" data-alarm="cancel">비상 알람 취소</button></div></article>';
   }
   if(pending()){
      return h+'<article class="card alarm-card"><div class="card-header"><h2>예약 완료</h2><span class="pill">'+current.total+'문제</span></div><p class="alarm-time">'+esc(new Date(current.due_at).toLocaleString("ko-KR"))+'</p>'+
      '<p class="help">'+(current.push_enabled?"백그라운드 푸시 알림이 설정되었습니다. OS 알림·집중 모드 설정에 따라 전달 여부가 달라질 수 있어요.":"앱이 열린 동안만 알람을 확인할 수 있어요. 앱을 종료하거나 화면을 잠그면 알림이 울리지 않을 수 있습니다.")+'</p>'+
      '<div class="action-row"><button class="secondary" data-alarm="sound">소리 준비</button><button class="secondary" data-alarm="cancel">예약 취소</button></div>'+notice(message)+'</article>';
   }
   draft ||= newDraft();
   return h+(current?.phase==="completed"?'<div class="notice alarm-done" role="status">모든 문제를 완료했어요. 알람이 종료됐습니다.</div>':'')+
    '<article class="card alarm-card"><h2>새 알람 만들기</h2><p class="help">지정 시간에 객관식 문제를 풀어요. 오답이면 정확한 받아쓰기를 완료해야 종료됩니다.</p>'+
    '<form id="alarmSetup"><label class="answer-label" for="alarmTime">알람 날짜 · 시간</label><input class="field" type="datetime-local" id="alarmTime" name="alarmTime" required value="'+esc(draft.time)+'" min="'+esc(localDateTime(new Date()))+'">'+
    '<section class="alarm-push"><h3>휴대폰 알림</h3><p class="help">iPhone은 iOS 16.4 이상에서 홈 화면에 설치한 앱으로 알림을 허용하세요. Android는 Chrome 또는 설치 앱의 알림을 허용하세요. 푸시는 2분 간격으로 재알림하며 최대 24시간 동안 전송을 시도합니다. OS 설정에 따라 전달·소리는 보장되지 않아요.</p>'+
    '<button class="secondary" type="button" data-alarm="push" '+(working||subscription||!pushKey||!canPush()?'disabled':'')+'>'+(subscription?"이 기기 알림 허용됨":"이 기기 백그라운드 알림 허용")+'</button>'+
    (!pushKey||!canPush()?'<p class="help">이 환경은 백그라운드 푸시를 지원하지 않습니다.</p>':'')+'</section>'+
    draft.questions.map(questionForm).join("")+
    '<div class="action-row"><button class="secondary" type="button" data-alarm="add" '+(working||draft.questions.length>=10?'disabled':'')+'>+ 문제 추가</button><button class="primary" type="submit" '+(working?'disabled':'')+'>알람 예약</button></div>'+notice(message)+'</form></article>'+
    '<p class="help">아침 기상 등 반드시 울려야 하는 알람에는 휴대폰 기본 알람도 함께 사용하세요.</p>';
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
     oscillator.type="sine";oscillator.frequency.value=760;
     const t=audio.currentTime;gain.gain.setValueAtTime(0.001,t);gain.gain.exponentialRampToValueAtTime(0.16,t+0.025);
     gain.gain.exponentialRampToValueAtTime(0.001,t+0.30);
     oscillator.connect(gain);gain.connect(audio.destination);oscillator.start(t);oscillator.stop(t+0.31);
     oscillator.onended=()=>{oscillator.disconnect();gain.disconnect()};
   }catch{}
 }
 function startSound(){if(soundTimer!==null)return;pulse();soundTimer=setInterval(pulse,1050)}
 function stopSound(){if(soundTimer!==null){clearInterval(soundTimer);soundTimer=null}}
 function closeNotifications(){
   navigator.serviceWorker?.getRegistration().then(async reg=>{
     for(const n of await reg?.getNotifications({tag:"recallforge-quiz-alarm"})||[])n.close();
   }).catch(()=>{});
 }
 async function refresh(force=false){
   // Only request background state for the current signed-in account.
   if(!account||(!account.study_session_supported&&route()!=="alarm")||refreshing||working)return;
   if(owner!==account){reset();owner=account}
   const identity=account;
   refreshing=true;
   try{
     const data=await api("alarm",{timeoutMs:7000});
     if(account!==identity||working)return;
     const old=current;current=data.alarm;pushKey=data.push_key;const wasLoaded=loaded;loaded=true;
     if(current?.active){
       startSound();
       if(!busy&&route()!=="alarm"){navigate("alarm");return}
     }else stopSound();
     // Polling must not erase setup text or a user's in-progress transcription.
     if(route()==="alarm"&&(!wasLoaded||!sameActive(old,current)||force)){
       collectDraft();draw();
     }
   }catch(e){
     if(account===identity&&route()==="alarm"&&!loaded){message=e.message;draw()}
   }finally{refreshing=false}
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
 async function create(){
   if(working)return;collectDraft();
   const due=new Date(draft.time);
   if(!Number.isFinite(due.getTime())||due.getTime()<=Date.now()){message="미래 시간을 선택하세요.";draw();return}
   if(!subscription&&!confirm("백그라운드 알림 없이 예약할까요? 앱에서 나가면 알람이 울리지 않을 수 있습니다."))return;
   unlockSound();working=true;message="";
   const identity=account;
   try{
     const result=await api("alarm",{method:"PUT",body:JSON.stringify({due_at:due.toISOString(),
        questions:draft.questions,subscription}),timeoutMs:15000});
     if(account===identity){current=result.alarm;draft=null;message="알람을 예약했습니다.";loaded=true}
   }catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw()}}
 }
 async function submit(answer){
   if(working||!current?.active)return;
   unlockSound();working=true;message="";
   const identity=account,before=current;
   try{
     const result=await api("alarm/answer",{method:"POST",body:JSON.stringify({alarm_id:before.alarm_id,index:before.index,...answer}),timeoutMs:12000});
     if(account!==identity)return;
     current=result.alarm;
     if(current.phase==="transcribe"&&before.phase==="transcribe"){
       message="정확한 철자, 띄어쓰기와 문장부호를 다시 확인하세요.";
     }
     if(!current.active){stopSound();closeNotifications()}
   }catch(e){if(account===identity){message=e.message;}}
   finally{if(account===identity){working=false;draw();if(current?.phase==="transcribe")$("alarmText")?.focus()}}
 }
 async function cancel(){
   if(working||!pending()||!confirm("알람 풀기를 중단하고 알람을 취소할까요?"))return;
   working=true;const identity=account;
   try{
     const result=await api("alarm/"+current.alarm_id,{method:"DELETE"});
     if(account===identity){current=result.alarm;stopSound();closeNotifications();message="알람을 취소했습니다.";draft=null}
   }catch(e){if(account===identity)message=e.message}
   finally{if(account===identity){working=false;draw()}}
 }
 document.addEventListener("click",e=>{
   const b=e.target.closest("button");if(!b||b.disabled||!account||route()!=="alarm")return;
   if(b.hasAttribute("data-alarm-choice")){void submit({choice:Number(b.dataset.alarmChoice)});return}
   if(b.hasAttribute("data-alarm-remove")){collectDraft();draft.questions.splice(Number(b.dataset.alarmRemove),1);draw();return}
   switch(b.dataset.alarm){
     case "refresh":void refresh(true);break;
     case "add":collectDraft();if(draft.questions.length<10)draft.questions.push(blankQuestion());draw();break;
     case "push":void enablePush();break;
     case "sound":unlockSound();if(current?.active)startSound();message="알람 소리가 준비되었습니다.";draw();break;
     case "cancel":void cancel();break;
   }
 });
 document.addEventListener("submit",e=>{
   if(route()!=="alarm"||!account)return;
   if(e.target.id==="alarmSetup"){e.preventDefault();void create()}
   if(e.target.id==="alarmTranscription"){e.preventDefault();void submit({transcription:$("alarmText").value})}
 });
 document.addEventListener("visibilitychange",()=>{if(document.visibilityState==="visible")void refresh()});
 navigator.serviceWorker?.addEventListener("message",e=>{if(e.data?.type==="quiz-alarm"){void refresh();if(account)navigate("alarm")}});
 // Service workers cannot keep an audio loop alive; this checks server state
 // when the page is open and also catches up after a background suspension.
 setInterval(()=>{if(document.visibilityState==="visible")void refresh()},5000);
 return {page,refresh,reset};
})();
