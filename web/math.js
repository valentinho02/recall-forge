/* RecallForge math presentation. Native MathML, no remote assets or eval.
 * Source strings are never changed. Unsupported/malformed notation stays text.
 * A deliberately small TeX subset covers the study corpus (frac/sqrt/vec/sum,
 * scripts, Greek letters), not arbitrary TeX macros or PDF reconstruction.
 */
"use strict";
(function(root){
const escape=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const tag=(name,body)=>"<"+name+">"+body+"</"+name+">";
const row=nodes=>tag("mrow",nodes.join(""));
const id=s=>tag("mi",escape(s));
const upright=s=>'<mi mathvariant="normal">'+escape(s)+'</mi>';
const num=s=>tag("mn",escape(s));
const op=s=>tag("mo",escape(s));
const words=new Set(["sin","cos","tan","cot","ln","log","exp","lim","max","min","sinh","cosh"]);
const units=new Set(["kg","km","cm","mm","nm","mol","Pa","Hz","kHz","MHz","mL","ml","kJ","eV","atm","rad"]);
const elements=new Set(("H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv Ts Og").split(" "));
const greek={alpha:"α",beta:"β",gamma:"γ",delta:"δ",epsilon:"ε",varepsilon:"ϵ",zeta:"ζ",eta:"η",theta:"θ",vartheta:"ϑ",iota:"ι",kappa:"κ",lambda:"λ",mu:"μ",nu:"ν",xi:"ξ",pi:"π",rho:"ρ",sigma:"σ",tau:"τ",upsilon:"υ",phi:"φ",varphi:"ϕ",chi:"χ",psi:"ψ",omega:"ω",Gamma:"Γ",Delta:"Δ",Theta:"Θ",Lambda:"Λ",Xi:"Ξ",Pi:"Π",Sigma:"Σ",Phi:"Φ",Psi:"Ψ",Omega:"Ω"};
const symbols={times:"×",cdot:"·",div:"÷",pm:"±",mp:"∓",le:"≤",leq:"≤",ge:"≥",geq:"≥",neq:"≠",approx:"≈",sim:"∼",propto:"∝",infty:"∞",rightarrow:"→",leftarrow:"←",Rightarrow:"⇒",leftrightarrow:"↔",sum:"∑",prod:"∏",int:"∫",partial:"∂",nabla:"∇",circ:"°"};
const operator=/^[=+−–\-×*·∙⋅÷/<>≤≥≠≈≒∝±∓→←⇌↔⇒∑∫∏∞°′″%:]/u;
const unicodeSup={"⁰":"0","¹":"1","²":"2","³":"3","⁴":"4","⁵":"5","⁶":"6","⁷":"7","⁸":"8","⁹":"9","⁺":"+","⁻":"−","⁼":"=","⁽":"(","⁾":")"};
const unicodeSub={"₀":"0","₁":"1","₂":"2","₃":"3","₄":"4","₅":"5","₆":"6","₇":"7","₈":"8","₉":"9","₊":"+","₋":"−","₌":"=","₍":"(","₎":")"};
const science=new Set(["물리","화학","생물","지구과학"]);
const own=(o,k)=>Object.prototype.hasOwnProperty.call(o,k);
const ws=(s,i)=>{while(i<s.length&&/\s/u.test(s[i]))i++;return i};
function chemParts(w){
 const parts=[];let i=0;
 while(i<w.length){
  const m=/^([A-Z][a-z]?)(\d*)/.exec(w.slice(i));
  if(!m||!elements.has(m[1]))return null;
  parts.push([m[1],m[2]]);i+=m[0].length;
 }
 return parts.length?parts:null;
}
function wordNodes(w,subject){
 if(words.has(w)||units.has(w))return [upright(w)];
 const chem=chemParts(w);
 // Plain chemical numbers are only interpreted for recognizable molecular
 // formulas in chemistry/biology/earth science. Never infer an ion's charge.
 if(subject!=="물리"&&chem&&((chem.length>1&&chem.some(x=>x[1]))||
     (chem.length===1&&chem[0][1]&&["H","N","O","F","Cl","Br","I"].includes(chem[0][0]))))
  return chem.map(([el,n])=>n?tag("msub",upright(el)+num(n)):upright(el));
 if(subject!=="물리"&&chem&&chem.length&&
     (subject==="화학"||subject==="생물"||subject==="지구과학"))return chem.map(([el])=>upright(el));
 if(/^[A-Za-z]{1,5}$/.test(w))return [...w].map(id);
 return [id(w)];
}
function parse(s,subject,blank=false){
 // Parsing is bounded, so untrusted model/answer strings cannot introduce
 // markup or cause unbounded recursive work.
 function term(i,depth,allowText=false){
  if(depth>20||i>=s.length)return null;
  const start=i;let nodes=[],strong=false,kind="atom",small=false;
  const c=s[i];
  if(blank&&s.startsWith("____",i)){return {nodes:['<mtext class="rf-math-blank">?</mtext>'],end:i+4,strong:true,kind:"atom",small:false,start};}
  if(c==="\\"){
   const m=/^\\([A-Za-z]+)/.exec(s.slice(i));
   if(!m)return null;
   const name=m[1];i+=m[0].length;strong=true;
   if(["frac","dfrac","tfrac","sqrt","vec","hat","bar","overline","text","mathrm"].includes(name)){
    let rootIndex=null;
    if(name==="sqrt"&&s[ws(s,i)]==="["){
     const b=group(ws(s,i),"[","]",depth+1);if(!b)return null;
     rootIndex=b.html;i=b.end;
    }
    const a=group(ws(s,i),"{","}",depth+1);if(!a)return null;i=a.end;
    if(["frac","dfrac","tfrac"].includes(name)){
     const b=group(ws(s,i),"{","}",depth+1);if(!b)return null;i=b.end;
     nodes=[tag("mfrac",a.html+b.html)];
    }else if(name==="sqrt")nodes=[rootIndex?tag("mroot",a.html+rootIndex):tag("msqrt",a.html)];
    else if(["vec","hat","bar","overline"].includes(name))nodes=[tag("mover",a.html+op(name==="vec"?"→":name==="hat"?"^":"¯"))];
    else nodes=[tag("mtext",escape(a.raw))];
   }else if(own(greek,name))nodes=[id(greek[name])];
   else if(own(symbols,name)){nodes=[op(symbols[name])];kind=["sum","prod","int","infty"].includes(name)?"atom":"op";}
   else if(words.has(name))nodes=[upright(name)];
   else return null;
  }else if(c==="("||c==="["){
   const g=group(i,c,c==="("?")":"]",depth+1,false);if(!g)return null;
   nodes=[row([op(c),g.html,op(c==="("?")":"]")])];i=g.end;strong=g.strong;
  }else {
   let m;
   if((m=/^\d+(?:\.\d+)?/.exec(s.slice(i)))){nodes=[num(m[0])];i+=m[0].length;}
   else if((m=/^[A-Za-z]+\d*/.exec(s.slice(i)))){
    const w=m[0];nodes=wordNodes(w,subject);i+=w.length;
    const chem=chemParts(w);
    const molecular=subject!=="물리"&&chem&&chem.some(x=>x[1])&&nodes.some(n=>n.startsWith("<msub>"));
    if(molecular&&/^[+−-](?:$|[\s),.;가-힣])/.test(s.slice(i)))return null;
    strong=!!molecular;
    small=words.has(w)||units.has(w)||/^[A-Za-z]{1,2}$/.test(w);
   }else if((m=/^[\u0370-\u03ff]/u.exec(s.slice(i)))){nodes=[id(m[0])];i++;small=true;}
   else if(allowText&&(m=/^[가-힣ㄱ-ㅎㅏ-ㅣ]+/.exec(s.slice(i)))){nodes=[tag("mtext",escape(m[0]))];i+=m[0].length;}
   else if(operator.test(c)){nodes=[op(c==="-"||c==="–"?"−":c)];i++;kind="op";}
   else return null;
  }
  let sub=null,sup=null;
  while(i<s.length){
   const c=s[i];
   if((c==="_"||c==="^")&&!s.startsWith("____",i)){
    const isSub=c==="_";
    if(isSub?sub!==null:sup!==null)return null;
    const at=ws(s,i+1);let a;
    if(s[at]==="{")a=group(at,"{","}",depth+1);
    else{
     const m=/^[A-Za-z0-9\u0370-\u03ff]/u.exec(s.slice(at));
     if(m)a={html:row([/\d/.test(m[0])?num(m[0]):id(m[0])]),end:at+1};
    }
    if(!a)return null;
    if(isSub)sub=a.html;else sup=a.html;i=a.end;strong=true;
   }else if(own(unicodeSub,c)||own(unicodeSup,c)){
    const isSub=own(unicodeSub,c),map=isSub?unicodeSub:unicodeSup;
    if(isSub?sub!==null:sup!==null)return null;
    let t="";while(i<s.length&&own(map,s[i]))t+=map[s[i++]];
    const inner=row([...t].map(ch=>/\d/.test(ch)?num(ch):op(ch)));
    if(isSub)sub=inner;else sup=inner;strong=true;
   }else break;
  }
  if(sub!==null||sup!==null){
   const base=nodes.pop();
   nodes.push(sub!==null&&sup!==null?tag("msubsup",base+sub+sup):sub!==null?tag("msub",base+sub):tag("msup",base+sup));
   kind="atom";
  }
  return {nodes,end:i,strong,kind,small,start};
 }
 function group(i,open,close,depth,allowText=true){
  if(depth>20||s[i]!==open)return null;
  const start=i++;let nodes=[],strong=false;
  while(i<s.length&&i-start<=900){
   i=ws(s,i);
   if(s[i]===close)return nodes.length?{html:row(nodes),end:i+1,strong,raw:s.slice(start+1,i)}:null;
   const t=term(i,depth+1,allowText);if(!t)return null;
   nodes.push(...t.nodes);strong||=t.strong;i=t.end;
  }
  return null;
 }
 function full(){
  let i=ws(s,0),nodes=[];
  while(i<s.length){
   const t=term(i,0,true);if(!t)return null;
   nodes.push(...t.nodes);i=ws(s,t.end);
  }
  return nodes.length?row(nodes):null;
 }
 function island(){
  let i=0,nodes=[],last=null,prev=null,strong=false,hasOperator=false,atoms=0;
  while(i<s.length&&i<900){
   const next=ws(s,i),gap=next!==i;
   const t=term(next,0);if(!t)break;
   // Whitespace can connect operators but not unrelated adjacent prose.
   if(gap&&prev&&prev.kind!=="op"&&t.kind!=="op")break;
   if(t.kind==="op"&&!prev&&!["+","-","−","∑","∫","∏"].includes(s[next]))break;
   if(t.kind==="op"&&s[next]===":"&&(!prev||!/^\d/.test(s)))break;
   if(t.kind==="op")hasOperator=true;else atoms++;
   nodes.push(...t.nodes);strong||=t.strong;i=t.end;prev=t;
   if(t.kind!=="op"||t.strong)last={end:i,html:row(nodes),strong:strong||(hasOperator&&atoms>=2),small:t.small&&atoms===1&&!hasOperator};
  }
  return last;
 }
 return {full,island};
}
function math(html,raw,block=false){
 return '<span class="rf-math'+(block?' rf-math-block':'')+'"><math xmlns="http://www.w3.org/1998/Math/MathML"'+(block?' display="block"':'')+' aria-label="'+escape(raw)+'">'+html+'</math></span>';
}
function render(value,subject="",blank=false){
 const s=String(value??"");
 // Scan each potential formula start. All plain segments and math identifiers
 // are HTML-escaped; no user-supplied markup is ever inserted.
 let out="",plain="",i=0;
 const flush=()=>{out+=escape(plain);plain=""};
 while(i<s.length){
  if(blank&&s.startsWith("____",i)){flush();out+='<span class="blank">?</span>';i+=4;continue;}
  let delim=null;
  if(s.startsWith("\\(",i))delim=["\\(","\\)",false];
  else if(s.startsWith("\\[",i))delim=["\\[","\\]",true];
  else if(s.startsWith("$$",i))delim=["$$","$$",true];
  else if(s[i]==="$")delim=["$","$",false];
  if(delim){
   const [open,close,block]=delim,end=s.indexOf(close,i+open.length);
   if(end!==-1&&end-i<=900){
    const raw=s.slice(i+open.length,end);
    const html=parse(raw,subject,blank).full();
    if(html){flush();out+=math(html,raw,block);i=end+close.length;continue;}
    // Preserve unsupported delimited expressions in their entirety.
    if(!raw.includes("____")){plain+=s.slice(i,end+close.length);i=end+close.length;continue;}
   }
  }
  if(science.has(subject)&&
     /[A-Za-z0-9\u0370-\u03ff\\(\[−\-]/u.test(s[i])&&
     (i===0||!/[A-Za-z0-9\u0370-\u03ff_\\]/u.test(s[i-1]))){
   const part=s.slice(i,i+900),m=parse(part,subject,blank).island();
   if(m&&(m.strong||(science.has(subject)&&m.small))&&
      !/^[_^\\]/.test(part.slice(m.end))&&
      !/[A-Za-z0-9\u0370-\u03ff]/u.test(part[m.end]||"")){
    flush();out+=math(m.html,part.slice(0,m.end));i+=m.end;continue;
   }
  }
  plain+=s[i++];
 }
 flush();return out;
}
const api={render};
if(typeof module!=="undefined"&&module.exports)module.exports=api;
else root.RecallMath=api;
})(typeof globalThis!=="undefined"?globalThis:this);
