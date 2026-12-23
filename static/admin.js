async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      "X-CSRF-Token": document.querySelector('meta[name="csrf-token"]').content,
    },
  });
  if (response.status === 401) {
    location.replace("/adminlogin");
    throw new Error("请重新登录");
  }
  const body = await response.json().catch(() => null);
  if (!response.ok || body === null) throw new Error(body?.error || "请求失败，请稍后重试");
  return body;
}

function esc(value) {
  const el = document.createElement("span");
  el.textContent = String(value ?? "");
  return el.innerHTML.replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

const state = {
  users: [],
  households: [],
  members: [],
  currentUser: null,
};

window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.reload();
});

function $(selector) {
  return document.querySelector(selector);
}

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.add("show");
  window.setTimeout(() => el.classList.remove("show"), 1800);
}

function roleText(role) {
  return {
    super_admin: "超级管理员",
    household_admin: "家庭管理员",
    editor: "可记账成员",
    viewer: "只读成员",
  }[role] || role || "账号";
}

function renderHouseholds() {
  const list = $("#householdAdminList");
  list.innerHTML = state.households.map(household => {
    const users = state.users.filter(user => user.household_id === household.id);
    const members = state.members.filter(member => member.household_id === household.id);
    const adminCount = users.filter(user => user.role === "household_admin").length;
    return `
      <section class="household-card">
        <header class="household-heading">
          <div>
            <h3>${esc(household.name)}</h3>
            <p class="muted">家庭编号 ${household.id} · ${adminCount} 位家庭管理员 · ${users.length} 个登录账号</p>
          </div>
        </header>
        <div class="household-section-heading">
          <h4>家庭成员</h4>
        </div>
        <div class="household-members">
          ${members.map(member => esc(member.name)).join(" · ") || "暂无成员"}
        </div>
        <div class="household-section-heading">
          <h4>登录账号</h4>
        </div>
        ${users.map(item => `
          <div class="list-item managed-item">
            <span>${esc(item.display_name)}<small>${esc(item.username)} · ${esc(item.member_name)}</small></span>
            <div><strong>${esc(roleText(item.role))}</strong><small>${item.enabled ? "正常" : "已停用"}</small></div>
            <div class="account-actions">
              <button class="${item.enabled ? "danger-btn" : "secondary-btn"}" data-toggle-user="${item.id}" data-enabled="${item.enabled}">${item.enabled ? "停用账号" : "恢复账号"}</button>
            </div>
          </div>
        `).join("") || '<p class="muted">暂无登录账号</p>'}
      </section>`;
  }).join("") || '<p class="muted">暂无已创建家庭。</p>';
}

let loadVersion = 0;
async function load(background = false) {
  const version = ++loadVersion;
  const result = await api("/api/admin/bootstrap" + (background ? "?background=1" : ""));
  if (version !== loadVersion) return;
  if (background && ["households", "members", "users"].every(key =>
    JSON.stringify(state[key]) === JSON.stringify(result[key]))) return;
  Object.assign(state, result);
  renderHouseholds();
}

$("#refreshHouseholds").addEventListener("click", () => load().catch(error => toast(errorText(error))));

$("#householdForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  try {
    await api("/api/households", {
      method: "POST",
      body: JSON.stringify(data),
    });
    form.reset();
    toast("新家庭已创建，首次登录须更换临时密码");
    await load();
  } catch (error) {
    toast(errorText(error));
  }
});

function errorText(error) {
  return {
    "username exists": "登录用户名已被使用",
    "password too short": "密码至少需要 12 位",
    "display name must be chinese": "显示名称需为 2 至 12 个汉字",
    "username must be english": "用户名需为 3 至 24 个英文字母",
    "member not found": "关联成员不存在",
    "forbidden": "当前账号没有权限执行此操作",
  }[error.message] || error.message;
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-toggle-user]");
  if (!button) return;
  const enabled = button.dataset.enabled === "0";
  if (!window.confirm(enabled ? "恢复该账号的登录权限？" : "停用该账号并结束其登录会话？所有账本数据都会保留。")) return;
  button.disabled = true;
  try {
    await api("/api/admin/accounts/" + button.dataset.toggleUser, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
    toast(enabled ? "账号已恢复" : "账号已停用");
    await load();
  } catch (error) {
    toast(error.message);
    button.disabled = false;
  }
});

load().catch((error) => {
  console.error(error);
  toast("加载失败，请检查服务是否正常");
});

function refreshVisibleHouseholds() {
  if (!document.hidden && !document.querySelector("dialog[open]")) {
    load(true).catch(error => console.error(error));
  }
}
window.addEventListener("focus", refreshVisibleHouseholds);
window.setInterval(refreshVisibleHouseholds, 15000);
