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
          <button type="button" class="secondary-btn" data-edit-household="${household.id}">修改家庭名称</button>
        </header>
        <div class="household-section-heading">
          <h4>家庭成员</h4>
          <button type="button" class="secondary-btn" data-add-member="${household.id}">＋ 添加成员</button>
        </div>
        <div class="household-members">
          ${members.map(member => `<button type="button" class="secondary-btn" data-edit-member="${member.id}">${esc(member.name)} · ${esc(member.role)} · 编辑</button>`).join("") || '<p class="muted">暂无成员</p>'}
        </div>
        <div class="household-section-heading">
          <h4>登录账号</h4>
          <button type="button" class="secondary-btn" data-add-account="${household.id}">＋ 创建登录账号</button>
        </div>
        ${users.map(item => `
          <div class="list-item managed-item">
            <span>${esc(item.display_name)}<small>${esc(item.username)} · ${esc(item.member_name)}</small></span>
            <div><strong>${esc(roleText(item.role))}</strong><small>${item.enabled ? "正常" : "已停用"}</small></div>
            <div class="account-actions">
              <button class="secondary-btn" data-edit-user="${item.id}">编辑</button>
              <button class="${item.enabled ? "danger-btn" : "secondary-btn"}" data-toggle-user="${item.id}" data-enabled="${item.enabled}">${item.enabled ? "停用账号" : "恢复账号"}</button>
              <button class="danger-btn" data-delete-user="${item.id}">删除</button>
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
    toast("新家庭已创建，可用新账号登录");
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

const accountDialog = $("#accountDialog");
const accountForm = $("#accountForm");
let editingUserId = null;

function updateMembers() {
  accountForm.elements.member_id.innerHTML = state.members
    .filter(member => String(member.household_id) === accountForm.elements.household_id.value)
    .map(member => `<option value="${member.id}">${esc(member.name)}</option>`).join("");
}

function openAccount(householdId, user = null) {
  editingUserId = user?.id ?? null;
  accountForm.reset();
  $("#accountError").textContent = "";
  $("#accountTitle").textContent = user ? "编辑登录账号" : "创建登录账号";
  accountForm.elements.household_id.innerHTML = state.households
    .map(household => `<option value="${household.id}">${esc(household.name)}</option>`).join("");
  accountForm.elements.household_id.disabled = true;
  accountForm.elements.household_id.value = householdId;
  updateMembers();
  accountForm.elements.password.required = !user;
  accountForm.elements.confirm_password.required = !user;
  accountForm.elements.password.placeholder = user ? "留空则保留原密码" : "至少 12 位密码";
  if (user) {
    for (const field of ["member_id", "display_name", "username", "role"]) {
      accountForm.elements[field].value = user[field];
    }
  }
  accountDialog.showModal();
}

$("#cancelAccount").addEventListener("click", () => accountDialog.close());
accountForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(accountForm));
  if (!editingUserId) data.household_id = accountForm.elements.household_id.value;
  if (data.password !== data.confirm_password) {
    $("#accountError").textContent = "两次输入的密码不一致";
    return;
  }
  delete data.confirm_password;
  const submit = accountForm.querySelector('[type="submit"]');
  submit.disabled = true;
  try {
    await api(editingUserId ? "/api/admin/accounts/" + editingUserId : "/api/admin/accounts", {
      method: editingUserId ? "PATCH" : "POST",
      body: JSON.stringify(data),
    });
    toast(editingUserId ? "登录账号已更新" : "登录账号已创建");
    accountDialog.close();
    await load();
  } catch (error) {
    $("#accountError").textContent = errorText(error);
    if (!accountDialog.open) toast(errorText(error));
  } finally {
    submit.disabled = false;
  }
});

const householdDialog = $("#householdDialog");
const householdEditForm = $("#householdEditForm");
const memberDialog = $("#memberDialog");
const memberForm = $("#memberForm");

function openHousehold(household) {
  householdEditForm.dataset.householdId = household.id;
  householdEditForm.elements.name.value = household.name;
  householdEditForm.querySelector(".form-error").textContent = "";
  householdDialog.showModal();
}

function openMember(householdId, member = null) {
  memberForm.reset();
  memberForm.dataset.householdId = householdId;
  memberForm.dataset.memberId = member?.id ?? "";
  $("#memberTitle").textContent = member ? "编辑家庭成员" : "新增家庭成员";
  memberForm.querySelector(".form-error").textContent = "";
  if (member) {
    memberForm.elements.name.value = member.name;
    memberForm.elements.role.value = member.role;
  }
  memberDialog.showModal();
}

async function saveHouseholdForm(form, path, method, success) {
  const submit = form.querySelector('[type="submit"]');
  const errorBox = form.querySelector(".form-error");
  errorBox.textContent = "";
  submit.disabled = true;
  try {
    await api(path, { method, body: JSON.stringify(Object.fromEntries(new FormData(form))) });
    form.closest("dialog").close();
    toast(success);
    await load();
  } catch (error) {
    errorBox.textContent = errorText(error);
    if (!form.closest("dialog").open) toast(errorText(error));
  } finally {
    submit.disabled = false;
  }
}

householdEditForm.addEventListener("submit", event => {
  event.preventDefault();
  saveHouseholdForm(householdEditForm, "/api/households/" + householdEditForm.dataset.householdId,
    "PATCH", "家庭名称已更新");
});

memberForm.addEventListener("submit", event => {
  event.preventDefault();
  const { householdId, memberId } = memberForm.dataset;
  const path = "/api/households/" + householdId + "/members";
  saveHouseholdForm(memberForm, memberId ? path + "/" + memberId : path,
    memberId ? "PATCH" : "POST", memberId ? "家庭成员已更新" : "家庭成员已添加");
});

document.addEventListener("click", async (event) => {
  const close = event.target.closest("[data-close-dialog]");
  if (close) {
    close.closest("dialog").close();
    return;
  }
  const householdEdit = event.target.closest("[data-edit-household]");
  if (householdEdit) {
    const household = state.households.find(item => item.id === Number(householdEdit.dataset.editHousehold));
    if (household) openHousehold(household);
    return;
  }
  const memberAdd = event.target.closest("[data-add-member]");
  if (memberAdd) {
    openMember(Number(memberAdd.dataset.addMember));
    return;
  }
  const memberEdit = event.target.closest("[data-edit-member]");
  if (memberEdit) {
    const member = state.members.find(item => item.id === Number(memberEdit.dataset.editMember));
    if (member) openMember(member.household_id, member);
    return;
  }
  const accountAdd = event.target.closest("[data-add-account]");
  if (accountAdd) {
    openAccount(Number(accountAdd.dataset.addAccount));
    return;
  }
  const edit = event.target.closest("[data-edit-user]");
  if (edit) {
    const user = state.users.find(item => item.id === Number(edit.dataset.editUser));
    if (user) openAccount(user.household_id, user);
    return;
  }
  const remove = event.target.closest("[data-delete-user]");
  if (remove) {
    const user = state.users.find(item => item.id === Number(remove.dataset.deleteUser));
    if (!user || !window.confirm(`确定删除“${user.display_name}”（${user.username}）的登录账号？家庭账本和成员记录将保留。`)) return;
    remove.disabled = true;
    try {
      await api("/api/admin/accounts/" + user.id, { method: "DELETE" });
      toast("登录账号已删除");
      await load();
    } catch (error) {
      toast(errorText(error));
      remove.disabled = false;
    }
    return;
  }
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
