import { apiClient, sessionToken } from './api.js';
import { approvalPage } from './approvals_page.js';
import { permissionsPage } from './permissions_page.js';
import { denialPage } from './denial_page.js';
import { onboardingPage, preferencesPage, suggestionsPage } from './setup_pages.js';

import { reviewPresetsPage } from './review_presets_page.js';

const login = document.querySelector('#login');
const overview = document.querySelector('#overview');
const notice = document.querySelector('#notice');
const logout = document.querySelector('#logout');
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
  '#/review-presets': { panel: reviewPresetsPage(showNotice), name: 'review-presets' },
  '#/onboarding': { panel: onboardingPage(showNotice), name: 'onboarding' },
  '#/suggestions': { panel: suggestionsPage(showNotice), name: 'suggestions' },
  '#/preferences': { panel: preferencesPage(showNotice), name: 'preferences' },
};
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
  const denialRoute = /^#\/denials(?:\/(\d+))?$/.exec(route);
  const setup = Object.hasOwn(setupPages, route) ? setupPages[route] : undefined;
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
  logout.hidden = true;
  if (atLogin) {
    tokenInput.focus();
    return;
  }
  if (!token) {
    location.hash = '/login';
    return;
  }
  const result = await apiClient.get('/ui/auth');
  if (result.ok) {
    if (sessionToken.get() !== token || location.hash !== route) return;
    showNotice();
    overview.hidden = Boolean(approvalRoute || denialRoute || setup) || permissionsRoute;
    for (const entry of Object.values(setupPages)) entry.link.hidden = false;
    approvals.hidden = !approvalRoute;
    approvalsLink.hidden = false;
    permissionsLink.hidden = false;
    permissions.hidden = !permissionsRoute;
    denialsLink.hidden = false;
    denials.hidden = !denialRoute;
    logout.hidden = false;
    const isAdmin = result.data.roles.includes('admin');
    if (approvalRoute) await page.load(approvalRoute[1], isAdmin);
    if (permissionsRoute) await permissionsPanel.open(isAdmin);
    if (denialRoute) await denialsPanel.open(denialRoute[1], isAdmin);
    if (setup) {
      setup.root.hidden = false;
      await setup.panel.open(isAdmin);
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
