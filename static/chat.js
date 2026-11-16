// 聊天页面逻辑：用户注册/登录 + Redis 聊天记录回显 + 发消息渲染
const box = document.getElementById("chat-box");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");

const authPanel = document.getElementById("auth-panel");
const authTitle = document.getElementById("auth-title");
const authMsg = document.getElementById("auth-msg");
const authUsername = document.getElementById("auth-username");
const authPassword = document.getElementById("auth-password");
const authSubmit = document.getElementById("auth-submit");
const tabLogin = document.getElementById("tab-login");
const tabRegister = document.getElementById("tab-register");
const userBar = document.getElementById("user-bar");
const userName = document.getElementById("user-name");
const logoutBtn = document.getElementById("logout-btn");
// 说明：「测试购买」的跳转直接写在 index.html 的 onclick 上，这里不再绑定。
// 原因：该入口必须在本脚本被缓存成旧版或加载失败时依然可用。

// 登录态存在浏览器本地：token 用于请求，username 用于显示
let token = localStorage.getItem("cs_token") || "";
let username = localStorage.getItem("cs_username") || "";
let sessionId = localStorage.getItem("session_id");
if (!sessionId) {
  sessionId = crypto.randomUUID();
  localStorage.setItem("session_id", sessionId);
}
let authMode = "login"; // login | register

function appendBubble(role, text) {
  const div = document.createElement("div");
  div.className = "msg " + role;
  // 用 textContent 而不是 innerHTML：防止用户输入被当成 HTML 执行（XSS）
  div.textContent = text;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function showAuth(message = "") {
  authPanel.hidden = false;
  userBar.hidden = true;
  authMsg.textContent = message;
  authUsername.focus();
}

function showChat() {
  authPanel.hidden = true;
  userBar.hidden = false;
  userName.textContent = username;
  input.focus();
}

function switchMode(mode) {
  authMode = mode;
  const isLogin = mode === "login";
  tabLogin.classList.toggle("active", isLogin);
  tabRegister.classList.toggle("active", !isLogin);
  authTitle.textContent = isLogin ? "登录后继续对话" : "注册新账号";
  authSubmit.textContent = isLogin ? "登录" : "注册并登录";
  authMsg.textContent = "";
}

async function submitAuth() {
  const u = authUsername.value.trim();
  const p = authPassword.value;
  if (u.length < 2 || p.length < 6) {
    authMsg.textContent = "用户名至少 2 位，密码至少 6 位";
    return;
  }
  authSubmit.disabled = true;
  try {
    const res = await fetch(`/api/${authMode}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: u, password: p }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "请求失败");
    token = data.token;
    username = data.username;
    localStorage.setItem("cs_token", token);
    localStorage.setItem("cs_username", username);
    box.innerHTML = "";
    showChat();
    await loadHistory();
  } catch (err) {
    authMsg.textContent = err.message;
  } finally {
    authSubmit.disabled = false;
  }
}

async function loadHistory() {
  try {
    const res = await fetch(`/api/history?token=${encodeURIComponent(token)}`);
    if (res.status === 401) {
      clearLogin();
      showAuth("登录已过期，请重新登录");
      return;
    }
    const data = await res.json();
    (data.messages || []).forEach((m) => appendBubble(m.role, m.content));
  } catch (err) {
    authMsg.textContent = "历史记录加载失败：" + err.message;
  }
}

function clearLogin() {
  token = "";
  username = "";
  localStorage.removeItem("cs_token");
  localStorage.removeItem("cs_username");
}

async function logout() {
  try {
    await fetch(`/api/logout?token=${encodeURIComponent(token)}`, { method: "POST" });
  } catch (err) {
    /* 退出失败不阻塞本地清理 */
  }
  clearLogin();
  box.innerHTML = "";
  showAuth("已退出登录");
}

// 解析 SSE 流：把整块 buffer 按行拆开，逐条返回 data 字段的 JSON 对象
async function* parseSSE(reader, decoder) {
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    // stream: true 让多字节中文被切成两半时不乱码
    buffer += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buffer.indexOf("\n\n")) !== -1) {
      const raw = buffer.slice(0, idx); // 一条完整事件
      buffer = buffer.slice(idx + 2);
      const line = raw
        .split("\n")
        .find((l) => l.startsWith("data: "));
      if (!line) continue;
      try {
        yield JSON.parse(line.slice(6)); // 去掉 "data: " 前缀
      } catch (e) {
        /* 忽略不完整/非 JSON 行 */
      }
    }
  }
}

async function send() {
  const text = input.value.trim();
  if (!text) return;
  if (!token) {
    showAuth("请先登录");
    return;
  }

  appendBubble("user", text);
  input.value = "";
  sendBtn.disabled = true;

  // 流式回复：先挂一个空的助手气泡，后面逐字往里填
  const replyDiv = document.createElement("div");
  replyDiv.className = "msg assistant";
  box.appendChild(replyDiv);

  // 当前正在显示的工具提示气泡（如"正在查询订单…"），回答开始流出时就移除
  let toolTip = null;

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, session_id: sessionId, token: token }),
    });

    if (res.status === 401) {
      clearLogin();
      showAuth("登录已过期，请重新登录");
      return;
    }
    if (!res.ok) {
      // 非 200 时后端会返回 JSON 错误体，按老方式读一次
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || "请求失败");
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");

    for await (const evt of parseSSE(reader, decoder)) {
      if (evt.type === "token") {
        // 回答开始流出：工具提示已完成使命，立即移除（像 ChatGPT 查询完就消失）
        if (toolTip) {
          toolTip.remove();
          toolTip = null;
        }
        // 逐字增量渲染（textContent 追加，天然防 XSS）
        replyDiv.textContent += evt.content;
        box.scrollTop = box.scrollHeight;
      } else if (evt.type === "tool") {
        // 工具提示：先清掉上一个提示，再挂新的临时气泡"正在查询订单…"
        if (toolTip) {
          toolTip.remove();
        }
        toolTip = document.createElement("div");
        toolTip.className = "msg system";
        toolTip.textContent = evt.content;
        box.appendChild(toolTip);
        box.scrollTop = box.scrollHeight;
      } else if (evt.type === "error") {
        replyDiv.textContent = evt.content || "服务暂不可用";
      } else if (evt.type === "done") {
        // 收尾元数据：转人工时才追加提示
        if (evt.needs_human && evt.handoff) {
          appendBubble(
            "system",
            "🔔 已为您转接人工客服，工单号：" +
            evt.handoff.ticket_id +
            "\n转接原因：" + evt.handoff.reason +
            "\n人工客服正在查看对话记录，请稍候。"
          );
        }
      }
    }
  } catch (err) {
    // 出错了：如果回复气泡还是空的，补一句错误提示
    if (!replyDiv.textContent) {
      replyDiv.textContent = "出错了：" + err.message;
    }
  } finally {
    sendBtn.disabled = false;
    input.focus();
  }
}

authSubmit.addEventListener("click", submitAuth);
authPassword.addEventListener("keydown", (e) => {
  if (e.key === "Enter") submitAuth();
});
tabLogin.addEventListener("click", () => switchMode("login"));
tabRegister.addEventListener("click", () => switchMode("register"));
logoutBtn.addEventListener("click", logout);
sendBtn.addEventListener("click", send);
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter") send();
});

// 启动：有令牌就尝试恢复会话并回显历史
(async function init() {
  switchMode("login");
  if (token) {
    showChat();
    await loadHistory();
  } else {
    showAuth();
  }
})();

