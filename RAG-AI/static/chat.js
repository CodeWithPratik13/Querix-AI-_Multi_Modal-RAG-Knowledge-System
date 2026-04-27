/*  STATE  */
let chatStarted  = false;
let pendingFiles = [];   // files attached to current message
let pendingLink  = null;
let kbDocs       = [];   // knowledge base: { name, kind }
let sessions     = [];   // history: { id, title, docName, docNames, time }
let activeSessionId = null;
let modalMode = 'login';
let authUser = null;
let googleClientReady = false;
let isGeneratingAnswer = false;
let cancelGenerationRequested = false;
let currentAskAbortController = null;
let activeTypingRow = null;

const OWL_LOGO_SRC = (window.APP_STATIC_OWL || '/static/owl.png');
const SUPPORTED_DOC_EXTS = new Set(['pdf', 'docx', 'txt', 'md', 'csv', 'xlsx', 'pptx']);
const SUPPORTED_DOC_EXTS_LABEL = '.pdf, .docx, .txt, .md, .csv, .xlsx, .pptx';
const SEND_ICON_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>`;
const PAUSE_ICON_SVG = `<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="2.5"><line x1="9" y1="6" x2="9" y2="18"/><line x1="15" y1="6" x2="15" y2="18"/></svg>`;
const ANSWER_HEADINGS = [
  'Definition:',
  'Explanation:',
  'Features:',
  'Advantages:',
  'Disadvantages:',
  'Key Points:',
  'Applications:',
  'Steps:',
  'Differences:',
  'Example:',
  'Diagram:',
  'Summary:',
  'Source:'
];

/*  HELPERS  */
function fileKey(file) {
  return [file.name, file.size, file.lastModified].join('::');
}
function getDocKind(name) {
  const ext = name.split('.').pop().toLowerCase();
  if (['png','jpg','jpeg','gif','webp','bmp','tif','tiff'].includes(ext)) return 'img';
  if (['mp4','mov','avi','mkv','webm'].includes(ext)) return 'video';
  if (ext === 'pdf')  return 'pdf';
  if (ext === 'docx') return 'docx';
  if (ext === 'pptx') return 'pptx';
  if (['xlsx','csv'].includes(ext)) return 'csv';
  return 'txt';
}
function docEmoji(kind) {
  return {
    pdf:  '[PDF]',
    docx: '[DOC]',
    pptx: '[PPT]',
    csv:  '[CSV]',
    txt:  '[TXT]',
    img:  '[IMG]',
    video: '[VID]'
  }[kind] || '[DOC]';
}
function kindBadge(kind) {
  if (kind === 'img') return '[IMG]';
  if (kind === 'video') return '[VID]';
  return '[DOC]';
}
function formatSize(bytes) {
  if (!bytes) return '';
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1048576) return (bytes/1024).toFixed(1) + ' KB';
  return (bytes/1048576).toFixed(1) + ' MB';
}
function timeAgo(date) {
  const diff = Math.floor((Date.now() - date) / 1000);
  if (diff < 60) return 'Just now';
  if (diff < 3600) return Math.floor(diff/60) + 'm ago';
  if (diff < 86400) return Math.floor(diff/3600) + 'h ago';
  return Math.floor(diff/86400) + 'd ago';
}

function isValidEmail(email) {
  return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(String(email || '').trim());
}

function sanitizeAssistantText(raw) {
  let text = String(raw || '');
  text = text.replace(/\r\n?/g, '\n');
  // Keep the Source footer on its own line instead of letting it trail a paragraph.
  text = text.replace(/([^\n])\s*Source:\s*/g, '$1\n\nSource:\n');
  text = text.replace(/(^|\n)\s*Source:\s*/g, '$1Source:\n');
  text = text.replace(/\n{3,}/g, '\n\n');
  return text;
}

function setAskUiBusy(busy) {
  const isBusy = !!busy;
  const sendBtn = document.getElementById('sendBtn');

  if (sendBtn) {
    sendBtn.disabled = false;
    sendBtn.classList.toggle('is-processing', isBusy);
    sendBtn.title = isBusy ? 'Pause generation' : 'Send';
    sendBtn.setAttribute('aria-label', isBusy ? 'Pause generation' : 'Send');
    sendBtn.innerHTML = isBusy ? PAUSE_ICON_SVG : SEND_ICON_SVG;
  }
}

function isAbortError(err) {
  if (!err) return false;
  if (err.name === 'AbortError') return true;
  const msg = String(err.message || '').toLowerCase();
  return msg.includes('abort');
}

function ensureGenerationNotCancelled() {
  if (cancelGenerationRequested) {
    throw new DOMException('Generation paused by user.', 'AbortError');
  }
}

function pauseAnswerGeneration() {
  if (!isGeneratingAnswer) return;
  cancelGenerationRequested = true;
  if (currentAskAbortController) {
    try {
      currentAskAbortController.abort();
    } catch (_) {}
  }
  if (activeTypingRow && activeTypingRow.parentNode) {
    activeTypingRow.remove();
  }
  activeTypingRow = null;
  showToast('Generation paused.', 'OK');
}

function handleSendButtonClick() {
  if (isGeneratingAnswer) {
    pauseAnswerGeneration();
    return;
  }
  sendMsg();
}

function parseDocNames(value) {
  let candidates = [];
  if (Array.isArray(value)) {
    candidates = value;
  } else if (value !== null && value !== undefined) {
    const raw = String(value).trim();
    if (raw) {
      if (raw.startsWith('[') && raw.endsWith(']')) {
        try {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed)) {
            candidates = parsed;
          } else {
            candidates = [raw];
          }
        } catch (_) {
          candidates = [raw];
        }
      } else {
        candidates = [raw];
      }
    }
  }

  const out = [];
  const seen = new Set();
  candidates.forEach((item) => {
    const name = String(item || '').trim();
    if (!name) return;
    const key = name.toLowerCase();
    if (seen.has(key)) return;
    seen.add(key);
    out.push(name);
  });
  return out;
}

function mergeDocNames(...groups) {
  const merged = [];
  const seen = new Set();
  groups.forEach((group) => {
    parseDocNames(group).forEach((name) => {
      const key = name.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      merged.push(name);
    });
  });
  return merged;
}

function formatSessionDocLabel(docNames) {
  const docs = mergeDocNames(docNames);
  if (!docs.length) return '';
  if (docs.length === 1) {
    const name = docs[0];
    return name.length > 14 ? name.slice(0, 13) + '...' : name;
  }
  const first = docs[0];
  const firstShort = first.length > 10 ? first.slice(0, 9) + '...' : first;
  return `${firstShort} +${docs.length - 1}`;
}

function initialsFromName(name) {
  const raw = String(name || '').trim();
  if (!raw) return 'U';
  return raw[0].toUpperCase();
}

function resetLocalHistoryState() {
  sessions = [];
  activeSessionId = null;
  if (document.getElementById('historyList')) {
    renderHistory();
  }
}

function setAuthUi(user) {
  authUser = user || null;

  const guestEl = document.getElementById('authGuest');
  const userEl = document.getElementById('authUser');
  const navUserBubble = document.getElementById('navUserBubble');
  const sbAvatar = document.getElementById('sidebarAvatar');
  const sbName = document.getElementById('sidebarUserName');
  const sbRole = document.getElementById('sidebarUserRole');
  const initial = initialsFromName(authUser ? (authUser.name || authUser.email) : '');

  if (authUser) {
    if (guestEl) guestEl.style.display = 'none';
    if (userEl) userEl.style.display = 'flex';
    if (navUserBubble) navUserBubble.textContent = initial || 'U';
    if (sbAvatar) sbAvatar.textContent = initial || 'U';
    if (sbName) sbName.textContent = authUser.name || 'Signed in user';
    if (sbRole) sbRole.textContent = authUser.email || 'Google account';
  } else {
    if (guestEl) guestEl.style.display = 'flex';
    if (userEl) userEl.style.display = 'none';
    if (navUserBubble) navUserBubble.textContent = 'U';
    if (sbAvatar) sbAvatar.textContent = 'G';
    if (sbName) sbName.textContent = 'Guest';
    if (sbRole) sbRole.textContent = 'Sign in required';
    resetLocalHistoryState();
  }
  closeProfileMenus();
  closeSettingsMenu();
}

function requireAuth(actionText) {
  if (authUser) return true;
  showToast(`Sign in to ${actionText}.`, 'ERR');
  openModal('login');
  return false;
}

async function refreshAuthStatus() {
  try {
    const res = await fetch('/auth/status', { method: 'GET' });
    if (!res.ok) {
      setAuthUi(null);
      return null;
    }
    const data = await res.json();
    const user = data && data.authenticated ? data.user : null;
    setAuthUi(user);
    return user;
  } catch (_) {
    setAuthUi(null);
    return null;
  }
}

async function readApiError(res, fallbackMessage) {
  let message = fallbackMessage;
  try {
    const contentType = (res.headers.get('content-type') || '').toLowerCase();
    if (contentType.includes('application/json')) {
      const data = await res.json();
      if (data && typeof data.error === 'string' && data.error.trim()) {
        return data.error.trim();
      }
      if (data && typeof data.message === 'string' && data.message.trim()) {
        return data.message.trim();
      }
      return `${fallbackMessage} (HTTP ${res.status})`;
    }

    const text = (await res.text()).trim();
    if (res.status === 404) {
      return 'Endpoint not found. Restart Flask server so new routes are loaded.';
    }
    if (text) {
      return `${fallbackMessage} (HTTP ${res.status})`;
    }
    return `${fallbackMessage} (HTTP ${res.status})`;
  } catch (_) {
    return `${fallbackMessage} (HTTP ${res.status})`;
  }
}

async function apiRequest(url, options, fallbackMessage) {
  let res;
  try {
    res = await fetch(url, options || {});
  } catch (_) {
    throw new Error('Network error. Check backend server and try again.');
  }

  if (res.status === 401) {
    await refreshAuthStatus();
    openModal('login');
    throw new Error('Authentication required. Please log in.');
  }

  if (!res.ok) {
    throw new Error(await readApiError(res, fallbackMessage || 'Request failed'));
  }

  const contentType = (res.headers.get('content-type') || '').toLowerCase();
  if (contentType.includes('application/json')) {
    return res.json();
  }
  return {};
}

function normalizeSessionRecord(raw) {
  const updatedSec = raw.updated_at || raw.updatedAt || raw.created_at || raw.createdAt || Math.floor(Date.now() / 1000);
  const docNames = mergeDocNames(raw.doc_names || raw.docNames || raw.doc_name || raw.docName || null);
  return {
    id: raw.id,
    title: raw.title || 'New session',
    docName: docNames.length ? docNames[0] : null,
    docNames,
    time: Number(updatedSec) * 1000
  };
}

function getActiveSessionDocNames() {
  const active = sessions.find(s => s.id === activeSessionId);
  if (!active) return [];
  return mergeDocNames(active.docNames || active.docName || null);
}

async function upsertActiveSessionDocNames(docNames) {
  const normalizedDocs = mergeDocNames(docNames);
  if (!activeSessionId || !normalizedDocs.length) return;

  const active = sessions.find(s => s.id === activeSessionId);
  const title = active && active.title ? active.title : 'New session';
  const mergedDocs = mergeDocNames(active ? active.docNames : [], normalizedDocs);

  try {
    const updated = await apiCreateSession({
      id: activeSessionId,
      title,
      doc_names: mergedDocs
    });
    sessions = [updated, ...sessions.filter(s => s.id !== updated.id)];
    activeSessionId = updated.id;
    renderHistory();
  } catch (_) {
    // Non-blocking: retrieval still uses pending files for the current request.
  }
}

async function fetchSessionsFromServer() {
  if (!authUser) {
    resetLocalHistoryState();
    return;
  }

  const data = await apiRequest(
    '/chat/sessions',
    { method: 'GET' },
    'Unable to load chat history'
  );
  sessions = (data.sessions || []).map(normalizeSessionRecord);
  if (activeSessionId && !sessions.some(s => s.id === activeSessionId)) {
    activeSessionId = null;
  }
  renderHistory();
}

async function apiCreateSession(sessionPayload) {
  const data = await apiRequest(
    '/chat/sessions',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(sessionPayload || {})
    },
    'Unable to create chat session'
  );
  return normalizeSessionRecord(data.session || {});
}

async function apiGetSession(sessionId) {
  return apiRequest(
    `/chat/sessions/${encodeURIComponent(sessionId)}`,
    { method: 'GET' },
    'Unable to load selected session'
  );
}

async function apiDeleteSession(sessionId) {
  return apiRequest(
    `/chat/sessions/${encodeURIComponent(sessionId)}`,
    { method: 'DELETE' },
    'Unable to delete session'
  );
}

async function apiClearSessions() {
  return apiRequest(
    '/chat/sessions',
    { method: 'DELETE' },
    'Unable to clear sessions'
  );
}

async function apiStoreChatMessage(sessionId, role, content) {
  return apiRequest(
    '/chat/messages',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        session_id: sessionId,
        role,
        content
      })
    },
    'Unable to save message'
  );
}

async function handleGoogleCredential(response) {
  if (!response || !response.credential) {
    showToast('Google sign-in failed.', 'ERR');
    return;
  }

  try {
    const res = await fetch('/auth/google', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ credential: response.credential })
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (data.error) throw new Error(data.error);
      throw new Error(await readApiError(res, 'Google sign-in failed'));
    }

    setAuthUi(data.user || null);
    try {
      await fetchSessionsFromServer();
    } catch (histErr) {
      showToast(histErr.message || 'Unable to sync chat history', 'ERR');
    }
    closeModal();
    showToast('Signed in successfully.', 'OK');
  } catch (err) {
    showToast(err.message || 'Authentication failed', 'ERR');
  }
}

function renderGoogleButton(hostId) {
  const host = document.getElementById(hostId);
  if (!host || !window.google || !window.google.accounts || !window.google.accounts.id) return false;

  host.innerHTML = '';
  window.google.accounts.id.renderButton(host, {
    theme: 'outline',
    size: 'large',
    shape: 'pill',
    text: 'signin_with',
    width: 280
  });
  return true;
}

function setGoogleAuthMessage(message) {
  const host = document.getElementById('gsiButtonModal');
  if (!host) return;
  host.innerHTML = `<div class="gsi-error">${escapeHtml(message || 'Google sign-in unavailable.')}</div>`;
}

function initGoogleSignIn() {
  const clientId = window.GOOGLE_CLIENT_ID || '';
  if (!clientId) {
    setGoogleAuthMessage('Google Sign-In is not configured on server.');
    return;
  }

  const tryInit = () => {
    if (!window.google || !window.google.accounts || !window.google.accounts.id) return false;

    if (!googleClientReady) {
      window.google.accounts.id.initialize({
        client_id: clientId,
        callback: handleGoogleCredential,
        ux_mode: 'popup'
      });
      googleClientReady = true;
    }

    renderGoogleButton('gsiButtonModal');
    return true;
  };

  if (tryInit()) return;

  let attempts = 0;
  const timer = setInterval(() => {
    attempts += 1;
    if (tryInit() || attempts >= 40) {
      clearInterval(timer);
      if (attempts >= 40 && !googleClientReady) {
        setGoogleAuthMessage('Could not load Google Sign-In. Check internet/ad blocker and refresh.');
      }
    }
  }, 250);
}

/*  SESSION HISTORY  */
function renderHistory() {
  const list = document.getElementById('historyList');
  const clearBtn = document.getElementById('clearAllBtn');

  if (sessions.length === 0) {
    list.innerHTML = `
      <div class="empty-history">
        <div class="empty-history-icon"></div>
        Upload a document and start chatting - your sessions will appear here.
      </div>`;
    clearBtn.style.display = 'none';
    return;
  }

  clearBtn.style.display = 'inline';
  list.innerHTML = sessions.map((s, i) => `
    <div class="history-item ${s.id === activeSessionId ? 'active' : ''}" onclick="loadSession('${s.id}')">
      <div class="dot"></div>
      <div class="h-info">
        <div class="h-title">${s.title}</div>
        <div class="h-meta">
          ${s.docNames && s.docNames.length ? `<span class="h-doc-badge">[DOC] ${formatSessionDocLabel(s.docNames)}</span>` : ''}
          <span>${timeAgo(s.time)}</span>
        </div>
      </div>
      <button class="h-rm" onclick="removeSession(event,'${s.id}')" title="Remove">x</button>
    </div>`).join('');
}

function renderWelcomeScreen() {
  const area = document.getElementById('chatArea');
  area.innerHTML = `
    <div class="welcome">
      <div class="welcome-icon">
        <div class="logo2-row">
          <img src="${OWL_LOGO_SRC}" alt="Owl Logo">
        </div>
      </div>
      <h2>RAG Based AI Teaching Assistant</h2>
      <p>Upload your lecture notes, textbooks, or research papers. I'll read them and answer any question directly from your content with source citations.</p>
      <div class="how-it-works">
        <div class="hiw-card">
          <div class="hiw-num">1</div>
          <h4>Upload Documents</h4>
          <p>Add PDFs, Word docs, slides, images, or any study material.</p>
        </div>
        <div class="hiw-card">
          <div class="hiw-num">2</div>
          <h4>Ask Questions</h4>
          <p>Ask anything about the uploaded content in natural language.</p>
        </div>
        <div class="hiw-card">
          <div class="hiw-num">3</div>
          <h4>Get Cited Answers</h4>
          <p>Receive accurate answers with references to the source document.</p>
        </div>
      </div>
    </div>`;
}

async function createSession(title, docNames) {
  const normalizedDocs = mergeDocNames(docNames);
  const requestedId = 'sess-' + Date.now();
  const created = await apiCreateSession({
    id: requestedId,
    title: title || 'New session',
    doc_names: normalizedDocs.length ? normalizedDocs : null
  });
  sessions = [created, ...sessions.filter(s => s.id !== created.id)];
  activeSessionId = created.id;
  renderHistory();
  return created.id;
}

function appendUserMessage(text, options = {}) {
  const area = document.getElementById('chatArea');
  const rawText = String(text || '');
  const userText = rawText.replace(/\r\n?/g, '\n');
  const safeText = escapeHtml(userText).replace(/\r?\n/g, '<br>');
  const attachmentsHtml = options.attachmentsHtml || '';
  const canEdit = userText.trim() && userText.trim() !== '[Uploaded content]';
  const encodedText = encodeURIComponent(userText);
  const userInitial = initialsFromName(authUser ? (authUser.name || authUser.email) : '');
  const uRow = document.createElement('div');
  uRow.className = 'msg-row user';
  uRow.innerHTML = `
    <div class="msg-av user-av">${userInitial || 'U'}</div>
    <div class="msg-body">
      <div class="msg-name">You</div>
      <div class="bubble u">${safeText}${attachmentsHtml}</div>
      ${canEdit ? `
      <div class="b-actions">
        <button class="a-btn icon-only" onclick="copyUserQuestion('${encodedText}',this)" title="Copy" aria-label="Copy">
          <svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>
        </button>
        <button class="a-btn icon-only" onclick="editUserQuestion('${encodedText}')" title="Edit" aria-label="Edit">
          <svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4 12.5-12.5z"/></svg>
        </button>
      </div>` : ''}
    </div>`;
  area.appendChild(uRow);
}

function renderSessionMessages(messages) {
  const area = document.getElementById('chatArea');
  area.innerHTML = '';

  if (!messages || messages.length === 0) {
    chatStarted = false;
    renderWelcomeScreen();
    return;
  }

  chatStarted = true;
  messages.forEach((msg) => {
    if (msg.role === 'user') {
      appendUserMessage(msg.content);
      return;
    }
    appendAiMessage(msg.content, { showSources: false });
  });
  area.scrollTop = area.scrollHeight;
}

function closeProfileMenus() {
  const sidebarMenu = document.getElementById('sidebarProfileMenu');
  const navMenu = document.getElementById('navProfileMenu');
  if (sidebarMenu) sidebarMenu.classList.remove('open');
  if (navMenu) navMenu.classList.remove('open');
}

function closeSettingsMenu() {
  const settingsMenu = document.getElementById('settingsMenu');
  if (settingsMenu) settingsMenu.classList.remove('open');
}

function toggleSettingsMenu(evt) {
  if (evt) evt.stopPropagation();
  const settingsMenu = document.getElementById('settingsMenu');
  if (!settingsMenu) return;
  closeProfileMenus();
  settingsMenu.classList.toggle('open');
}

function contactUs() {
  closeSettingsMenu();
  window.location.href = '/contact';
}

function aboutApp() {
  closeSettingsMenu();
  window.location.href = '/about';
}

function toggleProfileMenu(area, evt) {
  if (evt) evt.stopPropagation();
  if (!authUser) return;
  closeSettingsMenu();

  const sidebarMenu = document.getElementById('sidebarProfileMenu');
  const navMenu = document.getElementById('navProfileMenu');
  const targetMenu = area === 'sidebar' ? sidebarMenu : navMenu;
  const otherMenu = area === 'sidebar' ? navMenu : sidebarMenu;

  if (!targetMenu) return;
  if (otherMenu) otherMenu.classList.remove('open');
  targetMenu.classList.toggle('open');
}

function manageProfile(evt) {
  if (evt) evt.stopPropagation();
  if (!authUser) return;
  closeProfileMenus();
  showToast(`Logged in as ${authUser.email}`, 'OK');
}

async function loadSession(id) {
  activeSessionId = id;
  renderHistory();
  if (window.matchMedia('(max-width: 960px)').matches) {
    closeSidebar();
  }

  try {
    const data = await apiGetSession(id);
    renderSessionMessages(data.messages || []);
  } catch (err) {
    showToast(err.message || 'Unable to load session', 'ERR');
  }
}

async function removeSession(e, id) {
  e.stopPropagation();
  try {
    await apiDeleteSession(id);
  } catch (err) {
    showToast(err.message || 'Unable to delete session', 'ERR');
    return;
  }

  sessions = sessions.filter(s => s.id !== id);
  if (activeSessionId === id) {
    activeSessionId = sessions.length ? sessions[0].id : null;
    if (activeSessionId) {
      loadSession(activeSessionId);
    } else {
      newChat();
    }
  }
  renderHistory();
}

async function clearAllHistory() {
  if (!sessions.length) return;
  try {
    await apiClearSessions();
  } catch (err) {
    showToast(err.message || 'Unable to clear history', 'ERR');
    return;
  }
  sessions = [];
  activeSessionId = null;
  renderHistory();
  newChat();
}

/*  RAG STATUS BAR  */
function updateRAGStatus() {
  const pill = document.getElementById('ragPillText');
  const footStat = document.getElementById('kbStatusFoot');
  const n = kbDocs.length;
  const svgBook = `<svg width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24"><path d="M4 19.5A2.5 2.5 0 016.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 014 19.5v-15A2.5 2.5 0 016.5 2z"/></svg>`;
  if (n === 0) {
    pill.textContent = 'No documents loaded';
    footStat.innerHTML = `${svgBook} 0 docs in knowledge base`;
  } else {
    pill.textContent = n + ' doc' + (n !== 1 ? 's' : '') + ' loaded';
    footStat.innerHTML = `${svgBook} ${n} doc${n!==1?'s':''} in knowledge base`;
  }
}

/*  PLUS MENU  */
function togglePlusMenu() {
  const menu = document.getElementById('plusMenu');
  const btn  = document.getElementById('plusBtn');
  if (menu.classList.contains('open')) {
    closePlusMenu();
  } else {
    menu.classList.add('open');
    btn.classList.add('open');
    setTimeout(() => document.addEventListener('click', outsideClose), 0);
  }
}
function closePlusMenu() {
  document.getElementById('plusMenu').classList.remove('open');
  document.getElementById('plusBtn').classList.remove('open');
  document.removeEventListener('click', outsideClose);
}
function outsideClose(e) {
  if (!document.getElementById('plusWrap').contains(e.target)) closePlusMenu();
}

document.getElementById('menuDoc').addEventListener('click', e => {
  e.stopPropagation();
  closePlusMenu();
  setTimeout(() => document.getElementById('inputDoc').click(), 50);
});
document.getElementById('menuImg').addEventListener('click', e => {
  e.stopPropagation();
  closePlusMenu();
  setTimeout(() => document.getElementById('inputImg').click(), 50);
});
document.getElementById('menuVideo').addEventListener('click', e => {
  e.stopPropagation();
  closePlusMenu();
  setTimeout(() => document.getElementById('inputVideo').click(), 50);
});

/*  FILE INPUTS  */
document.getElementById('inputDoc').addEventListener('change', async function() {
  if (!requireAuth('upload documents')) {
    this.value = '';
    return;
  }
  if (!this.files || !this.files.length) return;
  const files = Array.from(this.files);
  const allowedFiles = [];
  files.forEach(f => {
    const ext = f.name.includes('.') ? f.name.split('.').pop().toLowerCase() : '';
    if (!SUPPORTED_DOC_EXTS.has(ext)) {
      showToast(`Unsupported document: ${f.name}. Use ${SUPPORTED_DOC_EXTS_LABEL}`, 'ERR');
      return;
    }
    allowedFiles.push(f);
    const id = fileKey(f);
    if (pendingFiles.some(p => p.id === id)) return;
    pendingFiles.push({ id, name: f.name, kind: 'doc', file: f, uploaded: false, uploading: false });
  });
  renderChips();
  if (allowedFiles.length) {
    await uploadPendingFiles(allowedFiles);
  }
  this.value = '';
});

document.getElementById('inputImg').addEventListener('change', async function() {
  if (!requireAuth('upload documents')) {
    this.value = '';
    return;
  }
  if (!this.files || !this.files.length) return;
  const files = Array.from(this.files);
  files.forEach(f => {
    const id = fileKey(f);
    if (pendingFiles.some(p => p.id === id)) return;
    pendingFiles.push({ id, name: f.name, kind: 'img', file: f, uploaded: false, uploading: false });
  });
  renderChips();
  await uploadPendingFiles(files);
  this.value = '';
});

document.getElementById('inputVideo').addEventListener('change', async function() {
  if (!requireAuth('upload documents')) {
    this.value = '';
    return;
  }
  if (!this.files || !this.files.length) return;
  const files = Array.from(this.files);
  files.forEach(f => {
    const id = fileKey(f);
    if (pendingFiles.some(p => p.id === id)) return;
    pendingFiles.push({ id, name: f.name, kind: 'video', file: f, uploaded: false, uploading: false });
  });
  renderChips();
  await uploadPendingFiles(files);
  this.value = '';
});

async function uploadPendingFiles(files) {
  const uniqueFiles = [];
  const seen = new Set();
  for (const file of files) {
    const id = fileKey(file);
    if (seen.has(id)) continue;
    seen.add(id);
    uniqueFiles.push(file);
  }

  for (const file of uniqueFiles) {
    const id = fileKey(file);
    const kind = getDocKind(file.name);
    const target = pendingFiles.find(f => f.id === id);
    if (!target || target.uploaded || target.uploading) continue;

    try {
      target.uploading = true;
      renderChips();
      if (kind === 'video') {
        showToast(`Processing video: ${file.name}. This may take a few minutes.`, '...');
      }

      await apiUploadFile(file, id);

      if (!kbDocs.some(d => d.name === file.name && d.kind === kind)) {
        kbDocs.push({ name: file.name, kind });
      }
      pendingFiles = pendingFiles.map(f =>
        f.id === id ? { ...f, uploaded: true, uploading: false } : f
      );
      showToast(`Uploaded: ${file.name}`, 'OK');
    } catch (err) {
      showToast(err.message || `Upload failed: ${file.name}`, 'ERR');
      pendingFiles = pendingFiles.filter(f => f.id !== id);
    }
  }
  updateRAGStatus();
  renderChips();
}

async function apiUploadFile(file, uploadId) {
  const formData = new FormData();
  formData.append('file', file);
  formData.append('upload_id', uploadId);

  const res = await fetch('/upload', {
    method: 'POST',
    body: formData
  });

  if (res.status === 401) {
    await refreshAuthStatus();
    openModal('login');
    throw new Error('Sign in to upload files.');
  }

  if (!res.ok) {
    let message = 'Upload failed';
    try {
      const data = await res.json();
      if (data.error) message = data.error;
    } catch (_) {}
    throw new Error(message);
  }
}

function renderChips() {
  const row = document.getElementById('chipsRow');
  if (pendingFiles.length === 0) { row.classList.remove('show'); row.innerHTML = ''; return; }
  row.classList.add('show');
  row.innerHTML = pendingFiles.map((f, i) => `
    <div class="f-chip" title="${f.name}">
      <span>${kindBadge(f.kind)}${f.uploaded ? '' : '...'}</span>
      <span class="nm">${f.name.length > 22 ? f.name.slice(0,20)+'...' : f.name}</span>
      <button class="f-chip-rm" onclick="removeChip(${i})">x</button>
    </div>`).join('');
}
function removeChip(i) { pendingFiles.splice(i, 1); renderChips(); }

/*  LINK DETECTION  */
function onType(val) {
  if (pendingLink) return;
  const m = val.match(/https?:\/\/[^\s]+/);
  if (!m) return;
  pendingLink = m[0];
  document.getElementById('linkPill').textContent =
    '[LINK] ' + (pendingLink.length > 50 ? pendingLink.slice(0,50)+'...' : pendingLink);
  document.getElementById('linkBar').classList.add('show');
}
function clearLink() {
  pendingLink = null;
  document.getElementById('linkBar').classList.remove('show');
  document.getElementById('linkPill').textContent = '';
}

/*  TEXTAREA  */
function autoResize(el) {
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 140) + 'px';
}
function onKey(e) {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendMsg(); }
}
async function waitForUploadsToSettle(maxMs = 600000) {
  const start = Date.now();
  while (pendingFiles.some(f => f.uploading)) {
    if (Date.now() - start > maxMs) return false;
    await new Promise(resolve => setTimeout(resolve, 120));
  }
  return true;
}
function doSuggest(text) {
  document.getElementById('msgInput').value = text;
  sendMsg();
}

/*  SEND MESSAGE  */
async function sendMsg() {
  const input = document.getElementById('msgInput');
  const text  = input.value.trim();
  if (!text && pendingFiles.length === 0 && !pendingLink) return;
  if (!requireAuth('chat with the assistant')) return;
  if (isGeneratingAnswer) return;

  isGeneratingAnswer = true;
  cancelGenerationRequested = false;
  currentAskAbortController = null;
  setAskUiBusy(true);

  try {
    const linkForRequest = pendingLink;
    const area = document.getElementById('chatArea');

    // On first message in a session, clear welcome and create history entry
    if (!chatStarted) {
      area.innerHTML = '';
      chatStarted = true;
      // Build session title from first message or document name
      const initialDocNames = pendingFiles
        .map(f => String(f.name || '').trim())
        .filter(Boolean);
      const lastDocName = initialDocNames.length ? initialDocNames[initialDocNames.length - 1] : null;
      const title = text
        ? (text.length > 40 ? text.slice(0,38)+'...' : text)
        : (lastDocName ? 'Chat with ' + lastDocName : 'New session');
      try {
        const createdId = await createSession(title, initialDocNames);
        if (!createdId) {
          throw new Error('Could not create session');
        }
      } catch (err) {
        showToast(err.message || 'Could not create chat session', 'ERR');
        newChat();
        return;
      }
    }

    // Attachment HTML
    let attHTML = '';
    if (linkForRequest) {
      const shownLink = linkForRequest.length > 48 ? linkForRequest.slice(0,48) + '...' : linkForRequest;
      attHTML += `<div class="b-file">[LINK] <span style="font-size:12.5px">${escapeHtml(shownLink)}</span></div>`;
    }
    pendingFiles.forEach((f) => {
      attHTML += `<div class="b-file">${kindBadge(f.kind)} <span style="font-size:12.5px">${escapeHtml(String(f.name || ''))}</span></div>`;
    });

    // User row
    appendUserMessage(text, { attachmentsHtml: attHTML });
    const userMessageForHistory = text || (pendingFiles.length || linkForRequest ? '[Uploaded content]' : '');
    if (activeSessionId && userMessageForHistory) {
      try {
        await apiStoreChatMessage(activeSessionId, 'user', userMessageForHistory);
      } catch (err) {
        showToast(err.message || 'Unable to save user message', 'ERR');
      }
    }

    // Reset input state
    input.value = ''; input.style.height = 'auto';
    clearLink();
    ensureGenerationNotCancelled();

    // Typing indicator
    const tRow = document.createElement('div');
    tRow.className = 'msg-row ai';
    tRow.innerHTML = `
      <div class="msg-av ai-av"><img src="${OWL_LOGO_SRC}" alt="Owl" class="msg-av-logo"></div>
      <div class="msg-body">
        <div class="msg-name">RAG Teaching Assistant</div>
        <div class="bubble a typing-bubble">
          <div class="typing-dots">
            <div class="t-dot"></div><div class="t-dot"></div><div class="t-dot"></div>
          </div>
        </div>
      </div>`;
    area.appendChild(tRow);
    activeTypingRow = tRow;
    area.scrollTop = area.scrollHeight;

    try {
      const settled = await waitForUploadsToSettle();
      ensureGenerationNotCancelled();
      if (!settled || pendingFiles.some(f => f.uploading)) {
        tRow.remove();
        const busyText = 'Upload is still processing. Please wait for completion, then ask your question.';
        if (!text) {
          appendAiMessage(busyText);
        }
        showToast('Upload is still processing. Please wait.', '...');
        return;
      }

      // Ensure all pending files are uploaded before asking.
      const notUploaded = pendingFiles.filter(f => !f.uploaded && !f.uploading && f.file);
      if (notUploaded.length) {
        await uploadPendingFiles(notUploaded.map(f => f.file));
        ensureGenerationNotCancelled();
      }

      const pendingDocNames = pendingFiles
        .map(f => String(f.name || '').trim())
        .filter(Boolean);
      if (pendingDocNames.length) {
        await upsertActiveSessionDocNames(pendingDocNames);
        ensureGenerationNotCancelled();
      }

      // If only upload action happened without a question.
      if (!text) {
        tRow.remove();
        const ingestReply = 'Your content has been ingested. Ask a question to get an answer.';
        appendAiMessage(ingestReply);
        if (activeSessionId) {
          try {
            await apiStoreChatMessage(activeSessionId, 'assistant', ingestReply);
          } catch (_) {}
        }
        pendingFiles = [];
        renderChips();
        await fetchSessionsFromServer();
        return;
      }

      const scopedDocuments = mergeDocNames(
        getActiveSessionDocNames(),
        pendingDocNames
      );
      const scopedDocument = scopedDocuments.length ? scopedDocuments : null;

      currentAskAbortController = new AbortController();
      const result = await apiAsk(text, scopedDocument, currentAskAbortController.signal);
      currentAskAbortController = null;
      ensureGenerationNotCancelled();
      tRow.remove();
      const answerText = sanitizeAssistantText(result.answer || 'No answer returned.');
      appendAiMessage(answerText);
      if (activeSessionId) {
        try {
          await apiStoreChatMessage(activeSessionId, 'assistant', answerText);
        } catch (_) {}
      }
      pendingFiles = [];
      renderChips();
      await fetchSessionsFromServer();
    } catch (err) {
      currentAskAbortController = null;
      if (isAbortError(err)) {
        return;
      }
      tRow.remove();
      const failText = 'Request failed. Check backend server and try again.';
      appendAiMessage(failText);
      if (activeSessionId) {
        try {
          await apiStoreChatMessage(activeSessionId, 'assistant', failText);
        } catch (_) {}
      }
      showToast(err.message || 'Request failed', 'ERR');
    }
  } finally {
    isGeneratingAnswer = false;
    cancelGenerationRequested = false;
    currentAskAbortController = null;
    if (activeTypingRow && activeTypingRow.parentNode) {
      activeTypingRow.remove();
    }
    activeTypingRow = null;
    setAskUiBusy(false);
  }
}

async function apiAsk(question, document = null, signal = null) {
  const res = await fetch('/ask', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question, document }),
    signal
  });

  if (res.status === 401) {
    await refreshAuthStatus();
    openModal('login');
    throw new Error('Sign in to continue.');
  }

  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || 'Ask request failed');
  }
  return data;
}

function appendAiMessage(text, options = {}) {
  const area = document.getElementById('chatArea');
  const id = 'msg-' + Date.now();
  const cleanText = sanitizeAssistantText(text);

  const aRow = document.createElement('div');
  aRow.className = 'msg-row ai';
  const renderedAnswer = renderAnswerContent(cleanText, id);
  aRow.innerHTML = `
    <div class="msg-av ai-av"><img src="${OWL_LOGO_SRC}" alt="Owl" class="msg-av-logo"></div>
    <div class="msg-body">
      <div class="msg-name">RAG Teaching Assistant</div>
      <div class="bubble a" id="${id}">
        ${renderedAnswer}
      </div>
      <div class="b-actions">
        <button class="a-btn icon-only" onclick="copyMsg('${id}',this)" title="Copy" aria-label="Copy">
          <svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>
        </button>
      </div>
    </div>`;
  area.appendChild(aRow);
  area.scrollTop = area.scrollHeight;
}

function renderAnswerContent(text, msgId) {
  const raw = String(text || '');
  const fenceRe = /```([\w-]+)?\n?([\s\S]*?)```/g;

  let html = '';
  let last = 0;
  let idx = 0;
  let m;

  while ((m = fenceRe.exec(raw)) !== null) {
    const plain = raw.slice(last, m.index);
    if (plain) html += formatAnswerText(plain);

    const lang = (m[1] || '').toLowerCase();
    const code = (m[2] || '').trim();
    const isDiagram = /(diagram|mermaid|flowchart|sequence|graph|uml)/i.test(lang);
    const label = isDiagram ? 'Diagram' : 'Code';
    const codeId = `${msgId}-code-${idx++}`;

    html += `
      <div class="code-block">
        <div class="code-head">
          <span>${label}${lang && !isDiagram ? ` (${lang})` : ''}</span>
          <button class="code-copy-btn icon-only" onclick="copyCodeById('${codeId}', this)" title="Copy code" aria-label="Copy code">
            <svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>
          </button>
        </div>
        <pre class="code-box"><code id="${codeId}">${escapeHtml(code)}</code></pre>
      </div>
    `;

    last = fenceRe.lastIndex;
  }

  const tail = raw.slice(last);
  if (tail) html += formatAnswerText(tail);

  return html;
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function formatAnswerText(text) {
  // Escape HTML and preserve line breaks so structured output is visible.
  let escaped = escapeHtml(text);

  // Ensure section headings are separated even if model returns compact text.
  let firstHeadingApplied = false;
  ANSWER_HEADINGS.forEach((h) => {
    const safe = h.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`\\s*${safe}\\s*`, 'gi');
    escaped = escaped.replace(re, () => {
      if (!firstHeadingApplied) {
        firstHeadingApplied = true;
        return `<strong>${h}</strong><br>`;
      }
      return `<br><br><strong>${h}</strong><br>`;
    });
  });

  // Normalize bullet marker.
  escaped = escaped.replace(/\u2022\s*/g, '<br>- ');

  escaped = escaped.replace(/\r?\n/g, '<br>');
  // Remove accidental leading empty lines at start of answer.
  escaped = escaped.replace(/^(?:\s*<br>\s*)+/, '');
  return escaped;
}

function copyCodeById(codeId, btn) {
  const el = document.getElementById(codeId);
  if (!el) return;
  navigator.clipboard.writeText(el.innerText).then(() => {
    const iconOnly = btn && btn.classList.contains('icon-only');
    if (iconOnly) {
      const old = btn.innerHTML;
      btn.innerHTML = `<svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>`;
      btn.classList.add('copied');
      setTimeout(() => {
        btn.innerHTML = old;
        btn.classList.remove('copied');
      }, 1200);
      return;
    }

    const old = btn.innerText;
    btn.innerText = 'Copied';
    setTimeout(() => { btn.innerText = old; }, 1200);
  });
}

function copyMsg(id, btn) {
  const el = document.getElementById(id);
  if (!el) return;
  navigator.clipboard.writeText(el.innerText).then(() => {
    const iconOnly = btn && btn.classList.contains('icon-only');
    if (iconOnly) {
      const old = btn.innerHTML;
      btn.innerHTML = `<svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>`;
      btn.classList.add('copied');
      showToast('Copied to clipboard!', 'OK');
      setTimeout(() => {
        btn.innerHTML = old;
        btn.classList.remove('copied');
      }, 1200);
      return;
    }

    btn.innerHTML = `<svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg> Copied!`;
    btn.classList.add('copied');
    showToast('Copied to clipboard!', 'OK');
    setTimeout(() => {
      btn.innerHTML = `<svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg> Copy`;
      btn.classList.remove('copied');
    }, 2500);
  });
}

function decodeUserQuestion(encodedText) {
  try {
    return decodeURIComponent(String(encodedText || ''));
  } catch (_) {
    return String(encodedText || '');
  }
}

function copyUserQuestion(encodedText, btn) {
  const text = decodeUserQuestion(encodedText);
  if (!text.trim()) return;
  navigator.clipboard.writeText(text).then(() => {
    if (!btn) return;
    const iconOnly = btn.classList.contains('icon-only');
    const old = btn.innerHTML;
    btn.innerHTML = iconOnly
      ? `<svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg>`
      : `<svg width="11" height="11" fill="none" stroke="currentColor" stroke-width="2.5" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg> Copied`;
    btn.classList.add('copied');
    setTimeout(() => {
      btn.innerHTML = old;
      btn.classList.remove('copied');
    }, 1200);
  });
}

function editUserQuestion(encodedText) {
  const text = decodeUserQuestion(encodedText);
  const input = document.getElementById('msgInput');
  if (!input) return;
  input.value = text;
  autoResize(input);
  input.focus();
  const len = input.value.length;
  input.setSelectionRange(len, len);
}

/*  NEW CHAT / SIDEBAR  */
function newChat() {
  chatStarted = false;
  kbDocs = [];
  clearLink();
  pendingFiles = []; renderChips();
  updateRAGStatus();
  activeSessionId = null;
  renderHistory();
  document.getElementById('msgInput').value = '';
  renderWelcomeScreen();
  if (window.matchMedia('(max-width: 960px)').matches) {
    closeSidebar();
  }
}

/*  MODAL  */
function toggleForgotPassword() {
  window.location.href = '/forgot-password';
}

function openModal(mode = 'login') {
  modalMode = mode === 'signup' ? 'signup' : 'login';
  updateModal();
  document.getElementById('mOverlay').classList.add('open');
  initGoogleSignIn();
  renderGoogleButton('gsiButtonModal');
}
function closeModal()  { document.getElementById('mOverlay').classList.remove('open'); }
function mOvClick(e)   { if (e.target === document.getElementById('mOverlay')) closeModal(); }
function toggleModal() {
  modalMode = modalMode === 'login' ? 'signup' : 'login';
  updateModal();
  renderGoogleButton('gsiButtonModal');
}
function updateModal() {
  const isLogin = modalMode === 'login';
  const t = document.getElementById('mTitle');
  const s = document.getElementById('mSub');
  const name = document.getElementById('mName');
  const email = document.getElementById('mEmail');
  const pass = document.getElementById('mPass');
  const btn = document.getElementById('mBtn');
  const sw = document.getElementById('mSwitch');
  const forgotWrap = document.getElementById('mForgotWrap');

  if (t) t.textContent = isLogin ? 'Welcome back' : 'Create account';
  if (s) s.textContent = isLogin
    ? 'Sign in to access your RAG Based AI Teaching Assistant.'
    : 'Create an account and start using your AI Teaching Assistant.';
  if (name) {
    name.style.display = isLogin ? 'none' : 'block';
    if (isLogin) name.value = '';
  }
  if (email) email.placeholder = 'Email address';
  if (pass) pass.placeholder = isLogin ? 'Password' : 'Create password (min 8 chars)';
  if (btn) btn.textContent = isLogin ? 'Log In' : 'Sign Up';
  if (sw) {
    sw.innerHTML = isLogin
      ? "No account? <a onclick=\"toggleModal()\">Sign up free</a>"
      : "Already have an account? <a onclick=\"toggleModal()\">Log in</a>";
  }
  if (forgotWrap) {
    forgotWrap.style.display = isLogin ? 'block' : 'none';
  }
}

function clearAuthInputs() {
  const name = document.getElementById('mName');
  const email = document.getElementById('mEmail');
  const pass = document.getElementById('mPass');
  if (name) name.value = '';
  if (email) email.value = '';
  if (pass) pass.value = '';
}

async function handleAuth() {
  const isLogin = modalMode === 'login';
  const nameEl = document.getElementById('mName');
  const emailEl = document.getElementById('mEmail');
  const passEl = document.getElementById('mPass');
  const btn = document.getElementById('mBtn');

  const name = (nameEl ? nameEl.value : '').trim();
  const email = (emailEl ? emailEl.value : '').trim().toLowerCase();
  const password = passEl ? passEl.value : '';

  if (!isLogin && name.length < 2) {
    showToast('Enter your full name (at least 2 characters).', 'ERR');
    return;
  }
  if (!isValidEmail(email)) {
    showToast('Enter a valid email address.', 'ERR');
    return;
  }
  if (!password || password.length < 8) {
    showToast('Password must be at least 8 characters.', 'ERR');
    return;
  }

  const endpoint = isLogin ? '/auth/login' : '/auth/signup';
  const payload = isLogin ? { email, password } : { name, email, password };
  const defaultLabel = isLogin ? 'Log In' : 'Sign Up';

  if (btn) {
    btn.disabled = true;
    btn.textContent = isLogin ? 'Logging in...' : 'Creating account...';
  }

  try {
    const res = await fetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (data.error) throw new Error(data.error);
      throw new Error(await readApiError(res, 'Authentication failed'));
    }

    if (!isLogin && data && data.verification_required) {
      clearAuthInputs();
      modalMode = 'login';
      updateModal();
      showToast(data.message || 'Account created. Verify your email before login.', 'OK');
      return;
    }

    setAuthUi(data.user || null);
    try {
      await fetchSessionsFromServer();
    } catch (histErr) {
      showToast(histErr.message || 'Unable to sync chat history', 'ERR');
    }
    clearAuthInputs();
    closeModal();
    showToast(isLogin ? 'Logged in successfully.' : 'Account created successfully.', 'OK');
  } catch (err) {
    showToast(err.message || 'Authentication failed', 'ERR');
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = defaultLabel;
    }
  }
}

async function resendVerificationEmail() {
  const emailEl = document.getElementById('mEmail');
  const email = (emailEl ? emailEl.value : '').trim().toLowerCase();
  if (!isValidEmail(email)) {
    showToast('Enter your email first, then click resend.', 'ERR');
    return;
  }

  try {
    const res = await fetch('/auth/resend-verification', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (data.error) throw new Error(data.error);
      throw new Error(await readApiError(res, 'Unable to resend verification email'));
    }
    showToast(data.message || 'Verification email sent.', 'OK');
  } catch (err) {
    showToast(err.message || 'Unable to resend verification email', 'ERR');
  }
}

async function logoutUser(evt) {
  if (evt && typeof evt.stopPropagation === 'function') evt.stopPropagation();
  if (evt && typeof evt.preventDefault === 'function') evt.preventDefault();
  closeProfileMenus();
  closeSettingsMenu();
  try {
    await fetch('/auth/logout', { method: 'POST' });
  } catch (_) {
    // Ignore logout transport errors; local state is still cleared.
  }
  setAuthUi(null);
  newChat();
  closeModal();
  showToast('Signed out.', 'OK');
}

/*  TOAST  */
function showToast(msg, icon) {
  const t = document.getElementById('toast');
  document.getElementById('toastMsg').textContent = msg;
  document.getElementById('toastIcon').textContent = icon || 'OK';
  t.classList.add('show');
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove('show'), 3000);
}

// ================= SIDEBAR TOGGLE =================

function toggleSidebar() {
  const sidebar = document.querySelector('.sidebar');
  const overlay = document.getElementById('sidebarOverlay');
  const isMobile = window.matchMedia('(max-width: 960px)').matches;

  if (isMobile) {
    const willOpen = !sidebar.classList.contains('is-open');
    sidebar.classList.toggle('is-open', willOpen);
    if (overlay) overlay.classList.toggle('is-open', willOpen);
    return;
  }

  sidebar.classList.toggle('collapsed');
}

function closeSidebar() {
  const sidebar = document.querySelector('.sidebar');
  const overlay = document.getElementById('sidebarOverlay');
  sidebar.classList.remove('is-open');
  if (overlay) overlay.classList.remove('is-open');
  closeSettingsMenu();
  closeProfileMenus();
}

window.addEventListener('resize', () => {
  const isMobile = window.matchMedia('(max-width: 960px)').matches;
  if (!isMobile) {
    closeSidebar();
  }
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    closeSidebar();
    closeProfileMenus();
    closeSettingsMenu();
  }
});

document.addEventListener('click', (e) => {
  const sidebarWrap = document.getElementById('sidebarProfileWrap');
  const navWrap = document.getElementById('navProfileWrap');
  const settingsWrap = document.getElementById('settingsWrap');
  const clickInProfile = (sidebarWrap && sidebarWrap.contains(e.target)) || (navWrap && navWrap.contains(e.target));
  const clickInSettings = settingsWrap && settingsWrap.contains(e.target);

  if (!clickInProfile) closeProfileMenus();
  if (!clickInSettings) closeSettingsMenu();
});

// Keep inline HTML onclick handlers stable.
window.toggleSidebar = toggleSidebar;
window.closeSidebar = closeSidebar;
window.toggleProfileMenu = toggleProfileMenu;
window.manageProfile = manageProfile;
window.toggleSettingsMenu = toggleSettingsMenu;
window.contactUs = contactUs;
window.aboutApp = aboutApp;
window.handleSendButtonClick = handleSendButtonClick;
window.openModal = openModal;
window.toggleModal = toggleModal;
window.handleAuth = handleAuth;
window.resendVerificationEmail = resendVerificationEmail;
window.toggleForgotPassword = toggleForgotPassword;
window.logout = logoutUser;
window.logoutUser = logoutUser;

document.addEventListener('DOMContentLoaded', async () => {
  renderHistory();
  updateRAGStatus();
  renderWelcomeScreen();
  ['sidebarLogoutMenuBtn', 'navLogoutMenuBtn'].forEach((id) => {
    const btn = document.getElementById(id);
    if (!btn) return;
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      logoutUser(e);
    });
  });
  ['mName', 'mEmail', 'mPass'].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        handleAuth();
      }
    });
  });
  const user = await refreshAuthStatus();
  if (user) {
    try {
      await fetchSessionsFromServer();
    } catch (err) {
      showToast(err.message || 'Unable to load chat history', 'ERR');
    }
  }
  initGoogleSignIn();
});

