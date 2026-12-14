import { portal } from './portal.js';
import { apiClient, sessionToken } from './api.js';
import { approvalPage } from './approvals_page.js';
import { permissionsPage } from './permissions_page.js';
import { denialPage } from './denial_page.js';
import { onboardingPage, preferencesPage, suggestionsPage } from './setup_pages.js';

import { reviewPresetsPage } from './review_presets_page.js';
import { securityPage } from './security_pages.js';
import { renderGroup, renderWork } from './work_queue.js';
import { planningPage } from './planning_page.js';

const login = document.querySelector('#login');
const overview = document.querySelector('#overview');
const notice = document.querySelector('#notice');
const logout = document.querySelector('#logout');
const organization = document.querySelector('#organization');
const groupLink = document.querySelector('#group-link');
const workLink = document.querySelector('#work-link');
const form = document.querySelector('#login-form');
const tokenInput = document.querySelector('#token');
const approvalsLink = document.querySelector('#approvals-link');
const approvals = document.querySelector('#approvals');
const permissions = document.querySelector('#permissions');
const permissionsLink = document.querySelector('#permissions-link');
const denials = document.querySelector('#denials');
const denialsLink = document.querySelector('#denials-link');
const denialsPanel = denialPage(denials, showNotice);
const permissionsPanel = permissionsPage(permissions, showNotice);
const page = approvalPage({
  list: document.querySelector('#approval-list'),
  status: document.querySelector('#approval-status'),
  heading: document.querySelector('#approval-heading'),
  onError: showNotice,
});
import { collaborationPage } from './collaboration.js';
const setupPages = {
  '#/collaboration': { panel: collaborationPage(showNotice), name: 'collaboration' },
  '#/planning': { panel: planningPage(showNotice), name: 'planning' },
  '#/review-presets': { panel: reviewPresetsPage(showNotice), name: 'review-presets' },
  '#/onboarding': { panel: onboardingPage(showNotice), name: 'onboarding' },
  '#/suggestions': { panel: suggestionsPage(showNotice), name: 'suggestions' },
  '#/preferences': { panel: preferencesPage(showNotice), name: 'preferences' },
};
for (const name of ['integrity', 'operations', 'rollbacks', 'alerts']) {
  setupPages[`#/${name}`] = { panel: securityPage(name, showNotice), name };
}
for (const entry of Object.values(setupPages)) {
  entry.root = document.getElementById(entry.name);
  entry.link = document.getElementById(`${entry.name}-link`);
}

const get = id => document.getElementById(id);
const mobile = matchMedia('(max-width: 900px)');
function toggleRail(open = false) {
  document.body.classList.toggle('rail-open', open);
  get('menu').setAttribute('aria-expanded', String(mobile.matches ? open : !document.body.classList.contains('compact')));
  get('rail').inert = mobile.matches && !open;
  if (mobile.matches && open) get('rail').querySelector('[aria-current]')?.focus();
}
get('menu').onclick = () => {
  if (mobile.matches) toggleRail(!document.body.classList.contains('rail-open'));
  else { document.body.classList.toggle('compact'); toggleRail(); }
};
mobile.addEventListener('change', () => toggleRail());
get('shade').onclick = () => toggleRail();
get('rail').onclick = e => { if(e.target.closest('a')) toggleRail(); };
window.addEventListener('keydown', e => {
  if (e.key === 'Escape' && document.body.classList.contains('rail-open')) { toggleRail(); get('menu').focus(); }
});
get('sync').addEventListener('click', () => void render());
let revision = 0;
function present(route, identity, admin) {
  document.body.classList.remove('guest');
  const name = route.split('?')[0].split('/')[1] || '';
  const links = Array.from(get('rail').querySelectorAll('nav a'));
  const active = links.find(a => a.hash === '#/' + name) || workLink;
  for (const a of links) {
    if (a === active) a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current');
    a.title = a.textContent;
  }
  for(const group of [['approvals','denials'],['alerts','permissions','review-presets','suggestions','integrity'],['onboarding','preferences']]){
    const items=group.map(key=>get(key+'-link')).filter(a=>a&&!a.hidden);
    for(const item of items.slice(1))item.classList.add('sub-page');
    if(!items.includes(active))continue;
    items[0].setAttribute('aria-current','page');
    const sub=document.createElement('nav');sub.id='secondary-pages';
    for(const item of items){
      const link=document.createElement('a');link.href=item.href;link.textContent=item.textContent;
      if(item===active)link.setAttribute('aria-current','page');
      sub.append(link);
    }
    document.querySelector('main').prepend(sub);
  }
  get('crumb').textContent = active.parentNode.querySelector('small').textContent;
  get('current').textContent = active.textContent;
  document.title = active.textContent + ' · AgentGuard';
  get('who').textContent = identity?.is_manager ? '空间管理员' : identity ? '空间成员' : admin ? '管理员' : '当前用户';
  window.scrollTo(0,0);
}

let afterLogin = '#/';
document.querySelector('#approval-refresh').addEventListener('click', () => void render());

function showNotice(message = '') {
  notice.textContent = message;
  notice.hidden = !message;
}

async function render() {
  const version = ++revision;
  toggleRail();
  get('updated').textContent = '';
  const token = sessionToken.get();
  const route = location.hash;
  const atLogin = route === '#/login';
  const approvalRoute = /^#\/approvals(?:\/(\d+))?$/.exec(route);
  const permissionsRoute = route === '#/permissions';
  const groupRoute = route === '#/organization';
  const denialRoute = /^#\/denials(?:\/(\d+))?$/.exec(route);
  const [setupRoute, setupQuery] = route.split('?');
  const setup = Object.hasOwn(setupPages, setupRoute) ? setupPages[setupRoute] : undefined;
  if (groupRoute || approvalRoute || permissionsRoute || denialRoute || setup) afterLogin = route;
  for (const entry of Object.values(setupPages)) {
    entry.root.hidden = entry.link.hidden = true;
    entry.panel.reset();
  }
  login.hidden = !atLogin;
  approvals.hidden = true;
  approvalsLink.hidden = true;
  permissions.hidden = permissionsLink.hidden = true;
  denials.hidden = denialsLink.hidden = true;
  denialsPanel.reset();
  permissionsPanel.reset();
  page.reset();
  overview.hidden = true;
  organization.hidden = groupLink.hidden = workLink.hidden = true;
  document.querySelector('#work-items').replaceChildren();
  document.querySelector('#group-settings').replaceChildren();
  document.querySelector('#space-context')?.remove();
  logout.hidden = true;
  get('secondary-pages')?.remove();
  for(const item of document.querySelectorAll('.sub-page'))item.classList.remove('sub-page');
  if (portal(route, Boolean(token))) return;
  if (atLogin) {
    document.body.classList.add('guest');
    document.title = '登录 · AgentGuard';
    tokenInput.focus();
    return;
  }
  if (!token) {
    location.hash = '/login';
    return;
  }
  const result = await apiClient.get('/ui/auth', { include_subject: true });
  if (version !== revision || location.hash !== route) return;
  if (result.ok) {
    const space = await apiClient.get('/space');
    if (version !== revision || sessionToken.get() !== token || location.hash !== route) return;
    const identity = space.ok ? space.data : null;
    showNotice();
    if (identity?.credential_kind === 'exec') {
      apiClient.setToken(null);
      showNotice('请使用网页管理令牌登录。');
      location.hash = '/login';
      return;
    }
    const groupManager = identity?.space_kind === 'organization' && identity.is_manager;
    const canConfigure = result.data.roles.includes('admin') && (!identity || identity.is_manager);
    overview.hidden = Boolean(approvalRoute || denialRoute || setup) || permissionsRoute || groupRoute;
    organization.hidden = !groupRoute || !groupManager;
    groupLink.hidden = !groupManager;
    workLink.hidden = false;
    const canReadAlerts = result.data.roles.some(role => role === 'admin' || role === 'reader');
    for (const entry of Object.values(setupPages)) {
      entry.link.hidden = entry.name === 'alerts' && !canReadAlerts;
      if (entry.name === 'planning' && !canConfigure) entry.link.hidden = true;
      if (identity && !canConfigure && ['onboarding', 'preferences', 'suggestions', 'review-presets', 'planning'].includes(entry.name)) {
        entry.link.hidden = true;
      }
    }
    approvals.hidden = !approvalRoute;
    approvalsLink.hidden = false;
    permissionsLink.hidden = !canConfigure;
    permissions.hidden = !permissionsRoute;
    denialsLink.hidden = false;
    denials.hidden = !denialRoute;
    logout.hidden = false;
    const isAdmin = result.data.roles.includes('admin');
    present(route, identity, isAdmin);
    for (const link of get('rail').querySelectorAll('nav a')) link.setAttribute('aria-label',link.title);
    if (identity) {
      const context = document.createElement('div');
      context.id = 'space-context';
      context.className = 'space-context';
      const spaceName = document.createElement('strong');
      spaceName.textContent = identity.space_name;
      context.append(spaceName);
      if (groupManager) {
        const members = await apiClient.get('/space/members');
        if (version !== revision || sessionToken.get() !== token || location.hash !== route) return;
        if (members.ok) {
          const select = document.createElement('select');
          const label = document.createElement('label');
          label.textContent = '审查成员 ';
          for (const member of members.data.items) {
            const option = document.createElement('option');
            option.value = member.id;
            option.textContent = member.name;
            option.selected = member.id === identity.data_member_id;
            select.append(option);
          }
          select.addEventListener('change', () => {
            apiClient.setMember(select.value);
            if (location.hash === '#/') void render();
            else location.hash = '#/';
          });
          label.append(select);
          context.append(label);
        }
      }
      get('space').append(context);
    }
    if (!overview.hidden) {
      const work = document.createElement('div');
      document.querySelector('#work-items').replaceChildren(work);
      get('sync').disabled = true;
      work.textContent = '正在读取待办…';
      try {
        await renderWork(work, identity, showNotice, render, canReadAlerts);
        if (isAdmin && work.isConnected) {
          const r=await apiClient.get('/collaboration');
          if (r.ok && work.isConnected && version===revision) {
            const rooms=r.data.rooms.filter(s=>!s.closed&&!s.rebind);
            const card=document.createElement('article');card.className='co-box';
            const heading=document.createElement('a');heading.href='#/collaboration';
            heading.textContent='协同中心　'+rooms.length+' 个活跃任务　→';card.append(heading);
            for(const room of rooms.slice(0,3)){
              const line=document.createElement('p');
              line.textContent=room.goal+'　·　'+(room.lead||'自由协作')+'　·　待回应 '+Object.values(room.requests).filter(v=>v.status==='pending').length+'　·　待复核 '+Object.values(room.uses).filter(v=>v.stale).length;
              card.append(line);
            }
            if(r.data.candidates.length)heading.textContent+='　发现可配对会话';
            work.insertBefore(card,work.children[1]||null);
          }
        }
        if (version === revision) get('updated').textContent = '刷新于 ' + new Date().toLocaleTimeString('zh-CN',{hour12:false});
      } finally { if(version === revision) get('sync').disabled = false; }
    }
    if (!organization.hidden) {
      const settings = document.createElement('div');
      document.querySelector('#group-settings').replaceChildren(settings);
      await renderGroup(settings, showNotice, render);
    }
    if (approvalRoute) await page.load(approvalRoute[1], isAdmin && identity?.can_approve !== false);
    if (permissionsRoute && canConfigure) await permissionsPanel.open(isAdmin);
    if (denialRoute) await denialsPanel.open(denialRoute[1], canConfigure);
    if (setup && !setup.link.hidden) {
      setup.root.hidden = false;
      const auth = setup.name === 'rollbacks' && identity?.can_rollback === false
        ? { ...result.data, roles: ['reader'] }
        : result.data;
      await setup.panel.open(auth.roles.includes('admin'), auth, new URLSearchParams(setupQuery));
    }
    if ((setup && setup.link.hidden) || (permissionsRoute && !canConfigure) || (groupRoute && !groupManager)) {
      permissions.hidden = true;
      showNotice('当前身份无权访问此页面，请在侧栏选择可用功能。');
    }
  } else {
    showNotice(result.error.message);
    document.body.classList.add('guest');
    apiClient.setToken(null);
    location.hash = '/login';
  }
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const token = tokenInput.value.trim();
  if (!token) {showNotice('请输入有效的网页令牌。');tokenInput.focus();return;}
  const submit = get('ag-submit');
  const current = revision;
  submit.disabled = true; submit.setAttribute('aria-busy','true');
  tokenInput.value = '';
  showNotice();
  apiClient.setMember(null);
  apiClient.setToken(token);
  try {
    const result = await apiClient.get('/ui/auth');
    if(current!==revision || sessionToken.get()!==token) return;
    if (result.ok) {
      if (location.hash === afterLogin) await render();
      else location.hash = afterLogin;
    } else {
      apiClient.setToken(null);
      showNotice(result.error.message);
      tokenInput.focus();
    }
  } catch {apiClient.setToken(null);showNotice('无法连接工作区，请检查网络后重试。');}
  finally {
    submit.removeAttribute('aria-busy');submit.disabled = false;
  }
});

logout.addEventListener('click', () => {
  apiClient.setToken(null);
  afterLogin = '#/';
  showNotice();
  location.hash = '/login';
});

window.addEventListener('hashchange', render);
render();
