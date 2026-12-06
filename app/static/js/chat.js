// #2 Marketplace: live negotiation chat over a WebSocket.
// Without JavaScript (or if the WebSocket cannot connect) the form still posts normally.
document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("chat-form");
  const list = document.getElementById("chat-messages");
  if (!form || !list) return;

  const input = document.getElementById("chat-text");
  const status = document.getElementById("chat-status");
  const errorBox = document.getElementById("chat-error");
  const myId = Number(list.dataset.userId);
  let socket = null;
  let retries = 0;

  const scrollDown = () => { list.scrollTop = list.scrollHeight; };
  const setStatus = (text, cls) => {
    if (!status) return;
    status.textContent = text;
    status.className = "badge " + cls;
  };
  const showError = (text) => {
    errorBox.textContent = text;
    errorBox.hidden = !text;
  };

  // Build the bubble with textContent only, so a message can never inject HTML.
  const addMessage = (m) => {
    document.getElementById("chat-empty")?.remove();
    const row = document.createElement("div");
    row.className = "chat-msg " + (m.sender_id === myId ? "mine" : "theirs");
    const bubble = document.createElement("div");
    bubble.className = "chat-bubble";
    bubble.textContent = m.content;
    const meta = document.createElement("div");
    meta.className = "chat-meta";
    meta.textContent = `${m.sender_name} · ${m.sent_at}${m.edited ? " · edited" : ""}`;
    row.append(bubble, meta);
    list.append(row);
    scrollDown();
  };

  const connect = () => {
    const scheme = window.location.protocol === "https:" ? "wss://" : "ws://";
    socket = new WebSocket(scheme + window.location.host + form.dataset.wsPath);
    socket.addEventListener("open", () => { retries = 0; setStatus("Live", "text-bg-success"); });
    socket.addEventListener("message", (event) => {
      const data = JSON.parse(event.data);
      if (data.type === "message") addMessage(data);
      else if (data.type === "error") showError(data.message);
    });
    socket.addEventListener("close", (event) => {
      socket = null;
      if (event.code === 1008) { setStatus("Not allowed", "text-bg-danger"); return; }
      setStatus("Offline", "text-bg-secondary");
      if (retries < 5) { retries += 1; setTimeout(connect, 1000 * retries); }
    });
  };

  form.addEventListener("submit", (event) => {
    if (!socket || socket.readyState !== WebSocket.OPEN) return; // fall back to a normal form post
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    showError("");
    socket.send(JSON.stringify({ text }));
    input.value = "";
    input.focus();
  });

  scrollDown();
  connect();
});
