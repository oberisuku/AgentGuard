import { mountExperience } from './experience.js';
import { mountThreads } from './filaments.js';
let unmountThreads;
import { sculpture } from './optics.js';
const $ = id => document.getElementById(id);
const demo = document.documentElement.hasAttribute('data-demo');
const site=$('ag-site'), field=$('token'), submit=$('ag-submit'), panel=$('ag-object');
const motion=matchMedia('(prefers-reduced-motion: reduce)');
const spin=site.querySelector('.ag-spin');
function pause(stop){
 panel.classList.toggle('paused',stop); spin.setAttribute('aria-pressed',String(stop));
 spin.setAttribute('aria-label',stop?'开启动效':'暂停动效');spin.textContent=stop?'▷':'Ⅱ';
}
pause(motion.matches);motion.addEventListener('change',e=>pause(e.matches));
spin.onclick=()=>pause(!panel.classList.contains('paused'));
if (demo){
 document.querySelectorAll('.ag-tour').forEach(a=>a.href='#/');
 if(location.protocol!=='file:'){const back=document.createElement('a');back.href='./index.html#/login';back.className='ag-text';back.textContent='返回正式登录';$('login-form').append(back)}
 field.disabled=true;field.placeholder='离线版不接收真实令牌';$('ag-see').hidden=true;
 $('ag-instruction').textContent='这是离线体验版。正式登录请使用团队部署的控制台。';
 submit.textContent='以演示成员身份进入';$('login-form').querySelector('.ag-tour').hidden=true;
}
$('ag-see').onclick=()=>{const b=field.type==='password';field.type=b?'text':'password';$('ag-see').textContent=b?'隐藏':'显示';$('ag-see').setAttribute('aria-pressed',String(b));field.focus()};
function focusPlate(i){
 panel.dataset.layer=i;
 for(const b of site.querySelectorAll('[data-layer]'))b.setAttribute('aria-pressed',String(b.dataset.layer===String(i)));
}
for(const b of site.querySelectorAll('button[data-layer]'))b.onclick=()=>focusPlate(b.dataset.layer);
focusPlate(0);
panel.onpointermove=e=>{if(motion.matches||panel.classList.contains('paused')||e.pointerType==='touch')return;const r=panel.getBoundingClientRect();panel.style.setProperty('--rx',((e.clientX-r.x)/r.width-.5)*14+'deg');panel.style.setProperty('--ry',(.5-(e.clientY-r.y)/r.height)*11+'deg')};
panel.onpointerleave=()=>{panel.style.removeProperty('--rx');panel.style.removeProperty('--ry')};
const caseStates={
 pending:['待审批','只允许这一次文件写入吗？',['allow','批准一次'],['deny','拒绝']],
 allow:['已批准 · 等待回执','选择一种编辑器结果，查看账本接下来会记录什么。',['fail','写入失败'],['success','写入成功']],
 deny:['已拒绝 · 未执行','审批没有通过，编辑器未写入文件，无需回滚。',['pending','再试一次']],
 fail:['已批准 · 写入失败','编辑器报告文件只读。批准记录仍在，但本次写入没有可恢复的版本。',['pending','再试一次']],
 success:['已批准 · 写入成功','如果同事又改了这个文件，还能直接回滚吗？',['conflict','模拟同事改动'],['restore','版本未变，回滚']],
 conflict:['版本冲突 · 已暂停','文件摘要已经改变。保留同事的新版本，交给负责人比较差异。',['pending','重新演示']],
 restore:['已恢复 · 摘要一致','写回后重新计算的文件摘要与写入前一致。',['pending','重新演示']]
};
function decision(name,focus=false){
 const [head,note,...choices]=caseStates[name],box=$('ag-decision');
 const title=document.createElement('strong'),desc=document.createElement('p'),actions=document.createElement('div');
 title.textContent=head;desc.textContent=note;actions.className='ag-actions';
 for(const [to,label] of choices){const b=document.createElement('button');b.type='button';b.className='ag-cta '+(actions.childElementCount?'ag-ghost':'ag-hot');b.textContent=label;b.dataset.case=to;b.onclick=()=>decision(to,true);actions.append(b)}
 box.replaceChildren(title,desc,actions);if(focus)actions.firstChild.focus({preventScroll:true});
}
decision('pending');
if(/Mac|iPhone|iPad/.test(navigator.platform))$('ag-find').querySelector('kbd').textContent='⌘ K';
const dlg=$('ag-search'),q=dlg.querySelector('input'),results=dlg.querySelector('nav');
function filterPages(){const candidates=[...document.querySelectorAll('#rail nav a:not([hidden])')].filter(a=>a.textContent.includes(q.value.trim()));results.replaceChildren();for(const a of candidates){const link=a.cloneNode(true);link.removeAttribute('id');link.removeAttribute('aria-current');link.onclick=()=>dlg.close();results.append(link)}if(!candidates.length)results.textContent='没有匹配的页面'}
$('ag-find').onclick=()=>{if(document.body.classList.contains('guest'))return;q.value='';filterPages();dlg.showModal();q.focus()};
q.oninput=filterPages;dlg.querySelector('button').onclick=()=>dlg.close();
dlg.onkeydown=e=>{if(e.isComposing)return;const rows=[...results.querySelectorAll('a')],i=rows.indexOf(document.activeElement);if(e.key==='Enter'&&e.target===q){e.preventDefault();rows[0]?.click()}if(['ArrowUp','ArrowDown'].includes(e.key)&&rows.length){e.preventDefault();rows[(e.key==='ArrowDown'?i+1:i<1?rows.length-1:i-1)%rows.length]?.focus()}};
document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&!document.body.classList.contains('guest')){e.preventDefault();if(dlg.open)dlg.close();else $('ag-find').click()}});
if(!demo)mountExperience();
const sections={'#/trial':'ag-trial','#/home':'ag-site','#/story':'ag-story','#/guide':'ag-guide'};
function jump(hash){
 const page=hash==='#/trial'?'#/guide':hash;
 site.dataset.page=page.slice(2);
 site.scrollTo(0,0);
}
site.addEventListener('click',e=>{const a=e.target.closest('a');if(a&&a.hash===location.hash&&sections[a.hash])jump(a.hash)});
export function portal(route,hasSession){
 const open=Object.hasOwn(sections,route)||(!route&&(!hasSession||demo));
 if(dlg.open)dlg.close();
 site.hidden=!open;
 field.value='';field.type='password';$('ag-see').textContent='显示';$('ag-see').setAttribute('aria-pressed','false');
 if(open){
  document.body.classList.add('guest');document.title='AgentGuard · CodeArts 主导的智能体安全与协作中心';$('notice').hidden=true;
  if(!$('ag-orbit').firstChild)$('ag-orbit').innerHTML=sculpture('hero');
  const entry=site.querySelector('.ag-entry');entry.href=hasSession&&!demo?'#/':'#/login';entry.querySelector('span').textContent=hasSession&&!demo?'返回工作台':'登录控制台';
  const hash=route==='#/trial'?'#/guide':route||'#/home';for(const a of site.querySelectorAll('nav a')){if(a.hash===hash)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')}
  jump(hash);
 }
 if(route==='#/login'){
  if(!$('ag-orbit-login').firstChild)$('ag-orbit-login').innerHTML=sculpture('auth');
  if (!unmountThreads) unmountThreads=mountThreads($('login'));
  $('ag-login-error').append($('notice'));window.scrollTo(0,0);
  } else {
  unmountThreads?.(); unmountThreads=undefined;
  document.querySelector('main').prepend($('notice'));
 }
 return open;
}