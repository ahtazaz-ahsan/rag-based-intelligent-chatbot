/* ═══════════════════════════════════════════════════════════
   HU CS & IT Knowledge Engine — Chat JS
   ═══════════════════════════════════════════════════════════ */

'use strict';

// ── State ─────────────────────────────────────────────────────────────────────
let currentChat = window.INIT.currentChat || 'New Chat';
let sessions    = window.INIT.sessions    || ['New Chat'];
let isThinking  = false;
let msgIndex    = 0; // track number of message rows rendered

// ── DOM refs ──────────────────────────────────────────────────────────────────
const messagesEl   = document.getElementById('messages');
const welcomeWrap  = document.getElementById('welcomeWrap');
const typingRow    = document.getElementById('typingRow');
const chatViewport = document.getElementById('chatViewport');
const queryInput   = document.getElementById('queryInput');
const sendBtn      = document.getElementById('sendBtn');
const chatListEl   = document.getElementById('chatList');
const userNameEl   = document.getElementById('userName');
const userAvatar   = document.getElementById('userAvatar');
const greetingEl   = document.getElementById('greetingText');

// ── Init ──────────────────────────────────────────────────────────────────────
// NOTE: this used to be an IIFE that ran immediately at this point in the file,
// but it calls loadSuggestionChips() -> references CHIP_SETS, which is a const
// declared further down. That threw "Cannot access 'CHIP_SETS' before
// initialization" on every page load (a JS temporal-dead-zone ReferenceError),
// which aborted the rest of this script's top-level execution and is the real
// cause behind buttons "not working" intermittently. Fix: declare init() here,
// but only invoke it at the very end of the file, after every const/function
// it depends on has been declared.
function init(){
  const u = window.INIT.username || '';
  if(userNameEl) userNameEl.textContent = u;
  if(userAvatar) userAvatar.textContent = u.charAt(0).toUpperCase() || 'U';
  if(greetingEl) greetingEl.textContent = `${window.INIT.greeting}, ${cap(u)}!`;

  const saved = localStorage.getItem('hu-theme') || 'slate';
  applyTheme(saved, true);
  const thSel = document.getElementById('themeSelect');
  if(thSel) thSel.value = saved;

  const len = localStorage.getItem('hu-length') || 6;
  const src = localStorage.getItem('hu-sources') || 8;
  document.getElementById('lengthSlider').value  = len;
  document.getElementById('sourcesSlider').value = src;
  document.getElementById('lengthVal').textContent  = len;
  document.getElementById('sourcesVal').textContent = src;

  renderChatList();
  loadSuggestionChips();
}

// ── Helpers ───────────────────────────────────────────────────────────────────
function cap(s){ return s ? s.charAt(0).toUpperCase() + s.slice(1) : s }

function autoResize(el){
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight, 160) + 'px';
}

function scrollToBottom(){
  requestAnimationFrame(()=>{
    chatViewport.scrollTop = chatViewport.scrollHeight;
  });
}

function setWelcome(show){
  welcomeWrap.style.display = show ? 'flex' : 'none';
}

// ── Theme ─────────────────────────────────────────────────────────────────────
function applyTheme(name, skipSave){
  document.documentElement.setAttribute('data-theme', name);
  if(!skipSave) localStorage.setItem('hu-theme', name);
}

// ── Sidebar ───────────────────────────────────────────────────────────────────
function toggleSidebar(){
  if(window.innerWidth <= 768){
    document.body.classList.toggle('sidebar-open');
  } else {
    document.body.classList.toggle('sidebar-collapsed');
  }
}

// ── Render chat list with delete & clear buttons ──────────────────────────────
function renderChatList(){
  chatListEl.innerHTML = '';
  sessions.forEach(key => {
    const div = document.createElement('div');
    div.className = 'chat-item' + (key === currentChat ? ' active' : '');
    div.onclick = (e) => {
      if(e.target.closest('.chat-action-btn')) return;
      switchChat(key);
    };

    const label = document.createElement('span');
    label.className = 'chat-item-label';
    label.textContent = key;
    div.appendChild(label);

    const actions = document.createElement('div');
    actions.className = 'chat-item-actions';

    // Clear messages button
    const clearBtn = document.createElement('button');
    clearBtn.className = 'chat-action-btn clear-btn';
    clearBtn.title = 'Clear messages';
    clearBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 01-2 2H8a2 2 0 01-2-2L5 6"/></svg>`;
    clearBtn.onclick = (e) => { e.stopPropagation(); confirmClearChatFor(key); };
    actions.appendChild(clearBtn);

    // Delete chat button
    const delBtn = document.createElement('button');
    delBtn.className = 'chat-action-btn';
    delBtn.title = 'Delete chat';
    delBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;
    delBtn.onclick = (e) => { e.stopPropagation(); confirmDeleteChat(key); };
    actions.appendChild(delBtn);

    div.appendChild(actions);
    chatListEl.appendChild(div);
  });
}

// ── Switch chat ───────────────────────────────────────────────────────────────
async function switchChat(key){
  if(key === currentChat) return;
  const res  = await fetch('/api/switch_chat', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({chat_key: key})
  });
  const data = await res.json();
  if(!data.ok) return;
  currentChat = key;
  msgIndex = 0;
  renderChatList();
  messagesEl.innerHTML = '';
  data.history.forEach((m, i) => appendBubble(m.role, m.content, false, i));
  msgIndex = data.history.length;
  setWelcome(data.history.length === 0);
  scrollToBottom();
}

// ── New chat ──────────────────────────────────────────────────────────────────
async function newChat(){
  const res  = await fetch('/api/new_chat', {method:'POST'});
  const data = await res.json();
  if(!data.ok) return;
  currentChat = data.chat_key;
  sessions    = data.sessions;
  msgIndex    = 0;
  renderChatList();
  messagesEl.innerHTML = '';
  setWelcome(true);
  loadSuggestionChips();
  scrollToBottom();
}

// ── Clear chat (messages only, keep chat in list) ─────────────────────────────
let _clearTargetChat = null;

function confirmClearChat(){
  _clearTargetChat = currentChat;
  openModal('modalClearChat');
}

function confirmClearChatFor(key){
  _clearTargetChat = key;
  openModal('modalClearChat');
}

async function doClearChat(){
  closeModal('modalClearChat');
  const key = _clearTargetChat || currentChat;
  await fetch('/api/clear_chat', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({chat_key: key})
  });
  if(key === currentChat){
    messagesEl.innerHTML = '';
    msgIndex = 0;
    setWelcome(true);
    loadSuggestionChips();
  }
}

// ── Delete chat (removes from sidebar entirely) ───────────────────────────────
let _deleteTargetChat = null;

function confirmDeleteChat(key){
  _deleteTargetChat = key;
  document.getElementById('modalDeleteChatSub').textContent =
    `"${key}" and all its messages will be permanently deleted.`;
  document.getElementById('modalDeleteChatConfirm').onclick = doDeleteChat;
  openModal('modalDeleteChat');
}

async function doDeleteChat(){
  closeModal('modalDeleteChat');
  const key = _deleteTargetChat;
  if(!key) return;
  const res  = await fetch('/api/delete_chat', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({chat_key: key})
  });
  const data = await res.json();
  if(!data.ok) return;

  sessions    = data.sessions;
  currentChat = data.current_chat;
  msgIndex    = 0;
  renderChatList();

  // Load new current chat's history
  const res2  = await fetch('/api/switch_chat', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({chat_key: currentChat})
  });
  const data2 = await res2.json();
  messagesEl.innerHTML = '';
  if(data2.ok && data2.history){
    data2.history.forEach((m, i) => appendBubble(m.role, m.content, false, i));
    msgIndex = data2.history.length;
  }
  setWelcome(!data2.ok || data2.history.length === 0);
  if(!data2.ok || data2.history.length === 0) loadSuggestionChips();
  scrollToBottom();
}

// ── Delete individual message ─────────────────────────────────────────────────
let _deleteMsgIndex = null;

function confirmDeleteMsg(idx){
  _deleteMsgIndex = idx;
  document.getElementById('modalDeleteMsgConfirm').onclick = doDeleteMsg;
  openModal('modalDeleteMsg');
}

async function doDeleteMsg(){
  closeModal('modalDeleteMsg');
  const idx = _deleteMsgIndex;
  if(idx === null || idx === undefined) return;

  await fetch('/api/delete_message', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({chat_key: currentChat, msg_index: idx})
  });

  // Reload conversation from server
  const res  = await fetch('/api/switch_chat', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({chat_key: currentChat})
  });
  const data = await res.json();
  messagesEl.innerHTML = '';
  msgIndex = 0;
  if(data.ok && data.history){
    data.history.forEach((m, i) => appendBubble(m.role, m.content, false, i));
    msgIndex = data.history.length;
  }
  setWelcome(!data.ok || data.history.length === 0);
  scrollToBottom();
}

// ── Send message ──────────────────────────────────────────────────────────────
async function sendMessage(){
  const text = queryInput.value.trim();
  if(!text || isThinking) return;

  isThinking = true;
  sendBtn.disabled = true;
  queryInput.value = '';
  queryInput.style.height = 'auto';

  setWelcome(false);
  const userIdx = msgIndex;
  appendBubble('user', text, true, userIdx);
  msgIndex++;
  showTyping(true);
  scrollToBottom();

  const n_sources = parseInt(document.getElementById('sourcesSlider').value) || 8;

  try {
    const res  = await fetch('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({query: text, chat_key: currentChat, n_sources})
    });
    const data = await res.json();
    showTyping(false);

    if(data.error){
      appendBubble('bot', '⚠️ ' + data.error, true, msgIndex);
      msgIndex++;
    } else {
      appendBubble('bot', data.answer, true, msgIndex);
      msgIndex++;
      if(data.chat_key && data.chat_key !== currentChat){
        currentChat = data.chat_key;
      }
      if(data.sessions){
        sessions = data.sessions;
        renderChatList();
      }
      // Refresh suggestion chips after every response
      refreshSuggestions();
    }
  } catch(e) {
    showTyping(false);
    appendBubble('bot', '⚠️ Network error. Please check your connection.', true, msgIndex);
    msgIndex++;
  }

  isThinking = false;
  sendBtn.disabled = false;
  scrollToBottom();
  queryInput.focus();
}

// ── Append bubble (with delete button) ───────────────────────────────────────
function appendBubble(role, text, animate, histIdx){
  const row = document.createElement('div');
  row.className = 'msg-row ' + role;
  row.dataset.histIdx = histIdx;
  if(!animate) row.style.animation = 'none';

  if(role === 'bot'){
    const av = document.createElement('div');
    av.className = 'bot-avatar-sm';
    av.textContent = 'HU';
    row.appendChild(av);
  }

  const bubble = document.createElement('div');
  bubble.className = 'bubble ' + role;
  bubble.innerHTML = formatText(text);
  row.appendChild(bubble);

  // Delete button
  const delBtn = document.createElement('button');
  delBtn.className = 'msg-delete-btn';
  delBtn.title = 'Delete this message';
  delBtn.innerHTML = `<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;
  delBtn.onclick = () => confirmDeleteMsg(parseInt(row.dataset.histIdx));
  row.appendChild(delBtn);

  messagesEl.appendChild(row);
}

// ── Full Markdown renderer with semester accordions & tables ──────────────────
function formatText(raw) {
  // The backend tags every answer with an HTML comment so the frontend never
  // has to guess intent from heading text again:
  //   <!--RESPONSE_TYPE:timetable-->       → render as collapsible per-semester tables
  //   <!--RESPONSE_TYPE:scheme-->          → render as plain prose/bullets, no tables
  //   <!--RESPONSE_TYPE:general-->         → default markdown renderer
  //   <!--RESPONSE_TYPE:offered_courses--> → default markdown renderer (table of offered courses)
  const tagMatch = raw.match(/^<!--RESPONSE_TYPE:(timetable|scheme|general|offered_courses)-->\s*/);
  const responseType = tagMatch ? tagMatch[1] : null;
  const body = tagMatch ? raw.slice(tagMatch[0].length) : raw;

  if (responseType === 'timetable') {
    return renderTimetableResponse(body);
  }
  if (responseType === 'scheme') {
    return renderSchemeResponse(body);
  }
  if (responseType === 'general' || responseType === 'offered_courses') {
    return renderMarkdown(body);
  }

  // Fallback for any untagged/legacy message still in history: fall back to
  // the old heuristic so old chats don't break.
  const hasSemesterBlocks = /\*\*Semester\s+\d+\s*[—–-]/i.test(body) ||
                             /^Semester\s+\d+\s*[—–-]/im.test(body);
  if (hasSemesterBlocks) {
    return renderTimetableResponse(body);
  }
  return renderMarkdown(body);
}

/* ── Study scheme response: plain prose + bullet facts, no tables, no accordions ── */
function renderSchemeResponse(raw) {
  // Strip any stray Markdown table syntax the model might still emit, just in
  // case, by converting "| a | b | c |" rows into a bullet line instead of a
  // <table>. This guarantees scheme answers never render as table/dropdown UI.
  const lines = raw.split('\n');
  const converted = lines.map(line => {
    if (/^\s*\|.+\|\s*$/.test(line)) {
      // Skip markdown separator rows like |---|---|
      if (/^\s*\|[\s\-|:]+\|\s*$/.test(line)) return '';
      const cells = line.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim()).filter(Boolean);
      return '- ' + cells.join(' — ');
    }
    return line;
  });
  return renderMarkdown(converted.join('\n'));
}

/* ── Timetable response: split into semester accordion blocks ── */
function renderTimetableResponse(raw) {
  // Safety net: the model is asked to repeat the 📌 Source line inside every
  // semester block, but if it still only emits it once (e.g. after the last
  // block), grab that line up front so we can backfill it into every
  // accordion that's missing one. This guarantees each dropdown shows its
  // own source line regardless of model compliance.
  const allSourceLines = raw.match(/📌[^\n]*/g) || [];
  const fallbackSource = allSourceLines.length ? allSourceLines[allSourceLines.length - 1] : null;

  // Split on semester headings (keep the heading with the block)
  const semHeadingRe = /(?=\*\*Semester\s+\d+\s*[—–-]|\bSemester\s+\d+\s*[—–-])/gim;
  const parts = raw.split(semHeadingRe);

  let html = '';
  let introText = '';
  let semBlocks = [];

  parts.forEach(part => {
    part = part.trim();
    if (!part) return;
    if (/^(\*\*)?Semester\s+\d+\s*[—–-]/i.test(part)) {
      semBlocks.push(part);
    } else {
      introText += part + '\n';
    }
  });

  // Strip any stray top-level source line from the intro text (it belongs
  // inside the accordions, not floating outside them).
  introText = introText.replace(/📌[^\n]*/g, '').trim();

  // Render any intro text before the first semester block
  if (introText) {
    html += renderMarkdown(introText);
  }

  // Render each semester as an accordion
  semBlocks.forEach((block, idx) => {
    // Extract the heading line
    const lines = block.split('\n');
    let headingLine = lines[0].replace(/^\*\*/, '').replace(/\*\*$/, '').trim();
    // Remove trailing ** if bold wrapped
    headingLine = headingLine.replace(/\*\*/g, '').trim();

    // Extract semester number for badge
    const semMatch = headingLine.match(/Semester\s+(\d+)/i);
    const semNum = semMatch ? semMatch[1] : '?';

    // Season badge
    const isSpring = ['2','4','6','8'].includes(semNum);
    const season = isSpring ? 'Spring 2026' : 'Fall (TBD)';
    const seasonClass = isSpring ? 'badge-spring' : 'badge-fall';

    // Body = everything after the heading line
    let bodyMd = lines.slice(1).join('\n').trim();

    // Guarantee this block has its own source line: keep it if present,
    // otherwise backfill the fallback we found earlier.
    if (!/📌/.test(bodyMd) && fallbackSource) {
      bodyMd += `\n\n${fallbackSource}`;
    }

    const bodyHtml = renderMarkdown(bodyMd);

    // First semester open by default, rest closed
    const openAttr = idx === 0 ? 'open' : '';

    html += `
<details class="sem-accordion" ${openAttr}>
  <summary class="sem-summary">
    <span class="sem-chevron">▶</span>
    <span class="sem-title">${escHtml(headingLine)}</span>
    <span class="sem-badge ${seasonClass}">${season}</span>
  </summary>
  <div class="sem-body">${bodyHtml}</div>
</details>`;
  });

  return html;
}

/* ── Core Markdown → HTML renderer ── */
function renderMarkdown(md) {
  // Escape HTML first, then selectively unescape for our constructs
  // We'll work line-by-line for block elements, inline for spans

  const lines = md.split('\n');
  let html = '';
  let inTable = false;
  let tableHtml = '';
  let tableRowCount = 0;
  let inList = false;
  let listHtml = '';

  function flushTable() {
    if (inTable) {
      html += '<div class="tbl-wrap"><table class="md-table">' + tableHtml + '</table></div>';
      tableHtml = '';
      inTable = false;
      tableRowCount = 0;
    }
  }
  function flushList() {
    if (inList) {
      html += '<ul class="md-list">' + listHtml + '</ul>';
      listHtml = '';
      inList = false;
    }
  }

  lines.forEach(line => {
    // Horizontal rule
    if (/^\s*---+\s*$/.test(line)) {
      flushTable(); flushList();
      // suppress --- between semester blocks (they are visual separators already handled)
      return;
    }

    // Table row detection: starts and ends with |
    if (/^\s*\|.+\|\s*$/.test(line)) {
      flushList();
      // Skip separator rows like |---|---|
      if (/^\s*\|[\s\-|:]+\|\s*$/.test(line)) {
        inTable = true; // mark we're in table but skip separator
        return;
      }
      inTable = true;
      const cells = line.trim().replace(/^\||\|$/g, '').split('|');
      const tag = tableRowCount === 0 ? 'th' : 'td';
      const cellsHtml = cells.map(c =>
        `<${tag}>${inlineMarkdown(c.trim())}</${tag}>`
      ).join('');
      tableHtml += `<tr>${cellsHtml}</tr>`;
      tableRowCount++;
      return;
    }

    // Flush table if we hit a non-table line
    if (inTable) flushTable();

    // Bullet list
    if (/^\s*[*\-]\s+/.test(line)) {
      inList = true;
      const content = line.replace(/^\s*[*\-]\s+/, '');
      listHtml += `<li>${inlineMarkdown(content)}</li>`;
      return;
    }
    if (inList) flushList();

    // Headings
    if (/^#{1,3}\s/.test(line)) {
      const level = line.match(/^(#{1,3})/)[1].length;
      const content = line.replace(/^#{1,3}\s+/, '');
      html += `<h${level + 2} class="md-h${level}">${inlineMarkdown(content)}</h${level + 2}>`;
      return;
    }

    // Source line (📌)
    if (line.startsWith('📌')) {
      html += `<div class="md-source">${inlineMarkdown(line)}</div>`;
      return;
    }

    // Empty line or standalone asterisks → paragraph break / skip
    if (line.trim() === '' || /^\*{1,3}$/.test(line.trim())) {
      html += '<div class="md-spacer"></div>';
      return;
    }

    // Regular paragraph
    html += `<p class="md-p">${inlineMarkdown(line)}</p>`;
  });

  flushTable();
  flushList();
  return html;
}

/* ── Inline Markdown: bold, italic, code, escape HTML ── */
function inlineMarkdown(text) {
  return escHtml(text)
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    .replace(/`(.+?)`/g, '<code class="md-code">$1</code>');
}

function escHtml(s) {
  return s.replace(/&/g,'&amp;')
          .replace(/</g,'&lt;')
          .replace(/>/g,'&gt;')
          .replace(/"/g,'&quot;');
}

// ── Typing indicator ──────────────────────────────────────────────────────────
function showTyping(on){
  typingRow.style.display = on ? 'flex' : 'none';
  if(on) scrollToBottom();
}

// ── Suggestion chips (context-aware rotating list) ────────────────────────────
const CHIP_SETS = [
  // Courses & Timetable
  [
    "What courses are in BSCS Semester 8?",
    "How many credit hours can I take this semester?",
    "Who teaches Compiler Construction?",
    "What are the BSSE 8th semester courses?",
    "What is the max credit hours in last semester?",
    "Who teaches Database Systems in Sem 2?",
  ],
  // Exams & Academic Rules
  [
    "What is the attendance rule?",
    "How is CGPA calculated?",
    "What happens if I miss the final exam?",
    "How is FYP evaluated?",
    "What are the grading policies at HU?",
    "Can I improve my grade after failing?",
  ],
  // Hostel
  [
    "What are hostel gate timings?",
    "Hostel visiting hours for girls hostel?",
    "How do I apply for hostel accommodation?",
    "What items are prohibited in hostel?",
    "What is the hostel mess system?",
    "What is the hostel fine for rule violations?",
  ],
  // Transport & Internship
  [
    "How do I apply for university transport?",
    "What are the transport routes available?",
    "What are the internship rules?",
    "Internship report format?",
    "How long is the internship period?",
    "What is the transport fee structure?",
  ],
];

function loadSuggestionChips(){
  // Pick a random chip set each time for variety
  const set = CHIP_SETS[Math.floor(Math.random() * CHIP_SETS.length)];
  // Show 4 chips max for clean UI
  renderChips(set.slice(0, 4));
}

function renderChips(chips){
  const chipsEl = document.getElementById('suggestionChips');
  if(!chipsEl) return;
  chipsEl.innerHTML = '';
  chips.forEach(chip => {
    const btn = document.createElement('button');
    btn.className = 'chip';
    btn.textContent = chip;
    btn.onclick = () => sendChip(btn);
    chipsEl.appendChild(btn);
  });
}

function sendChip(btn){
  queryInput.value = btn.textContent;
  sendMessage();
}

// Refresh suggestion chips after each bot response (AI-powered or fallback to rotating set)
async function refreshSuggestions(){
  try {
    const res = await fetch('/api/suggestions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({chat_key: currentChat})
    });
    const data = await res.json();
    if(data.ok && data.suggestions && data.suggestions.length){
      renderChips(data.suggestions);
      return;
    }
  } catch(e) { /* fallback */ }
  // Fallback: rotate to next chip set
  const setIdx = Math.floor(Math.random() * CHIP_SETS.length);
  renderChips(CHIP_SETS[setIdx].slice(0, 4));
}

// ── Key handler ───────────────────────────────────────────────────────────────
function handleKey(e){
  if(e.key === 'Enter' && !e.shiftKey){
    e.preventDefault();
    sendMessage();
  }
}

// ── Logout ────────────────────────────────────────────────────────────────────
async function doLogout(){
  await fetch('/api/logout', {method:'POST'});
  window.location = '/login';
}

// ── Slider persistence ────────────────────────────────────────────────────────
document.getElementById('lengthSlider').addEventListener('change', function(){
  localStorage.setItem('hu-length', this.value);
});
document.getElementById('sourcesSlider').addEventListener('change', function(){
  localStorage.setItem('hu-sources', this.value);
});

// ── Modal helpers ─────────────────────────────────────────────────────────────
function openModal(id){ document.getElementById(id).classList.add('show'); }
function closeModal(id){ document.getElementById(id).classList.remove('show'); }

// Close modal on overlay click
document.querySelectorAll('.modal-overlay').forEach(overlay => {
  overlay.addEventListener('click', e => {
    if(e.target === overlay) overlay.classList.remove('show');
  });
});

// ── Run init now that every const/function above is fully declared ───────────
init();
