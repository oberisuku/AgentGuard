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
const setupPages = {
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

let afterLogin = '#/';
document.querySelector('#approval-refresh').addEventListener('click', () => void render());

function showNotice(message = '') {
  notice.textContent = message;
  notice.hidden = !message;
}

async function render() {
  const token = sessionToken.get();
  const route = location.hash;
  const atLogin = route === '#/login';
  const approvalRoute = /^#\/approvals(?:\/(\d+))?$/.exec(route);
  const permissionsRoute = route === '#/permissions';
  const groupRoute = route === '#/organization';
  const denialRoute = /^#\/denials(?:\/(\d+))?$/.exec(route);
  const [setupRoute, setupQuery] = route.split('?');
  const setup = Object.hasOwn(setupPages, setupRoute) ? setupPages[setupRoute] : undefined;
  if (approvalRoute || permissionsRoute || denialRoute || setup) afterLogin = route;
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
  if (atLogin) {
    tokenInput.focus();
    return;
  }
  if (!token) {
    location.hash = '/login';
    return;
  }
  const result = await apiClient.get('/ui/auth', { include_subject: true });
  if (result.ok) {
    const space = await apiClient.get('/space');
    if (sessionToken.get() !== token || location.hash !== route) return;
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
    if (identity) {
      const context = document.createElement('div');
      context.id = 'space-context';
      context.className = 'space-context';
      const spaceName = document.createElement('strong');
      spaceName.textContent = identity.space_name;
      context.append(spaceName);
      if (groupManager) {
        const members = await apiClient.get('/space/members');
        if (sessionToken.get() !== token || location.hash !== route) return;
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
      notice.after(context);
    }
    if (!overview.hidden) {
      const work = document.createElement('div');
      document.querySelector('#work-items').replaceChildren(work);
      await renderWork(work, identity, showNotice, render);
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
    } else if (setup) {
      showNotice('当前凭证无权查看语义告警。');
    }
  } else {
    showNotice(result.error.message);
    login.hidden = false;
  }
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const token = tokenInput.value.trim();
  if (!token) return;
  const submit = event.submitter;
  submit.disabled = true;
  tokenInput.value = '';
  showNotice();
  apiClient.setToken(token);
  try {
    const result = await apiClient.get('/ui/auth');
    if (result.ok) {
      if (location.hash === afterLogin) await render();
      else location.hash = afterLogin;
    } else {
      apiClient.setToken(null);
      showNotice(result.error.message);
      tokenInput.focus();
    }
  } finally {
    submit.disabled = false;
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
