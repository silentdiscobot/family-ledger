const state = {
  accounts: [],
  categories: [],
  members: [],
  budgets: [],
  recurring: [],
  assets: [],
  summary: null,
  records: [],
  currentUser: null,
  dayRecords: [],
  selectedDate: "",
};

const money = new Intl.NumberFormat("zh-CN", {
  style: "currency",
  currency: "CNY",
  maximumFractionDigits: 2,
});

const currentMonth = localDay().slice(0, 7);
let selectedMonth = currentMonth;
let loadSequence = 0;
let recordsSequence = 0;
const statsPicker = new StatsPicker(() => load().catch(error => toast(error.message)));

function $(selector) {
  return document.querySelector(selector);
}

function toast(message) {
  const el = $("#mobileToast");
  el.textContent = message;
  el.classList.add("show");
  setTimeout(() => el.classList.remove("show"), 1800);
}

function optionList(items, labelKey = "name") {
  return items.map((item) => `<option value="${item.id}">${esc(item[labelKey])}</option>`).join("");
}

function typedCategories(type) {
  return state.categories.filter((category) => category.type === type);
}

function typeText(type) {
  return { income: "收入", expense: "支出", transfer: "转账" }[type] || type;
}

function renderRecords(selector, rows) {
  const el = $(selector);
  if (!el) return;
  el.innerHTML =
    rows
      .map((item) => {
        const sign = item.type === "income" ? "+" : item.type === "expense" ? "-" : "";
        const amountClass = item.type === "income" ? "income" : item.type === "expense" ? "expense" : "";
        return `
          <div class="list-item">
            <span>${esc(item.category_name || (item.type === "transfer" ? "转账" : "未分类"))}<small>${esc(item.occurred_on)} · ${esc(item.account_name)}${item.type === "transfer" ? " → " + esc(item.to_account_name) : ""} · ${esc(item.member_name)} ${esc(item.note || "")}</small></span>
            <strong class="${amountClass}">${sign}${money.format(item.amount)}</strong>
            <button class="mini-edit" type="button" data-mobile-edit-menu-transaction="${item.id}">修改</button>
            <button class="mini-danger" type="button" data-delete-transaction="${item.id}">删除</button>
          </div>
        `;
      })
      .join("") || '<p class="muted">暂无数据。</p>';
}

function renderBarList(selector, rows, labelKey, valueKey, colorKey = "color") {
  const el = $(selector);
  if (!el) return;
  const max = Math.max(...rows.map((row) => row[valueKey] || 0), 1);
  el.innerHTML =
    rows
      .filter((row) => row[valueKey] > 0)
      .map((row) => {
        const width = Math.max(6, Math.round((row[valueKey] / max) * 100));
        return `
          <div class="bar-row">
            <div class="bar-meta"><strong>${esc(row[labelKey])}</strong><span>${money.format(row[valueKey])}</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:${width}%;background:${safeColor(row[colorKey])}"></div></div>
          </div>
        `;
      })
      .join("") || '<p class="muted">暂无数据。</p>';
}

function canEditTransactions() {
  return ["super_admin", "household_admin", "editor"].includes(state.currentUser?.role);
}

function renderMobileDayRecords() {
  const list = $("#mDayRecordsList");
  list.innerHTML = state.dayRecords.length
    ? state.dayRecords.map((item) => `
        <button class="mobile-day-record" type="button" data-mobile-edit-transaction="${item.id}" ${canEditTransactions() ? "" : "disabled"}>
          <span><strong>${esc(item.category_name || (item.type === "transfer" ? "转账" : "未分类"))}</strong><small>${esc(item.account_name)}${item.type === "transfer" && item.to_account_name ? ` → ${esc(item.to_account_name)}` : ""} · ${esc(item.member_name)}${item.note ? ` · ${esc(item.note)}` : ""}</small></span>
          <b class="${item.type === "income" ? "income" : item.type === "expense" ? "expense" : ""}">${item.type === "income" ? "+" : item.type === "expense" ? "-" : ""}${money.format(item.amount)}</b>
        </button>
      `).join("")
    : '<p class="muted">当天暂无流水。</p>';
}

async function openMobileDayRecords(dateKey) {
  state.selectedDate = dateKey;
  state.dayRecords = await api(`/api/transactions?start=${dateKey}&end=${dateKey}`);
  $("#mDayRecordsTitle").textContent = `${dateKey} 流水`;
  $("#mAddDayTransaction").classList.toggle("hidden", !canEditTransactions());
  renderMobileDayRecords();
  if (!$("#mDayRecordsDialog").open) $("#mDayRecordsDialog").showModal();
}

function syncMobileEditFields() {
  const form = $("#mEditTransactionForm");
  const type = form.querySelector('[name="type"]').value;
  const category = form.querySelector('[name="category_id"]');
  category.innerHTML = type === "transfer" ? '<option value="">转账</option>' : optionList(typedCategories(type));
  category.disabled = type === "transfer";
  syncTransfer(form);
  form.querySelector(".m-edit-to-account").classList.toggle("hidden", type !== "transfer");
}

function selectMobileTransactionForEdit(item, source) {
  if (!item || !canEditTransactions()) return;
  const form = $("#mEditTransactionForm");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  field("type").value = item.type;
  field("account_id").innerHTML = optionList(state.accounts);
  field("to_account_id").innerHTML = optionList(state.accounts);
  field("member_id").innerHTML = optionList(state.members);
  syncMobileEditFields();
  field("id").value = item.id;
  form.dataset.version = item.version;
  form.dataset.source = source;
  field("amount").value = item.amount;
  field("category_id").value = item.category_id || "";
  field("account_id").value = item.account_id;
  field("to_account_id").value = item.to_account_id || "";
  syncTransfer(form);
  field("member_id").value = item.member_id;
  field("occurred_on").value = item.occurred_on;
  field("note").value = item.note || "";
  $("#mTransactionFormTitle").textContent = "修改流水";
  $("#mManualEntryTitle").textContent = "修改详情";
  $("#mDayTextEntrySection").classList.add("hidden");
  form.querySelector('button[type="submit"]').textContent = "保存修改";
  $("#mDeleteEditingTransaction").classList.remove("hidden");
  $("#mDayRecordsDialog").close();
  $("#mEditTransactionDialog").showModal();
}

function openCreateMobileDayTransaction() {
  if (!canEditTransactions()) return;
  const form = $("#mEditTransactionForm");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  form.reset();
  field("id").value = "";
  delete form.dataset.version;
  form.dataset.source = "calendar";
  field("type").value = "expense";
  field("account_id").innerHTML = optionList(state.accounts);
  field("to_account_id").innerHTML = optionList(state.accounts);
  field("member_id").innerHTML = optionList(state.members);
  syncMobileEditFields();
  if (state.currentUser?.member_id) field("member_id").value = state.currentUser.member_id;
  field("occurred_on").value = state.selectedDate;
  $("#mTransactionFormTitle").textContent = "新增流水";
  $("#mManualEntryTitle").textContent = "手动记账";
  $("#mDayTextEntrySection").classList.remove("hidden");
  form.querySelector('button[type="submit"]').textContent = "保存新增";
  $("#mDeleteEditingTransaction").classList.add("hidden");
  $("#mDayRecordsDialog").close();
  $("#mEditTransactionDialog").showModal();
}

function renderStats() {
  if (!state.summary) return;
  $("#mIncome").textContent = money.format(state.summary.income);
  $("#mExpense").textContent = money.format(state.summary.expense);
  $("#mNet").textContent = money.format(state.summary.net);
  $("#mWorth").textContent = money.format(state.summary.periodNetWorth);
  renderShareChart($("#mPie"), $("#mLegend"), state.summary.categoryTotals, money);
  renderBarList("#mCategoryBars", state.summary.categoryTotals.filter((row) => row.type === "expense"), "category", "total");
  renderBarList("#mMemberBars", state.summary.memberTotals.map((row) => ({ ...row, color: "#5eead4" })), "name", "expense");
  renderStatsCalendar($("#mDailyCalendar"), state.summary, money);
  renderRecords("#mRecent", state.summary.recent || []);
}

function renderSettings() {
  const totalBudget = state.budgets.find((item) => item.category_id === null);
  const budgetAmount = totalBudget?.amount || 0;
  const spent = state.budgetExpense;
  const percent = budgetAmount > 0 ? Math.round((spent / budgetAmount) * 100) : 0;
  const degrees = Math.min(360, Math.round((percent / 100) * 360));
  if ($("#mBudgetRing")) {
    $("#mBudgetRing").style.background = `conic-gradient(#38bdf8 ${degrees}deg, rgba(220, 242, 255, 0.8) ${degrees}deg)`;
    $("#mBudgetPercent").textContent = `${percent}%`;
    $("#mBudgetHint").textContent = budgetAmount > 0 && spent > budgetAmount ? "该月超出预算 " + money.format(spent - budgetAmount) : budgetAmount > 0 ? `该月预算还剩 ${money.format(Math.max(budgetAmount - spent, 0))}` : "设置预算后可追踪该月支出。";
  }
  const canManage = state.currentUser.role !== "viewer";
  $("#mBudgetList").innerHTML = state.budgets.map(item => {
    const category = state.categories.find(row => row.id === item.category_id);
    const button = canManage ? `<button class="manage-edit" type="button" data-family-open="${category ? "categoryBudget" : "totalBudget"}" data-budget-category="${item.category_id || ""}">调整</button>` : "";
    return `<div class="manage-row"><div><strong>${esc(category?.name || "总预算")}</strong></div><b>${money.format(item.amount)}</b>${button}</div>`;
  }).join("") || '<p class="muted">暂无预算</p>';
  $("#mCategoryList").innerHTML = ["expense", "income"].map(type => {
    const items = state.categories.filter(item => item.type === type);
    return `<section class="category-group"><h3>${typeText(type)}分类 <small>${items.length}</small></h3>
      <div class="category-grid">${items.map(item => `<div><i style="background:${safeColor(item.color)}" aria-hidden="true"></i>${esc(item.name)}</div>`).join("") || '<p class="muted">暂无分类</p>'}</div></section>`;
  }).join("");
  $("#familyMemberCount").textContent = state.members.length + " 位家庭成员";
  const roleNames = { household_admin: "家庭管理员", editor: "可记账成员", viewer: "只读成员", super_admin: "超级管理员" };
  const admin = ["household_admin", "super_admin"].includes(state.currentUser.role);
  function familyRow(name, detail, button) {
    return `<div class="family-row"><i aria-hidden="true">${esc(Array.from(name)[0] || "·")}</i><div><strong>${esc(name)}</strong><small>${esc(detail)}</small></div>${button}</div>`;
  }
  $("#mMemberList").innerHTML = state.members.map(item => {
    const myself = item.id === state.currentUser.member_id;
    const remove = admin && !myself && !state.users.some(user => user.member_id === item.id)
      ? `<button type="button" data-delete-member="${item.id}">移除</button>` : "";
    return familyRow(item.name, item.role + (myself ? " · 我" : ""), remove);
  }).join("") || '<p class="muted">暂无成员</p>';
  $("#mUserList").innerHTML = (state.users || []).map(item => {
    const remove = admin && item.id !== state.currentUser.id && item.role !== "super_admin"
      ? `<button type="button" data-delete-user="${item.id}">删除</button>` : "";
    return familyRow(item.display_name, [item.username, item.member_name, roleNames[item.role]].filter(Boolean).join(" · "), remove);
  }).join("") || '<p class="muted">暂无登录账号</p>';
  $("#mRecurringList").innerHTML = state.recurring.map((item) => `<div class="list-item action-row"><span>${esc(item.name)}<small>每月 ${item.day_of_month} 日 · ${esc(item.category_name || "")} · ${esc(item.account_name)}</small></span><strong>${money.format(item.amount)}</strong><button data-generate-recurring="${item.id}">生成本月</button></div>`).join("") || '<p class="muted">暂无周期账单。</p>';
  const accountTotal = state.accounts.reduce((sum, item) => sum + item.balance, 0);
  if ($("#mAssetValue")) {
    $("#mAssetValue").textContent = money.format(state.summary?.assetTotal || 0);
    $("#mLiabilityValue").textContent = money.format(state.summary?.liabilityTotal || 0);
    $("#mAccountTotalValue").textContent = money.format(accountTotal);
    $("#mAssetNetValue").textContent = money.format(state.summary?.netWorth || 0);
  }
  $("#mAssetList").innerHTML = state.assets.map((item) => `<div class="list-item"><span>${esc(item.name)}<small>${item.type === "asset" ? "资产" : "负债"}</small></span><strong>${money.format(item.amount)}</strong></div>`).join("") || '<p class="muted">暂无资产负债。</p>';
  $("#accountBalanceTotal").textContent = money.format(accountTotal);
  $("#accountCount").textContent = state.accounts.length + " 个账户";
  const accountTypes = { wallet: "电子钱包", debit: "银行卡", credit: "信用卡", cash: "现金" };
  $("#mAccountList").innerHTML = state.accounts.map(item => `<div class="manage-row account-row"><i aria-hidden="true" style="background:${safeColor(item.color)}22">${esc((accountTypes[item.type] || "账户")[0])}</i><div><strong>${esc(item.name)}</strong><small>${esc(accountTypes[item.type] || item.type)}</small></div><b>${money.format(item.balance)}</b></div>`).join("") || '<p class="muted">暂无账户</p>';
}

function renderSelects() {
  renderEntry(state);
  renderFilterChoices($("#mFilterForm"), state);
  $("#mBudgetCategory").innerHTML = optionList(typedCategories("expense"));
  const recurringType = $("#mRecurringType")?.value || "expense";
  $("#mRecurringCategory").innerHTML = optionList(typedCategories(recurringType));
  $("#mRecurringAccount").innerHTML = optionList(state.accounts);
  $("#mRecurringMember").innerHTML = optionList(state.members);

}

function renderAll() {
  document.querySelectorAll("[data-family-name]").forEach(el => el.textContent = state.household.name);
  renderStats();
  renderSettings();
  renderSelects();
  enforceRole(state.currentUser);
}

async function loadMobileRecords() {
  const form = $("#mFilterForm");
  const params = recordParams(form);
  const sequence = ++recordsSequence;
  const records = await api("/api/transactions" + params);
  if (sequence !== recordsSequence || params !== recordParams(form)) return;
  state.records = records;
  showRecordCount(form, records.length);
  renderRecords("#mRecords", records);
  if (state.currentUser) enforceRole(state.currentUser);
}

async function load() {
  const sequence = ++loadSequence;
  const stats = api("/api/summary?" + statsPicker.query);
  const sameMonth = statsPicker.period === "month" && statsPicker.date.slice(0, 7) === selectedMonth;
  const [bootstrap, summary, budget] = await Promise.all([
    api("/api/bootstrap?month=" + selectedMonth),
    stats,
    sameMonth ? stats : api("/api/summary?month=" + selectedMonth),
  ]);
  if (sequence !== loadSequence) return;
  Object.assign(state, bootstrap, { summary, budgetExpense: budget.expense });
  renderAll();
  await loadMobileRecords();
}

function bindPostForm(selector, path, success, mapper = (data) => data) {
  const form = $(selector);
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form).entries());
    try {
      await api(path, { method: "POST", body: JSON.stringify(mapper(data)) });
      form.reset();
      toast(success);
      await load();
    } catch (error) {
      toast(error.message);
    }
  });
}

const moduleTabs = document.querySelectorAll(".bottom-tabs button");
function showModule(target) {
  if (target === "settings") showSubview($('[data-module="settings"]'), "profile");
  moduleTabs.forEach(tab => {
    const selected = tab.dataset.moduleTarget === target;
    tab.classList.toggle("active", selected);
    tab.setAttribute("aria-pressed", String(selected));
  });
  document.querySelectorAll(".module").forEach(view => view.classList.toggle("active", view.dataset.module === target));
  window.scrollTo(0, 0);
}
moduleTabs.forEach(tab => tab.addEventListener("click", () => showModule(tab.dataset.moduleTarget)));
document.querySelectorAll("[data-home-target]").forEach(button => {
  button.addEventListener("click", () => showModule(button.dataset.homeTarget));
});

function showSubview(wrapper, key) {
  wrapper.querySelectorAll("[data-subtab]").forEach(button => {
    const selected = button.dataset.subtab === key;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-pressed", String(selected));
  });
  wrapper.querySelectorAll(".subview").forEach(view => view.classList.toggle("active", view.dataset.subview === key));
  const back = wrapper.querySelector("[data-profile-back]");
  if (back) back.hidden = key === "profile";
  window.scrollTo(0, 0);
}

document.querySelectorAll("[data-subtab], [data-profile-back]").forEach(button => {
  button.addEventListener("click", () => showSubview(button.closest(".module"), button.dataset.subtab || "profile"));
});
if (location.hash === "#records") showModule("bills");

$("#mRecurringType").addEventListener("change", event => {
  $("#mRecurringCategory").innerHTML = optionList(typedCategories(event.currentTarget.value));
});
$("#mMonthInput").value = selectedMonth;
$("#mMonthInput").addEventListener("change", async (event) => {
  selectedMonth = event.currentTarget.value || localDay().slice(0, 7);
  event.currentTarget.value = selectedMonth;
  await load().catch(error => toast(error.message));
});

bindPostForm("#mRecurringForm", "/api/recurring", "周期账单已添加", (data) => ({ ...data, active: true }));
bindPostForm("#mAssetForm", "/api/assets", "资产负债已添加");

document.addEventListener("click", event => {
    const button = event.target.closest("[data-family-open]");
    if (!button) return;
    const dialog = document.getElementById(button.dataset.familyOpen);
    if (!state.currentUser) return toast("正在加载家庭资料，请稍后再试");
    const form = dialog.querySelector("form");
    form.reset();
    form.querySelector(".family-error").textContent = "";
    if (dialog.id === "renameFamily") form.elements.name.value = state.household.name;
    if (dialog.id === "addLogin") form.elements.member_id.innerHTML = optionList(state.members);
    if (dialog.id === "totalBudget") form.elements.amount.value = state.budgets.find(row => row.category_id === null)?.amount ?? "";
    if (dialog.id === "categoryBudget") {
      form.elements.category_id.innerHTML = optionList(typedCategories("expense"));
      if (button.dataset.budgetCategory) form.elements.category_id.value = button.dataset.budgetCategory;
      form.elements.amount.value = state.budgets.find(row => String(row.category_id) === form.elements.category_id.value)?.amount ?? "";
    }
    dialog.showModal();
    form.querySelector("input,select").focus();
});
$("#mBudgetCategory").addEventListener("change", event => {
  event.currentTarget.form.elements.amount.value = state.budgets.find(row => String(row.category_id) === event.currentTarget.value)?.amount ?? "";
});
const familyActions = {
  totalBudget: ["/api/budgets", "POST", "预算已保存"],
  categoryBudget: ["/api/budgets", "POST", "分类预算已保存"],
  addCategory: ["/api/categories", "POST", "分类已添加"],
  addAccount: ["/api/accounts", "POST", "账户已添加"],
  renameFamily: ["/api/household", "PATCH", "家庭名称已更新"],
  addMember: ["/api/members", "POST", "成员已添加"],
  addLogin: ["/api/member-accounts", "POST", "登录账号已创建"]
};
document.querySelectorAll(".family-dialog").forEach(dialog => {
  const form = dialog.querySelector("form");
  const close = dialog.querySelector("[data-family-close]");
  const submit = form.querySelector("[type=submit]");
  close.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", event => { if (submit.disabled) event.preventDefault(); });
  dialog.addEventListener("close", () => form.reset());
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const [path, method, success] = familyActions[dialog.id];
    close.disabled = submit.disabled = true;
    try {
      const data = Object.fromEntries(new FormData(form));
      if (path === "/api/budgets") data.month = selectedMonth;
      if (dialog.id === "addCategory" || dialog.id === "addAccount") data.color = "#38bdf8";
      await api(path, { method, body: JSON.stringify(data) });
    } catch (error) {
      const messages = { "username exists": "登录用户名已被使用", "password too short": "密码至少需要 12 位",
        "display name must be chinese": "显示名称需为 2 至 12 个汉字", "username must be english": "用户名需为 3 至 24 个英文字母" };
      form.querySelector(".family-error").textContent = messages[error.message] || error.message;
      return;
    } finally {
      close.disabled = submit.disabled = false;
    }
    dialog.close();
    toast(success);
    await load().catch(() => toast("已保存，请刷新查看"));
  });
});

bindImport($("#mImportForm"), load, toast);

bindStatsCalendar($("#mDailyCalendar"), statsPicker, openMobileDayRecords, toast);

$("#mDayRecordsDialog").addEventListener("click", (event) => {
  const editButton = event.target.closest("[data-mobile-edit-transaction]");
  if (editButton) selectMobileTransactionForEdit(state.dayRecords.find(row => row.id === Number(editButton.dataset.mobileEditTransaction)), "calendar");
  if (event.target.closest("[data-close-mobile-day-dialog]")) $("#mDayRecordsDialog").close();
});
$("#mAddDayTransaction").addEventListener("click", openCreateMobileDayTransaction);
$("#mDayTextEntryForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const text = new FormData(form).get("text") || "";
  try {
    await api("/api/text-transactions", { method: "POST", body: JSON.stringify({ text, occurred_on: state.selectedDate }) });
    form.reset();
    $("#mEditTransactionDialog").close();
    toast("文字记账已保存");
    await load();
    await openMobileDayRecords(state.selectedDate);
  } catch (error) {
    toast(error.message.includes("missing amount") ? "没有识别到金额" : error.message);
  }
});

$("#mEditTransactionDialog").addEventListener("click", (event) => {
  if (event.target.closest("[data-close-mobile-edit-dialog]")) $("#mEditTransactionDialog").close();
});

$("#mEditTransactionForm").querySelector('[name="type"]').addEventListener("change", syncMobileEditFields);
$("#mEditTransactionForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.currentTarget).entries());
  const id = data.id;
  delete data.id;
    if (id) data.version = event.currentTarget.dataset.version;
  try {
    await api(id ? `/api/transactions/${id}` : "/api/transactions", { method: id ? "PATCH" : "POST", body: JSON.stringify(data) });
    toast(id ? "流水已更新" : "流水已新增");
    $("#mEditTransactionDialog").close();
    const fromCalendar = $("#mEditTransactionForm").dataset.source === "calendar";
    if (fromCalendar) statsPicker.select(statsPicker.period, data.occurred_on, false);
    await load();
    if (fromCalendar) await openMobileDayRecords(data.occurred_on);
  } catch (error) {
    toast(error.message);
  }
});

async function deleteMobileTransaction(id) {
  if (!window.confirm("确定删除这条流水吗？账户余额将同步恢复。")) return;
  const buttonVersion = document.querySelector("#mEditTransactionForm").dataset.version;
  const version = document.querySelector("#mEditTransactionForm").closest("dialog").open
    ? buttonVersion
    : [...(state.transactions || state.records), ...state.summary.recent].find(t => t.id === Number(id))?.version;
  if (!version) return toast("请刷新流水后重试");
  try {
    await api("/api/transactions/" + id + "?version=" + version, { method: "DELETE" });
    if ($("#mEditTransactionDialog").open) $("#mEditTransactionDialog").close();
    if ($("#mDayRecordsDialog").open) $("#mDayRecordsDialog").close();
    toast("流水已删除");
    await load();
  } catch (error) {
    toast(error.message);
  }
}

$("#mDeleteEditingTransaction").addEventListener("click", () => {
  deleteMobileTransaction($("#mEditTransactionForm").querySelector('[name="id"]').value);
});

bindRecordFilter($("#mFilterForm"), loadMobileRecords);

document.addEventListener("click", async (event) => {
  const editTransactionButton = event.target.closest("[data-mobile-edit-menu-transaction]");
  if (editTransactionButton) {
    const item = [...state.records, ...(state.summary?.recent || [])].find((row) => row.id === Number(editTransactionButton.dataset.mobileEditMenuTransaction));
    selectMobileTransactionForEdit(item, "list");
    return;
  }
  const transactionButton = event.target.closest("[data-delete-transaction]");
  if (transactionButton) {
    await deleteMobileTransaction(transactionButton.dataset.deleteTransaction);
    return;
  }
  const recurring = event.target.closest("[data-generate-recurring]");
  const member = event.target.closest("[data-delete-member]");
  const user = event.target.closest("[data-delete-user]");
  if (!recurring && !member && !user) return;
  try {
    if (recurring) {
      await api("/api/recurring/" + recurring.dataset.generateRecurring + "/generate", {
        method: "POST", body: JSON.stringify({ month: selectedMonth }),
      });
      toast("已生成本月流水");
    } else {
      const name = (member || user).closest(".family-row").querySelector("strong").textContent;
      if (!window.confirm(member ? `确定移除家庭成员“${name}”？` : `确定删除“${name}”的登录账号？`)) return;
      const path = member ? "/api/members/" + member.dataset.deleteMember : "/api/member-accounts/" + user.dataset.deleteUser;
      await api(path, { method: "DELETE" });
      toast("已删除");
    }
    await load();
  } catch (error) {
    toast(error.message);
  }
});

bindEntry(load, toast);
bindExport(toast);
bindTransfer($("#mEditTransactionForm"));
load().catch(() => toast("加载失败，请重新登录"));

// Rotate the four supplied GIFs while the home screen is visible.
const homeRabbit = $("#homeRabbit");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
let rabbitIndex = 1;
setInterval(() => {
  if (document.hidden || reducedMotion.matches || ! $('[data-module="home"]').classList.contains("active")) return;
  rabbitIndex = rabbitIndex % 4 + 1;
  homeRabbit.src = "/static/home-rabbit-" + rabbitIndex + ".gif";
  document.querySelectorAll(".home-carousel-indicators i").forEach((dot, index) => dot.classList.toggle("is-current", index === rabbitIndex - 1));
}, 6000);
