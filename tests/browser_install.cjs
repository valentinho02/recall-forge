/* No real account or API calls; exercise installation UI at phone widths. */
const {chromium}=require("playwright");
const http=require("http"), fs=require("fs"), path=require("path"), assert=require("assert");
const root=path.resolve(__dirname,"../web");
(async()=>{
 const server=http.createServer((req,res)=>{
  const url=new URL(req.url,"http://localhost");
  if(url.pathname.startsWith("/api/")){
   res.writeHead(401,{"Content-Type":"application/json"});
   res.end(JSON.stringify({detail:"로그인이 필요합니다."}));return;
  }
  const file=path.join(root,url.pathname==="/"?"index.html":url.pathname.slice(1));
  if(!fs.existsSync(file)||!fs.statSync(file).isFile()){res.writeHead(404);res.end();return}
  const mime=file.endsWith(".js")?"application/javascript":file.endsWith(".css")?"text/css":file.endsWith(".png")?"image/png":file.endsWith(".webmanifest")?"application/manifest+json":"text/html";
  res.writeHead(200,{"Content-Type":mime});res.end(fs.readFileSync(file));
 });
 await new Promise(r=>server.listen(0,"127.0.0.1",r));
 let browser;
 try{
  browser=await chromium.launch({headless:true,args:["--no-sandbox"],...(process.env.CHROME_EXECUTABLE?{executablePath:process.env.CHROME_EXECUTABLE}:{})});
  const base="http://127.0.0.1:"+server.address().port;
  const ios=await browser.newPage({viewport:{width:390,height:844},userAgent:"Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1",serviceWorkers:"block"});
  await ios.goto(base);await ios.locator("[data-install]").click();
  await ios.locator("#installDialog[open]").waitFor();
  assert((await ios.locator("#installInstructions").innerText()).includes("Safari"));
  await ios.locator("[data-install-close]").click();
  assert(!(await ios.locator("#installDialog").isVisible()));
  assert(await ios.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  const android=await browser.newPage({viewport:{width:360,height:780},userAgent:"Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 Chrome/125.0 Mobile Safari/537.36",serviceWorkers:"block"});
  await android.goto(base);
  await android.locator("[data-install]").click();
  assert((await android.locator("#installInstructions").innerText()).includes("Chrome"));
  await android.locator("[data-install-close]").click();
  await android.evaluate(()=>{
   const e=new Event("beforeinstallprompt",{cancelable:true});
   e.prompt=async()=>{window.prompted=true};
   e.userChoice=Promise.resolve({outcome:"accepted"});window.dispatchEvent(e);
  });
  await android.locator("[data-install]").click();
  assert(await android.evaluate(()=>window.prompted));
  await android.evaluate(()=>window.dispatchEvent(new Event("appinstalled")));
  assert(!(await android.locator("[data-install]").isVisible()));
  console.log("Mobile installation guide, native prompt and installed visibility passed.");
 } finally {if(browser)await browser.close();await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);process.exitCode=1});
