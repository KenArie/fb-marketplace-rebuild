// FB Marketplace Dashboard - Main JS (WebSocket powered)
// 1 WebSocket connection for ALL real-time events

// Toast notification
function showToast(message, type = 'info') {
  const toast = document.createElement('div');
  toast.className = `toast toast-${type}`;
  toast.textContent = message;
  document.body.appendChild(toast);
  setTimeout(() => toast.remove(), 5000);
}

// ===== Notification Bell =====
document.getElementById('notif-btn')?.addEventListener('click', async () => {
  const dropdown = document.getElementById('notif-dropdown');
  dropdown.classList.toggle('hidden');
  if (!dropdown.classList.contains('hidden')) {
    await loadNotifications();
  }
});

async function loadNotifications() {
  try {
    const res = await fetch('/api/notifications?unread_only=false&limit=20');
    const notifications = await res.json();
    renderNotifications(notifications);
  } catch (err) {
    console.error('Failed to load notifications:', err);
  }
}

function renderNotifications(notifications) {
  const container = document.getElementById('notif-list');
  if (!container) return;

  if (!notifications.length) {
    container.innerHTML = '<div class="p-4 text-center text-slate-400 text-sm">Tidak ada notifikasi</div>';
    return;
  }

  container.innerHTML = notifications.map(n => `
    <div class="p-3 hover:bg-slate-50 border-b border-slate-100 ${n.read ? '' : 'bg-blue-50'}" data-notif-id="${n.id}">
      <div class="flex items-start gap-3">
        <div class="w-2 h-2 mt-2 rounded-full ${notifColor(n.type)}"></div>
        <div class="flex-1 min-w-0">
          <div class="font-medium text-slate-800">${esc(n.title)}</div>
          <div class="text-sm text-slate-600">${esc(n.message)}</div>
          <div class="text-xs text-slate-400 mt-1">${n.account ? '👤 ' + esc(n.account) + ' • ' : ''}${timeAgo(n.timestamp)}</div>
        </div>
        ${n.read ? '' : `<button onclick="markNotifRead('${n.id}')" class="text-xs text-blue-600 hover:underline">Tandai dibaca</button>`}
      </div>
    </div>
  `).join('');
}

function notifColor(type) {
  const map = { success: 'bg-green-500', warning: 'bg-yellow-500', error: 'bg-red-500' };
  return map[type] || 'bg-blue-500';
}

async function markNotifRead(id) {
  try {
    await fetch(`/api/notifications/${id}/read`, { method: 'POST' });
    document.querySelector(`[data-notif-id="${id}"]`)?.classList.remove('bg-blue-50');
  } catch (err) { console.error(err); }
}

async function markAllNotifRead() {
  try {
    await fetch('/api/notifications/mark-all-read', { method: 'POST' });
    await loadNotifications();
  } catch (err) { console.error(err); }
}

// ===== Live Logs =====
function addLog(level, account, message) {
  const container = document.getElementById('log-entries');
  if (!container) return;
  const time = new Date().toLocaleTimeString();
  const entry = document.createElement('div');
  entry.className = `log-${level}`;
  entry.textContent = `[${time}] [${level.toUpperCase()}] [${account || '-'}] ${message}`;
  container.appendChild(entry);
  container.scrollTop = container.scrollHeight;
}

// Log panel toggle
document.getElementById('log-toggle')?.addEventListener('click', () => {
  document.getElementById('log-content').classList.toggle('hidden');
});
document.getElementById('log-collapse')?.addEventListener('click', () => {
  document.getElementById('log-content').classList.add('hidden');
});
document.getElementById('log-clear')?.addEventListener('click', () => {
  const el = document.getElementById('log-entries');
  if (el) el.innerHTML = '<div class="text-slate-500 italic">Logs cleared.</div>';
});

// ===== WebSocket Event Handlers =====
// Connect to unified WebSocket - 1 connection for everything

let logBuffer = [];
let wsReady = false;

// Initialize global WebSocket client
window.wsClient = new WSClient('/ws/events');
wsClient.connect();

// Handle logs from WebSocket
function onWSLog(data) {
  const panel = document.getElementById('log-content');
  if (panel && !panel.classList.contains('hidden')) {
    addLog(data.level, data.account, data.message);
  } else {
    logBuffer.push(data);
    if (logBuffer.length > 200) logBuffer = logBuffer.slice(-100);
  }
}

// Handle notifications from WebSocket
function onWSNotification(data) {
  showToast(data.message, data.type);
  const dropdown = document.getElementById('notif-dropdown');
  if (dropdown && !dropdown.classList.contains('hidden')) {
    loadNotifications();
  }
  if (data.sound && Notification.permission === 'granted') {
    new Notification(data.title, { body: data.message });
  }
}

// Handle generic events (upload progress, listing refresh, etc.)
function onWSEvent(channel, data) {
  // Dispatch to page-specific handlers
  const event = new CustomEvent('ws-event', { detail: { channel, data } });
  document.dispatchEvent(event);
}

// Register handlers when WebSocket connects
function setupWSHandlers() {
  wsClient.on('log', onWSLog);
  wsClient.on('notification', onWSNotification);
  wsClient.on('connected', () => {
    wsReady = true;
    // Flush log buffer
    logBuffer.forEach(entry => addLog(entry.level, entry.account, entry.message));
    logBuffer = [];
  });
  wsClient.on('disconnected', () => {
    wsReady = false;
  });

  // Listen for generic events (event:channel pattern)
  const originalOn = wsClient.on.bind(wsClient);
  // Generic event handler is handled by the event dispatcher
}

// Setup handlers when DOM is ready (or immediately if already loaded)
function initApp() {
  setupWSHandlers();
  loadNotifications();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initApp);
} else {
  // DOM already ready (defer script running after parse)
  initApp();
}

// ===== Notification permission =====
if (Notification.permission === 'default') {
  Notification.requestPermission();
}

// ===== Helpers =====
function timeAgo(isoString) {
  if (!isoString) return '';
  const diff = Date.now() - new Date(isoString).getTime();
  if (diff < 60000) return 'Baru saja';
  if (diff < 3600000) return `${Math.floor(diff / 60000)} menit lalu`;
  if (diff < 86400000) return `${Math.floor(diff / 3600000)} jam lalu`;
  return new Date(isoString).toLocaleDateString('id-ID', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function esc(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}
