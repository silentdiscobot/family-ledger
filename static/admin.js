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
  householdAdmins: [],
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

function renderHouseholdAdmins() {
  const list = $("#householdAdminList");
  list.innerHTML =
    state.householdAdmins
      .map(
        (item) => `
          <div class="list-item managed-item">
            <span>${esc(item.household_name)}<small>${esc(item.display_name)} · ${esc(item.username)}</small></span>
            <strong>${esc(roleText(item.role))}</strong>
            <button class="danger-btn" data-toggle-user="${item.id}" data-enabled="${item.enabled}">${item.enabled ? "停用账号" : "恢复账号"}</button>
          </div>
        `,
      )
      .join("") || '<p class="muted">暂无已创建的家庭管理员账号。</p>';
}

async function load() {
  Object.assign(state, await api("/api/admin/bootstrap"));
  renderHouseholdAdmins();
}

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
    toast("新家庭已创建，可用新账号登录");
    await load();
  } catch (error) {
    const message = error.message.includes("username exists")
      ? "用户名已存在"
      : error.message.includes("password too short")
        ? "密码至少需要 12 位"
        : error.message.includes("display name must be chinese")
          ? "用户名称必须是 2-12 个中文字符"
          : error.message.includes("username must be english")
            ? "登录用户名只能使用 3-24 个英文字母"
            : error.message.includes("forbidden")
              ? "当前账号没有权限执行此操作"
              : "保存失败，请检查输入";
    toast(message);
  }
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-toggle-user]");
  if (!button) return;
  const enabled = button.dataset.enabled === "0";
  if (!window.confirm(enabled ? "恢复该管理员的登录权限？" : "停用该管理员并结束其登录会话？所有账本数据都会保留。")) return;
  try {
    await api("/api/admin/accounts/" + button.dataset.toggleUser, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    });
    toast(enabled ? "账号已恢复" : "账号已停用");
    await load();
  } catch (error) {
    toast(error.message);
  }
});

load().catch((error) => {
  console.error(error);
  toast("加载失败，请检查服务是否正常");
});
