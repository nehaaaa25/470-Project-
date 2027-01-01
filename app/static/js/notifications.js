// #18 Real-Time Notifications: the number on the bell and a pop-up for each new notification.
// Without JavaScript the bell still shows the right number on every page load.
document.addEventListener("DOMContentLoaded", () => {
  const bell = document.getElementById("bell");
  const toasts = document.getElementById("toasts");
  if (!bell || !toasts) return;

  const badge = document.getElementById("bell-count");
  const list = document.getElementById("notification-list"); // only on the notifications page
  let retries = 0;

  const showCount = (count) => {
    badge.textContent = count > 99 ? "99+" : count;
    badge.hidden = !count;
    bell.setAttribute("aria-label", count ? `Notifications, ${count} unread` : "Notifications");
  };

  // Built with textContent only, so a message can never inject HTML.
  const element = (tag, className, text = "") => {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  };

  const showToast = (item) => {
    const toast = element("div", "toast bg-white");
    toast.setAttribute("role", "status");
    const body = element("div", "toast-body d-flex align-items-start gap-2");
    const form = element("form", "flex-grow-1");
    form.method = "post";
    form.action = `/notifications/${Number(item.id)}/open`;
    form.append(element("button", "btn btn-link p-0 text-start text-body text-decoration-none", item.message));
    const close = element("button", "btn-close");
    close.type = "button";
    close.dataset.bsDismiss = "toast";
    close.setAttribute("aria-label", "Close");
    body.append(element("i", `bi bi-${item.icon} text-eco`), form, close);
    toast.append(body);
    toasts.append(toast);
    toast.addEventListener("hidden.bs.toast", () => toast.remove());
    bootstrap.Toast.getOrCreateInstance(toast, { delay: 8000 }).show();
  };

  const connect = () => {
    const scheme = window.location.protocol === "https:" ? "wss://" : "ws://";
    const socket = new WebSocket(`${scheme}${window.location.host}/notifications/ws`);
    socket.addEventListener("open", () => { retries = 0; });
    socket.addEventListener("message", (event) => {
      const data = JSON.parse(event.data);
      showCount(data.unread);
      if (data.items.length && list) { window.location.reload(); return; }
      data.items.slice(0, 3).forEach(showToast);
    });
    socket.addEventListener("close", (event) => {
      if (event.code === 1008 || retries >= 8) return;
      retries += 1;
      setTimeout(connect, 1000 * 2 ** retries);
    });
  };
  connect();
});
