const assert=require("node:assert/strict");
const {render}=require("../web/math.js");
const terminal=String.raw`속력 v, 저항력 kv (k:상수), 알짜힘 mg - kv = ma, 그때의 속도가 ____가 된다 (mg-
kv_{t}=0)`;
let html=render(terminal,"물리",true);
assert(html.includes('<msub><mi>v</mi><mrow><mi>t</mi></mrow></msub>'));
assert(html.includes('<mo>−</mo>'));
assert(html.includes('<span class="blank">?</span>'));
assert(html.includes('aria-label="mg - kv = ma"'));
html=render(String.raw`v = v_{t}(1−e^{−\frac{k}{m}t}) · \sqrt{x^{2}} · \vec{F}`,"물리");
for(const t of ["msub","msup","mfrac","msqrt","mover"])assert(html.includes("<"+t+">"),t);
assert(render(String.raw`v_{상대} = v_{물체} − v_{관찰자}`,"물리").includes("<mtext>상대</mtext>"));
assert(render(String.raw`\frac{질량}{부피}`,"지구과학").includes("<mtext>부피</mtext>"));
assert(render(String.raw`\sqrt[3]{x}`,"물리").includes("<mroot>"));
assert(render(String.raw`\sum_{i=1}^{n}`,"물리").includes("<msubsup>"));
assert(render(String.raw`\(a^{2}+b^{2}=c^{2}\)`,"민법").includes("<msup>"));
assert(render(String.raw`\[\frac{1}{2}\]`,"물리").includes('display="block"'));
html=render(String.raw`H2O, CO_{2}, Ca^{2+}, O₂, H2+`,"화학");
assert(html.includes('<msub><mi mathvariant="normal">H</mi><mn>2</mn></msub>'));
assert(html.includes('<msup><mi mathvariant="normal">Ca</mi>'));
assert(html.includes("H2+")); // ambiguous bare charge remains visible
assert(render(String.raw`v_{____}`,"물리",true).includes('<msub><mi>v</mi><mrow><mtext class="rf-math-blank">?</mtext>'));
assert.equal(render("민법 제174조 최고 후 6개월 내 ____","민법",true),'민법 제174조 최고 후 6개월 내 <span class="blank">?</span>');
assert.equal(render(String.raw`\(\unknown{x}\)`,"물리"),String.raw`\(\unknown{x}\)`);
assert(!render(String.raw`v_{t`,"물리").includes("<msub>"));
assert(!render("5 < 6 <img src=x onerror=alert(1)>","물리").includes("<img"));
assert(!render(String.raw`\text{<script>alert(1)</script>}`,"물리").includes("<script>"));
console.log("MathML unit checks: scripts, nested fractions, roots, vectors, chemistry, blanks, safe fallbacks and escaping OK");
