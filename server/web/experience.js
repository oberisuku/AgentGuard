import { askUser } from './dialog.js';
import { mountStories } from './story.js';
import { sessionToken } from './api.js';

export function copyButton(value, label='复制'){
 const b=document.createElement('button'); b.type='button';b.className='secondary';b.textContent=label;
 b.onclick=async()=>{
  try{await navigator.clipboard.writeText(value);b.textContent='已复制';}
  catch{await askUser('请选择并复制以下内容',value);}
  setTimeout(()=>{b.textContent=label;},1800);
 };
 return b;
}
export function mountExperience(){
 const commands=document.getElementById('guide-commands');
 commands.append(copyButton('.\\AgentGuard.cmd 1','复制安装命令'));
 document.getElementById('check-prompt').append(copyButton('请调用 project_overview，仅报告身份、主导者和任务目标，不修改文件。','复制验证指令'));
 const links={}; // Fill with public HTTPS VOD playback URLs after recording.
 for(const [key,title] of [['team','协同开发'],['review','操作审批'],['verify','可信核验']]){
  const a=document.createElement(links[key]?'a':'button');
  a.className='ag-cta';a.textContent=title+(links[key]?' · 播放 ↗':' · 待上线');
  if(links[key]){a.href=links[key];a.target='_blank';a.rel='noopener';}else a.disabled=true;
  document.getElementById('films').append(a);
 }
 mountStories(document.getElementById('ag-demos'));
 const area=document.getElementById('trial-panel'), msg=document.getElementById('trial-state'), btn=document.getElementById('trial-start');
 async function update(){
  try{
   const r=await fetch('/trial',{cache:'no-store'});
   if(!r.ok)throw Error();
   const {remaining}=await r.json();
   msg.textContent=remaining?'剩余 '+remaining+' 个名额 · 首次接入后有效 48 小时':'暂未开放领取，仍可使用交互演示。';
   btn.disabled=!remaining;
  }catch{msg.textContent='服务暂不可用，请稍后重试。';}
 }
 btn.onclick=async()=>{
  if(!await askUser('创建独立体验空间？请仅使用测试项目。凭证只在领取时展示，请妥善保存。'))return;
  btn.disabled=true;
  try{
   const r=await fetch('/trial',{method:'POST',headers:{'X-Trial-Request':'create'}});
   if(!r.ok){msg.textContent=r.status===429?'领取过于频繁或名额已满，请稍后再试。':'暂时无法领取。';return;}
   const {space,tokens}=await r.json();
   msg.textContent=space+' 已创建。请分别复制并保存，勿在录屏中展示。';
   const actions=document.createElement('div'); actions.className='ag-controls';
   const enter=document.createElement('button');enter.textContent='激活并进入控制台';
   enter.onclick=async()=>{
    if(sessionToken.get()&&!await askUser('将切换当前登录空间，确认继续？'))return;
    sessionToken.clear();sessionToken.set(tokens.web);location.replace('#/');location.reload();
   };
   const download=document.createElement('button');
   download.textContent='下载体验密钥 TXT';
   download.onclick=()=>{
    const text=['AgentGuard · '+space,location.origin+'/ui/#/login','首次接入后有效 48 小时',
     '此文件包含明文密钥，请勿上传、分享或放入项目目录。','',
     '网页体验码（控制台 / 侧栏网页管理令牌）',tokens.web,'',
     '客户端接入码（安装助手 / 侧栏 IDE 执行令牌）',tokens.exec,''].join('\r\n');
    const url=URL.createObjectURL(new Blob(['\uFEFF',text],{type:'text/plain;charset=utf-8'}));
    const link=document.createElement('a');
    link.href=url;link.download='AgentGuard-'+space.replace(/[^\w\u4e00-\u9fff-]/g,'_')+'.txt';
    document.body.append(link);link.click();link.remove();
    setTimeout(()=>URL.revokeObjectURL(url),30000);
   };
   msg.textContent=space+' 已创建。进入控制台前请保存两种码。TXT 含明文密钥，请勿分享、录屏或存入项目目录。';
   actions.append(download,copyButton(tokens.web,'复制网页体验码'),copyButton(tokens.exec,'复制客户端接入码'),enter);
   area.replaceChildren(msg,actions);
  }catch{msg.textContent='网络异常，请稍后再试。';}
 };
 void update();
}
