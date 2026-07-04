/**
 * Unified WebSocket Client
 * Replaces ALL SSE EventSource connections with 1 multiplexed WebSocket.
 *
 * Features:
 * - Auto-reconnect with exponential backoff
 * - Channel subscription (upload_X, listing_refresh, etc.)
 * - Event bus pattern: 1 connection, multiple channels
 * - Ping/pong keepalive
 * - History sync on connect
 *
 * Usage:
 *   // Subscribe to channel
 *   wsClient.subscribe('upload_1');
 *
 *   // Listen for events
 *   wsClient.on('log', (data) => { ... });
 *   wsClient.on('notification', (data) => { ... });
 *   wsClient.on('event:upload_1', (data) => { ... });
 */

class WSClient {
  constructor(url) {
    this.url = url;
    this.ws = null;
    this.connected = false;
    this.reconnectAttempts = 0;
    this.maxReconnectAttempts = 20;
    this.baseDelay = 1000;
    this.maxDelay = 30000;
    this.pingInterval = null;
    this.eventHandlers = new Map();
    this.channels = new Set();
    this.pendingMessages = [];
    this._reconnectTimer = null;
  }

  // ===== Connection =====

  connect() {
    if (this.ws) {
      this.ws.close();
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.host}${this.url}`;

    this.ws = new WebSocket(wsUrl);

    this.ws.onopen = () => {
      this.connected = true;
      this.reconnectAttempts = 0;
      this._startPing();
      this._flushPending();
      this._resubscribeChannels();
      this._emit('connected');
    };

    this.ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        this._handleMessage(msg);
      } catch (e) {
        console.error('WS parse error:', e);
      }
    };

    this.ws.onclose = () => {
      this.connected = false;
      this._stopPing();
      this._emit('disconnected');
      this._scheduleReconnect();
    };

    this.ws.onerror = (err) => {
      console.warn('WS error:', err);
    };
  }

  // ===== Reconnection =====

  _scheduleReconnect() {
    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      console.error('WS: Max reconnect attempts reached');
      return;
    }

    const delay = Math.min(
      this.baseDelay * Math.pow(2, this.reconnectAttempts),
      this.maxDelay
    );

    this.reconnectAttempts++;
    console.log(`WS: Reconnecting in ${delay}ms (attempt ${this.reconnectAttempts})`);

    this._reconnectTimer = setTimeout(() => {
      this.connect();
    }, delay);
  }

  _flushPending() {
    while (this.pendingMessages.length > 0) {
      const msg = this.pendingMessages.shift();
      this._send(msg);
    }
  }

  _resubscribeChannels() {
    for (const channel of this.channels) {
      this._send({ type: 'subscribe', channel });
    }
  }

  // ===== Message Handling =====

  _handleMessage(msg) {
    // Route to specific handlers
    if (msg.type === 'log') {
      this._emit('log', msg.data);
    } else if (msg.type === 'notification') {
      this._emit('notification', msg.data);
    } else if (msg.type === 'event') {
      this._emit(`event:${msg.channel}`, msg.data);
    } else if (msg.type === 'heartbeat') {
      // Ignore heartbeat
    } else if (msg.type === 'pong') {
      // Ignore pong
    } else if (msg.type === 'subscribed') {
      this._emit(`subscribed:${msg.channel}`);
    } else if (msg.type === 'connected') {
      this._emit('connected');
    }
    // Catch-all
    this._emit(msg.type, msg.data || msg);
  }

  // ===== Sending =====

  _send(msg) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg));
    } else {
      this.pendingMessages.push(msg);
    }
  }

  // ===== Channels =====

  subscribe(channel) {
    this.channels.add(channel);
    this._send({ type: 'subscribe', channel });
  }

  unsubscribe(channel) {
    this.channels.delete(channel);
    this._send({ type: 'unsubscribe', channel });
  }

  // ===== Ping/Pong =====

  _startPing() {
    this.pingInterval = setInterval(() => {
      this._send({ type: 'ping' });
    }, 20000);
  }

  _stopPing() {
    if (this.pingInterval) {
      clearInterval(this.pingInterval);
      this.pingInterval = null;
    }
  }

  // ===== Event Bus =====

  on(event, handler) {
    if (!this.eventHandlers.has(event)) {
      this.eventHandlers.set(event, []);
    }
    this.eventHandlers.get(event).push(handler);
    return () => this.off(event, handler);
  }

  off(event, handler) {
    const handlers = this.eventHandlers.get(event);
    if (handlers) {
      const idx = handlers.indexOf(handler);
      if (idx >= 0) handlers.splice(idx, 1);
    }
  }

  _emit(event, data) {
    const handlers = this.eventHandlers.get(event);
    if (handlers) {
      handlers.forEach(h => {
        try {
          h(data);
        } catch (e) {
          console.error(`WS handler error [${event}]:`, e);
        }
      });
    }
  }

  // ===== Convenience =====

  markNotifRead(id) {
    this._send({ type: 'mark_read', id });
  }

  markAllNotifRead() {
    this._send({ type: 'mark_all_read' });
  }

  send(msg) {
    this._send(msg);
  }

  // Cleanup
  disconnect() {
    if (this._reconnectTimer) {
      clearTimeout(this._reconnectTimer);
    }
    this._stopPing();
    if (this.ws) {
      this.ws.close();
    }
  }
}

// ===== Global singleton =====
const wsClient = new WSClient('/ws/events');

// Auto-connect on load
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => wsClient.connect());
} else {
  wsClient.connect();
}
