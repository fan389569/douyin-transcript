"use strict";
const $ = id => document.getElementById(id);
const statusName = {queued:"排队中",processing:"正在准备音频",needs_media:"待补传",awaiting_asr:"待接入转写",ready:"已有逐字稿"};
let page="", profile=false, cards=[], listing=[], item=null, config={}, dirty=false, changes=0;
let navVersion=0, listVersion=0, saveTimer, noticeTimer, saveQueue=Promise.resolve();
const selected=new Set(), picked=new Set();

function el(tag,text,cls) {
  const node=document.createElement(tag);
  if(text!==undefined) node.textContent=text;
  if(cls) node.className=cls;
  return node;
}
function notify(message) {
  $("notice").textContent=message; $("notice").hidden=false; clearTimeout(noticeTimer);
  noticeTimer=setTimeout(()=>{$("notice").hidden=true;},5000);
}
function action(button,fn) {
  button.onclick=async()=>{
    button.disabled=true;
    try {await fn();} catch(e) {notify(e.message);} finally {button.disabled=false;}
  };
  return button;
}
function button(label,fn){return action(el("button",label),fn);}
async function api(url,method="GET",body=null,binary=false) {
  const options={method};
  if(body!==null) {
    options.headers={"Content-Type":binary?"application/octet-stream":"application/json"};
    options.body=binary?body:JSON.stringify(body);
  }
  const r=await fetch(url,options);
  if(!r.ok) {
    const data=await r.json().catch(()=>({}));
    throw Error(typeof data.detail==="string"?data.detail:"请求未完成（HTTP "+r.status+"）。");
  }
  return r.headers.get("content-type").includes("json") ? r.json() : r.text();
}
function mode(toProfile){
  profile=toProfile;
  $("video-mode").setAttribute("aria-pressed",!profile); $("profile-mode").setAttribute("aria-pressed",profile);
  $("submit").textContent=profile?"预览公开作品":"加入资料库";
  $("source-label").textContent=profile?"博主主页分享链接":"分享文案或作品链接";
  $("hint").textContent=profile?"仅列出公开页面可读取的作品":"重复作品会自动合并";
  $("preview").hidden=true;
}
$("video-mode").onclick=()=>mode(false); $("profile-mode").onclick=()=>mode(true);
async function ingest(text,works=[]) {
  const rows=await api("/api/import","POST",{text,works});
  const added=rows.filter(r=>r.new).length;
  notify("新增 "+added+" 条，已有 "+(rows.length-added)+" 条。");
  $("source").value=""; $("preview").hidden=true; location.hash="library";
}
function candidates(){
  const box=$("candidates");box.replaceChildren();
  const q=$("filter").value.toLowerCase();
  for(const c of cards.filter(c=>c.title.toLowerCase().includes(q))){
    const label=el("label"),check=el("input");check.type="checkbox";check.checked=picked.has(c.url);
    check.onchange=()=>check.checked?picked.add(c.url):picked.delete(c.url);
    label.append(check,document.createTextNode(c.title+(c.verified_author?"":" · 作者待核对")));box.append(label);
  }
  if(!box.children.length)box.append(el("p",cards.length?"没有匹配的标题。":"公开页面未返回作品，可改用批量粘贴。"));
}
$("filter").oninput=candidates;
action($("submit"),async()=>{
  const text=$("source").value.trim();if(!text)throw Error("请先粘贴分享文案。");
  if(!profile)return ingest(text);
  $("preview").hidden=true; cards=await api("/api/profile","POST",{text});
  picked.clear();$("filter").value="";candidates();$("preview").hidden=false;
});
action($("add-picks"),()=>{
  if(!picked.size)throw Error("请先勾选作品。");
  return ingest([...picked].join("\n"),cards.filter(c=>picked.has(c.url)));
});
function syncSelection(){
  const choices=listing.filter(r=>r.has_text);
  $("all").checked=choices.length>0 && choices.every(r=>selected.has(r.id));
  $("copy").disabled=$("download").disabled=!selected.size;
}
function drawList(){
  const library=page==="library",box=$(library?"records":"recent");box.replaceChildren();
  for(const r of library?listing:listing.slice(0,5)){
    const row=el("div",undefined,"row"),desc=el("div",undefined,"grow");
    if(library){
      const c=el("input");c.type="checkbox";c.checked=selected.has(r.id);c.disabled=!r.has_text;
      c.setAttribute("aria-label","选取 "+r.title);
      c.onchange=()=>{if(c.checked)selected.add(r.id);else selected.delete(r.id);syncSelection();};row.append(c);
    }
    const a=el("a",r.title);a.href="#note/"+r.id;
    desc.append(a,el("div",[r.author,r.created.slice(0,10)].filter(Boolean).join(" · "),"meta"));
    row.append(desc,el("span",statusName[r.state],"badge"));box.append(row);
  }
  if(!box.children.length)box.append(el("div",library && $("search").value?"没有匹配的稿件。":"还没有作品。粘贴分享链接后，可以在这里查看进度。","empty"));
  if(library)syncSelection();
}
async function refreshList(){
  const v=++listVersion,dest=page;
  const rows=await api("/api/items?q="+encodeURIComponent(page==="library"?$("search").value:""));
  if(v===listVersion && dest===page){listing=rows;drawList();}
}
$("search").oninput=()=>refreshList().catch(e=>notify(e.message));
$("all").onchange=()=>{
  for(const r of listing.filter(r=>r.has_text)){
    if($("all").checked)selected.add(r.id);else selected.delete(r.id);
  }
  drawList();
};
async function exportNotes(ids,copy,raw=false){
  const text=await api("/api/export","POST",{ids,raw});
  if(copy){
    if(!navigator.clipboard)throw Error("当前环境没有剪贴板权限，可使用 Markdown 导出。");
    await navigator.clipboard.writeText(text);notify("全文已复制。");return;
  }
  const url=URL.createObjectURL(new Blob([text],{type:"text/markdown;charset=utf-8"}));
  const a=el("a");a.href=url;a.download=ids.length===1?"逐字稿-"+ids[0].slice(0,8)+(raw?"-原稿":"")+".md":"逐字稿合集.md";
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),30000);
}
action($("copy"),()=>exportNotes([...selected],true));action($("download"),()=>exportNotes([...selected],false));
function field(box,label,id,value,type="text"){
  const f=el(type==="textarea"?"textarea":"input");if(type!=="textarea")f.type=type;
  if(type==="textarea")f.rows=4;
  f.id=id;f.value=value;const l=el("label",label);l.htmlFor=id;box.append(l,f);return f;
}
function metadata(box,n){return [field(box,"标题","title",n.title),field(box,"博主","author",n.author)];}
function renderImport(box,n){
  const d=el("details",undefined,"panel");d.append(el("summary","导入已有字幕或文字原稿"));
  const [title,author]=metadata(d,n),text=field(d,"原文（TXT、SRT 或 WebVTT）","original","","textarea");
  const file=el("input");file.type="file";file.accept=".txt,.srt,.vtt";file.setAttribute("aria-label","选择字幕文件");
  file.onchange=async()=>{if(file.files[0]){if(file.files[0].size>1700000){notify("字幕文件过大。");return;}text.value=await file.files[0].text();}};
  d.append(file,button("保存原稿",async()=>{
    const updated=await api("/api/items/"+n.id+"/transcript","POST",{revision:n.revision,title:title.value,author:author.value,text:text.value});
    if(item?.id===n.id)renderDetail(updated);notify("原稿和 Markdown 已保存。");
  }));box.append(d);
}
function renderDetail(n){
  item=n;
  const box=$("work"),heading=el("h1",n.title);heading.id="heading";
  const source=el("a","打开抖音作品");source.href=n.url;source.target="_blank";source.rel="noopener noreferrer";
  box.replaceChildren(heading,el("p",[n.author,n.published].filter(Boolean).join(" · "),"meta"),source);
  const panel=el("div",undefined,"panel");box.append(panel);panel.append(el("span",statusName[n.state],"badge"));
  if(n.message)panel.append(el("p",n.message));
  if(n.has_audio){
    const audio=el("audio");audio.controls=true;audio.id="player";audio.preload="metadata";
    audio.src="/api/items/"+n.id+"/audio";panel.append(audio);
  }
  if(n.state==="awaiting_asr")panel.append(el("p","音频已保存。可以先导入已有字幕，或等云端转写接入后继续。","meta"));
  if(n.state==="needs_media"){
    panel.append(el("p","从相册或文件补传，同一条作品可继续处理。最大 200 MB、2 小时。"));
    const file=el("input");file.type="file";file.accept="audio/*,video/*,.mp4,.mov,.m4a,.wav";file.setAttribute("aria-label","选择音视频");
    const controls=el("div",undefined,"buttons");panel.append(file,controls);
    controls.append(button("补传音视频",async()=>{
      const f=file.files[0];if(!f||f.size>200*1024*1024)throw Error("请选择 200 MB 以内的音视频。");
      await api("/api/items/"+n.id+"/media","PUT",f,true);await reload();
    }),button("重试获取",async()=>{await api("/api/items/"+n.id+"/retry","POST");await reload();}));
  }
  if(n.segments.length)renderEditor(box,n);else if(["needs_media","awaiting_asr"].includes(n.state))renderImport(box,n);
}
function renderEditor(box,n){
  const panel=el("div",undefined,"panel");box.append(panel);panel.append(el("h2","校对稿"));
  for(const input of metadata(panel,n))input.oninput=markDirty;
  const controls=el("div",undefined,"buttons"),msg=el("small","已保存");msg.id="save-status";panel.append(controls,msg);
  controls.append(button("保存修改",flush),button("导出原稿",()=>exportNotes([n.id],false,true)),
    button("导出校对稿",async()=>{await flush();await exportNotes([n.id],false);}));
  if(config.review)controls.append(button("AI 校对建议",async()=>{
    await flush();const r=await api("/api/items/"+n.id+"/suggest","POST");
    if(dirty||item?.id!==n.id||item.revision!==r.revision)throw Error("稿件已更新，请重新生成建议。");
    document.querySelectorAll(".suggestion").forEach(x=>x.remove());
    for(const s of r.suggestions){
      const x=el("div",undefined,"suggestion");x.append(el("p",s.reason),el("p",s.text),button("采用并标为待核对",()=>{
        $("seg-"+s.index).value=s.text;$("flag-"+s.index).checked=true;markDirty();x.remove();
      }));$("seg-"+s.index).after(x);
    }notify("收到 "+r.suggestions.length+" 条建议。");
  }));
  else panel.append(el("p","AI 校对尚未连接，可手动校对并标记存疑段落。","meta"));
  n.segments.forEach((r,i)=>{
    const article=el("article");box.append(article);
    if(r.start!==null){
      const label=[Math.floor(r.start/60),Math.floor(r.start%60)].map(s=>String(s).padStart(2,"0")).join(":");
      article.append(n.has_audio?button(label,()=>{const a=$("player");a.currentTime=r.start;return a.play();}):el("small",label));
    }
    const raw=el("details");raw.append(el("summary","查看原句"),el("p",r.raw,"original"));
    const edit=el("textarea",undefined,"edit");edit.rows=2;edit.value=r.text;edit.id="seg-"+i;edit.oninput=markDirty;
    edit.setAttribute("aria-label","第 "+(i+1)+" 段校对稿");
    const label=el("label",undefined,"flag"),flag=el("input");flag.type="checkbox";flag.id="flag-"+i;
    flag.checked=r.flag;flag.onchange=markDirty;label.append(flag,document.createTextNode("待核对"));
    article.append(raw,edit,label);
  });
}
function markDirty(){
  changes++;dirty=true;$("save-status").textContent="等待保存…";clearTimeout(saveTimer);
  saveTimer=setTimeout(()=>flush().catch(e=>notify(e.message)),650);
}
function flush(){
  clearTimeout(saveTimer);
  saveQueue=saveQueue.catch(()=>{}).then(async()=>{
    if(!dirty||!item)return;
    const n=item,version=changes;
    const data={revision:n.revision,title:$("title").value,author:$("author").value,
      segments:n.segments.map((r,i)=>({text:$("seg-"+i).value,flag:$("flag-"+i).checked}))};
    try{
      const result=await api("/api/items/"+n.id+"/correction","PUT",data);
      if(item?.id===n.id){item=result;dirty=version!==changes;if(!dirty){$("save-status").textContent="已自动保存";$("heading").textContent=result.title;}}
    }catch(e){$("save-status").textContent="未保存 · "+e.message;throw e;}
  });return saveQueue;
}
async function reload(){
  const v=navVersion,id=location.hash.slice(6);const n=await api("/api/items/"+encodeURIComponent(id));
  if(v===navVersion&&page==="detail")renderDetail(n);
}
async function route(){
  try{await flush();}catch(e){notify(e.message);if(item)history.replaceState(null,"","#note/"+item.id);return;}
  navVersion++;item=null;page=location.hash.startsWith("#note/")?"detail":location.hash==="#library"?"library":"import";
  for(const p of ["import","library","detail"])$(p).hidden=p!==page;
  for(const a of document.querySelectorAll("nav a"))a.setAttribute("aria-current",a.hash===(page==="import"?"#import":"#library")?"page":"false");
  if(page==="detail"){$("work").replaceChildren();await reload();}else await refreshList();
  window.scrollTo(0,0);
}
window.addEventListener("hashchange",()=>route().catch(e=>notify(e.message)));
window.addEventListener("beforeunload",e=>{if(dirty){e.preventDefault();e.returnValue="";}});
document.addEventListener("visibilitychange",()=>{if(document.hidden&&dirty)flush().catch(e=>notify(e.message));});
setInterval(async()=>{
  if(document.hidden)return;
  try{
    if(page==="detail"&&item&&["queued","processing"].includes(item.state))await reload();
    else if(page!=="detail"&&listing.some(r=>["queued","processing"].includes(r.state)))await refreshList();
  }catch(e){notify(e.message);}
},2500);
api("/api/status").then(r=>{config=r;}).finally(()=>route()).catch(e=>notify(e.message));
