const state = {
  accounts: [],
  categories: [],
  members: [],
  budgets: [],
  summary: null,
  records: [],
  currentUser: null,
  dayRecords: [],
  selectedDate: "",
};
const roleNames = { personal: "个人账本", household_admin: "家庭管理员", editor: "可记账成员", viewer: "只读成员", super_admin: "超级管理员" };

const money = new Intl.NumberFormat("zh-CN", {
  style: "currency",
  currency: "CNY",
  maximumFractionDigits: 2,
});

const currentMonth = localDay().slice(0, 7);
let selectedMonth = currentMonth;
let loadSequence = 0;
let recordsSequence = 0;
const statsPickers = new Map(Array.from(document.querySelectorAll("[data-stat-key]"), element => {
  const key = element.dataset.statKey;
  return [key, new StatsPicker(element, () => loadStatsPanel(key).catch(error => toast(error.message)))];
}));
const statsRequests = new Map();
const appliedStats = new Map();

function $(selector) {
  return document.querySelector(selector);
}

function toast(message) {
  const dialog = document.querySelector("dialog[open]");
  if (dialog) {
    let feedback = dialog.querySelector(".dialog-feedback");
    if (!feedback) {
      feedback = document.createElement("p");
      feedback.className = "dialog-feedback";
      feedback.setAttribute("role", "status");
      dialog.append(feedback);
      dialog.addEventListener("close", () => feedback.textContent = "");
    }
    feedback.textContent = message;
    feedback.scrollIntoView({ block: "nearest" });
    return;
  }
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
  const days = new Map();
  for (const item of rows) {
    if (!days.has(item.occurred_on)) days.set(item.occurred_on, []);
    days.get(item.occurred_on).push(item);
  }

  el.innerHTML = Array.from(days, ([date, items]) => {
    const totals = { income: 0, expense: 0 };
    for (const item of items) {
      if (item.type === "income" || item.type === "expense") {
        totals[item.type] += Math.round(Number(item.amount) * 100);
      }
    }
    const dateLabel = new Date(`${date}T00:00:00Z`).toLocaleDateString("zh-CN", {
      year: "numeric", month: "long", day: "numeric", weekday: "short", timeZone: "UTC",
    });
    const dayTotals = Object.entries(totals).filter(([, total]) => total > 0)
      .map(([type, total]) => `<span>${typeText(type)} <b class="${type}">${money.format(total / 100)}</b></span>`).join("");
    const records = items.map((item) => {
        const sign = item.type === "income" ? "+" : item.type === "expense" ? "-" : "";
        const amountClass = item.type === "income" ? "income" : item.type === "expense" ? "expense" : "";
        const category = item.category_name || (item.type === "transfer" ? "转账" : "未分类");
        const account = item.type === "transfer" ? `${item.account_name} → ${item.to_account_name || ""}` : item.account_name;
        const editable = canEditTransactions(item);
        const tag = editable ? "button" : "div";
        return `
          <${tag} class="record-row" ${editable ? `type="button" data-mobile-edit-menu-transaction="${item.id}"` : ""}>
            <span class="record-icon" style="--record-color:${safeColor(item.category_color)}" aria-hidden="true">${esc(item.type === "transfer" ? "⇄" : Array.from(category)[0])}</span>
            <span class="record-main">
              <strong>${esc(category)}</strong>
              <small>${esc(account)} · ${esc(item.member_name)}</small>
              ${item.note ? `<small class="record-note">${esc(item.note)}</small>` : ""}
            </span>
            <span class="record-value"><strong class="${amountClass}">${sign}${money.format(item.amount)}</strong>${editable ? '<span class="record-chevron" aria-hidden="true">›</span>' : ""}</span>
          </${tag}>
        `;
      }).join("");
    return `<section class="records-day"><header class="records-day-head"><h3>${esc(dateLabel)}</h3><div class="records-day-totals">${dayTotals}</div></header>${records}</section>`;
  }).join("") || '<p class="records-empty muted">暂无数据。</p>';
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

function canEditTransactions(item) {
  const user = state.currentUser;
  if (item && (!item.affects_balance || item.owner_id !== user?.id || item.member_id !== user.member_id)) return false;
  return ["personal", "household_admin"].includes(user?.role)
    || (user?.role === "editor" && (!item || item.creator_id === user.id));
}

function renderMobileDayRecords() {
  const list = $("#mDayRecordsList");
  list.innerHTML = state.dayRecords.length
    ? state.dayRecords.map((item) => `
        <button class="mobile-day-record" type="button" data-mobile-edit-transaction="${item.id}" ${canEditTransactions(item) ? "" : "disabled"}>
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
  category.closest("label").hidden = type === "transfer";
  syncTransfer(form);
  form.elements.to_account_id.closest("label").hidden = type !== "transfer";
  form.querySelector("[data-edit-account-title]").textContent = type === "transfer" ? "转出账户" : "账户";
}

function selectMobileTransactionForEdit(item, source) {
  if (!item || !canEditTransactions(item)) return;
  const form = $("#mEditTransactionForm");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  field("type").value = item.type;
  field("account_id").innerHTML = optionList(state.accounts.filter(row => !row.historical));
  field("to_account_id").innerHTML = optionList(state.accounts.filter(row => !row.historical));
  syncMobileEditFields();
  field("id").value = item.id;
  form.dataset.version = item.version;
  form.dataset.source = source;
  field("amount").value = item.amount;
  field("category_id").value = item.category_id || "";
  field("account_id").value = item.account_id;
  field("to_account_id").value = item.to_account_id || "";
  syncTransfer(form);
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

function openCreateMobileDayTransaction(source = "calendar") {
  if (!canEditTransactions()) return;
  const form = $("#mEditTransactionForm");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  form.reset();
  field("id").value = "";
  delete form.dataset.version;
  form.dataset.source = source;
  field("type").value = "expense";
  field("account_id").innerHTML = optionList(state.accounts.filter(row => !row.historical));
  field("to_account_id").innerHTML = optionList(state.accounts.filter(row => !row.historical));
  syncMobileEditFields();
  field("occurred_on").value = source === "calendar" ? state.selectedDate : localDay();
  $("#mTransactionFormTitle").textContent = "新增流水";
  $("#mManualEntryTitle").textContent = "手动记账";
  $("#mDayTextEntrySection").classList.toggle("hidden", source !== "calendar");
  $("#mDayTextEntryForm").reset();
  form.querySelector('button[type="submit"]').textContent = "保存新增";
  $("#mDeleteEditingTransaction").classList.add("hidden");
  $("#mDayRecordsDialog").close();
  $("#mEditTransactionDialog").showModal();
}

function renderStatsPanel(key, summary) {
  if (key === "overview") {
    state.summary = summary;
    $("#mIncome").textContent = money.format(summary.income);
    $("#mExpense").textContent = money.format(summary.expense);
    $("#mNet").textContent = money.format(summary.net);
    $("#mWorth").textContent = money.format(summary.periodNetWorth);
  } else if (key === "categories") {
    renderShareChart($("#mPie"), $("#mLegend"), summary.categoryTotals, money);
  } else if (key === "members") {
    renderBarList("#mMemberBars", summary.memberTotals.map(row => ({ ...row, color: "#5eead4" })), "name", "expense");
  } else if (key === "calendar") {
    renderStatsCalendar($("#mDailyCalendar"), summary, money);
  }
}

function summaryRequest(cache, query) {
  if (!cache.has(query)) cache.set(query, api("/api/summary?" + query));
  return cache.get(query);
}

async function loadStatsPanel(key, cache = new Map()) {
  const picker = statsPickers.get(key);
  const selection = { period: picker.period, date: picker.date };
  const query = selection.period === "month" ? "month=" + selection.date.slice(0, 7) : picker.query;
  const sequence = (statsRequests.get(key) || 0) + 1;
  statsRequests.set(key, sequence);
  const panel = document.querySelector(`[data-stat-panel="${key}"]`);
  panel.setAttribute("aria-busy", "true");
  try {
    const summary = await summaryRequest(cache, query);
    if (statsRequests.get(key) !== sequence) return;
    renderStatsPanel(key, summary);
    appliedStats.set(key, selection);
  } catch (error) {
    if (statsRequests.get(key) !== sequence) return;
    const previous = appliedStats.get(key);
    if (previous) picker.select(previous.period, previous.date, false);
    throw error;
  } finally {
    if (statsRequests.get(key) === sequence) panel.removeAttribute("aria-busy");
  }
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
  const canManage = ["personal", "household_admin"].includes(state.currentUser.role);
  $("#mBudgetList").innerHTML = state.budgets.map(item => {
    const category = state.categories.find(row => row.id === item.category_id);
    const button = canManage ? `<button class="manage-edit" type="button" data-family-open="${category ? "categoryBudget" : "totalBudget"}" data-budget-category="${item.category_id || ""}">调整</button>` : "";
    return `<div class="manage-row"><div><strong>${esc(category?.name || "总预算")}</strong></div><b>${money.format(item.amount)}</b>${button}</div>`;
  }).join("") || '<p class="muted">暂无预算</p>';
  $("#mCategoryList").innerHTML = ["expense", "income"].map(type => {
    const items = state.categories.filter(item => item.type === type);
    const tag = canManage ? "button" : "div";
    return `<section class="category-group"><h3>${typeText(type)}分类 <small>${items.length}</small></h3>
      <div class="category-grid">${items.map(item => `<${tag} class="category-tile" ${canManage ? `type="button" data-family-open="editCategoryColor" data-category-id="${item.id}" aria-label="更换${esc(item.name)}的颜色"` : ""}><i style="background:${safeColor(item.color)}" aria-hidden="true"></i><span>${esc(item.name)}</span></${tag}>`).join("") || '<p class="muted">暂无分类</p>'}</div></section>`;
  }).join("");
  $("#familyMemberCount").textContent = state.members.length + " 位家庭成员";
  const admin = ["household_admin", "super_admin"].includes(state.currentUser.role);
  function familyRow(name, detail, button) {
    return `<div class="family-row"><i aria-hidden="true">${esc(Array.from(name)[0] || "·")}</i><div><strong>${esc(name)}</strong><small>${esc(detail)}</small></div><div class="family-row-actions">${button}</div></div>`;
  }
  $("#mMemberList").innerHTML = state.members.map(item => {
    const myself = item.id === state.currentUser.member_id;
    const remove = admin && !item.retired && !myself && !state.users.some(user => user.member_id === item.id)
      ? `<button type="button" data-delete-member="${item.id}" aria-haspopup="dialog" aria-controls="familyRemovalDialog">移除</button>` : "";
    const edit = admin || myself ? `<button class="manage-edit" type="button" data-family-open="editMember" data-member-id="${item.id}">编辑</button>` : "";
    return familyRow(item.name, (item.retired ? "已退出" : item.role) + (myself ? " · 我" : ""), edit + remove);
  }).join("") || '<p class="muted">暂无成员</p>';
  if (admin) $("#mUserList").innerHTML = state.users.map(item => {
    const own = item.id === state.currentUser.id;
    const remove = !own && item.role !== "super_admin"
      ? `<button type="button" data-delete-user="${item.id}" aria-haspopup="dialog" aria-controls="familyRemovalDialog">移除</button>` : "";
    const edit = !own && item.role !== "super_admin" ? `<button class="manage-edit" type="button" data-family-open="editLogin" data-user-id="${item.id}">授权</button>` : "";
    return familyRow(item.display_name, [item.username, item.member_name, roleNames[item.role], own ? "当前账号" : "", item.enabled === 0 ? "已停用" : ""].filter(Boolean).join(" · "), edit + remove);
  }).join("") || '<p class="muted">暂无登录账号</p>';
  const accountTotal = state.accounts.reduce((sum, item) => sum + item.balance, 0);
  $("#accountBalanceTotal").textContent = money.format(accountTotal);
  $("#accountCount").textContent = state.accounts.length + " 个账户";
  const accountTypes = { wallet: "电子钱包", debit: "银行卡", credit: "信用卡", cash: "现金" };
  $("#mAccountList").innerHTML = state.accounts.map(item => `<div class="manage-row account-row"><i aria-hidden="true" style="background:${safeColor(item.color)}22">${esc((accountTypes[item.type] || "账户")[0])}</i><div><strong>${esc(item.name)}</strong><small>${esc(accountTypes[item.type] || item.type)}</small></div><b>${money.format(item.balance)}</b></div>`).join("") || '<p class="muted">暂无账户</p>';
}

function renderSelects() {
  renderEntry(state);
  renderFilterChoices($("#mFilterForm"), state);
  $("#mBudgetCategory").innerHTML = optionList(typedCategories("expense"));
}

function renderAll() {
  document.querySelectorAll("[data-family-name]").forEach(el => el.textContent = state.household.name);
  document.querySelectorAll("[data-profile-name]").forEach(el => el.textContent = state.currentUser.display_name);
  document.querySelectorAll("[data-profile-avatar]").forEach(el => el.textContent = Array.from(state.currentUser.display_name)[0]);
  document.querySelectorAll("[data-profile-username]").forEach(el => el.textContent = state.currentUser.username);
  document.querySelectorAll("[data-profile-wechat-status]").forEach(el => el.hidden = !state.currentUser.wechat_bound);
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
  const cache = new Map();
  const stats = Promise.all(Array.from(statsPickers.keys(), key => loadStatsPanel(key, cache)));
  const [bootstrap, budget] = await Promise.all([
    api("/api/bootstrap?month=" + selectedMonth),
    summaryRequest(cache, "month=" + selectedMonth),
    stats,
  ]);
  if (sequence !== loadSequence) return;
  Object.assign(state, bootstrap, { budgetExpense: budget.expense });
  renderAll();
  await loadMobileRecords();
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
  if (target === "home") scheduleRabbit();
  window.scrollTo(0, 0);
}
moduleTabs.forEach(tab => tab.addEventListener("click", () => showModule(tab.dataset.moduleTarget)));
document.querySelectorAll("[data-home-target]").forEach(button => {
  button.addEventListener("click", () => showModule(button.dataset.homeTarget));
  button.disabled = false;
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

$("#mMonthInput").value = selectedMonth;
$("#mMonthInput").addEventListener("change", async (event) => {
  selectedMonth = event.currentTarget.value || localDay().slice(0, 7);
  event.currentTarget.value = selectedMonth;
  await load().catch(error => toast(error.message));
});

$("[data-export-open]").addEventListener("click", () => $("#recordExportDialog").showModal());

document.querySelectorAll("[data-entry-open]").forEach(button => button.addEventListener("click", () => {
  if (!state.currentUser) return toast("正在加载账本，请稍后再试");
  if (!canEditTransactions()) return;
  document.getElementById(button.dataset.entryOpen).showModal();
}));
document.querySelectorAll(".entry-dialog").forEach(dialog => {
  const busy = () => Boolean(dialog.querySelector('[type="submit"]:disabled'));
  dialog.querySelector("[data-entry-close]").addEventListener("click", () => { if (!busy()) dialog.close(); });
  dialog.addEventListener("cancel", event => { if (busy()) event.preventDefault(); });
});

const categoryColorForm = $("#mCategoryColorForm");
function renderCategoryColorPreview() {
  const color = safeColor(categoryColorForm.elements.color.value).toLowerCase();
  categoryColorForm.querySelector("[data-category-color-swatch]").style.backgroundColor = color;
  categoryColorForm.querySelector("[data-category-color-code]").textContent = color.toUpperCase();
  categoryColorForm.querySelectorAll("[data-category-color]").forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.categoryColor === color));
  });
}
categoryColorForm.addEventListener("click", event => {
  const swatch = event.target.closest("[data-category-color]");
  if (!swatch) return;
  categoryColorForm.elements.color.value = swatch.dataset.categoryColor;
  renderCategoryColorPreview();
});
categoryColorForm.elements.color.addEventListener("input", renderCategoryColorPreview);
categoryColorForm.elements.color.addEventListener("change", renderCategoryColorPreview);

const categoryList = $("#mCategoryList");
let categoryPress = null;
function cancelCategoryPress() {
  if (!categoryPress) return;
  clearTimeout(categoryPress.timer);
  categoryPress = null;
}
categoryList.addEventListener("pointerdown", event => {
  const button = event.target.closest("button[data-category-id]");
  if (!button || !event.isPrimary || event.button !== 0) return;
  cancelCategoryPress();
  categoryPress = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, timer: setTimeout(() => {
    categoryPress = null;
    if (button.isConnected && button.closest(".subview").classList.contains("active") && button.closest(".module").classList.contains("active")) button.click();
  }, 450) };
});
document.addEventListener("pointermove", event => {
  if (categoryPress?.pointerId === event.pointerId && Math.hypot(event.clientX - categoryPress.x, event.clientY - categoryPress.y) > 10) cancelCategoryPress();
}, { passive: true });
for (const type of ["pointerup", "pointercancel"]) {
  document.addEventListener(type, event => { if (categoryPress?.pointerId === event.pointerId) cancelCategoryPress(); });
}
document.addEventListener("scroll", cancelCategoryPress, { passive: true, capture: true });
categoryList.addEventListener("contextmenu", event => {
  const button = event.target.closest("button[data-category-id]");
  if (!button) return;
  event.preventDefault();
  cancelCategoryPress();
  if (!$("#editCategoryColor").open) button.click();
});

document.addEventListener("click", event => {
    const button = event.target.closest("[data-family-open]");
    if (!button) return;
    const dialog = document.getElementById(button.dataset.familyOpen);
    if (dialog.open) return;
    if (!state.currentUser) return toast("正在加载家庭资料，请稍后再试");
    const form = dialog.querySelector("form");
    form.reset();
    form.querySelector(".family-error").textContent = "";
    delete form.dataset.targetId;
    if (dialog.id === "renameFamily") form.elements.name.value = state.household.name;
    if (dialog.id === "addLogin") form.elements.member_id.innerHTML = optionList(state.members.filter(row => !row.retired && !state.users.some(u => u.member_id === row.id)));
    if (dialog.id === "editCategoryColor") {
      const item = state.categories.find(row => row.id === Number(button.dataset.categoryId));
      if (!item || !canEditTransactions()) return toast("当前分类无法修改，请刷新后重试");
      form.dataset.targetId = item.id;
      form.elements.color.value = safeColor(item.color).toLowerCase();
      form.querySelector("[data-category-color-name]").textContent = item.name;
      form.querySelector("[data-category-color-type]").textContent = typeText(item.type) + "分类";
      renderCategoryColorPreview();
    }
    if (dialog.id === "editMember") {
      const item = state.members.find(row => row.id === Number(button.dataset.memberId));
      if (!item) return toast("成员不存在，请刷新后重试");
      const admin = ["household_admin", "super_admin"].includes(state.currentUser.role);
      form.dataset.targetId = item.id;
      form.elements.name.value = item.name;
      form.elements.role.value = item.role;
      form.elements.role.disabled = !admin;
      form.querySelector("[data-admin-member-field]").hidden = !admin;
    }
    if (dialog.id === "editLogin") {
      const id = Number(button.dataset.userId || state.currentUser.id);
      const own = id === state.currentUser.id;
      dialog.querySelector("h2").textContent = own ? "账号与密码" : "设置家庭权限";
      const item = own ? state.currentUser : state.users.find(row => row.id === id);
      if (!item) return toast("账号不存在，请刷新后重试");
      form.dataset.targetId = item.id;
      form.elements.username.value = item.username;
      form.elements.display_name.value = item.display_name;
      form.elements.member_id.innerHTML = optionList(state.members.filter(row => !row.retired));
      form.elements.member_id.value = item.member_id;
      form.elements.role.value = item.role;
      form.querySelectorAll("[data-other-account-field]").forEach(label => { label.hidden = own; label.querySelector("select").disabled = own; });
      for (const input of form.querySelectorAll("input,select[name=member_id]")) {
        if (input.name === "unlink_wechat") continue;
        input.closest("label").hidden = !own || input.name === "member_id";
        input.disabled = !own || input.name === "member_id";
      }
      form.querySelector("[data-own-account-field]").hidden = !own;
      form.elements.current_password.disabled = !own;
      const canUnlink = own && state.currentUser.wechat_bound;
      form.querySelector("[data-wechat-binding-field]").hidden = !canUnlink;
      form.elements.unlink_wechat.disabled = !canUnlink;
    }
    if (dialog.id === "totalBudget") form.elements.amount.value = state.budgets.find(row => row.category_id === null)?.amount ?? "";
    if (dialog.id === "categoryBudget") {
      form.elements.category_id.innerHTML = optionList(typedCategories("expense"));
      if (button.dataset.budgetCategory) form.elements.category_id.value = button.dataset.budgetCategory;
      form.elements.amount.value = state.budgets.find(row => String(row.category_id) === form.elements.category_id.value)?.amount ?? "";
    }
    dialog.showModal();
    if (dialog.id === "editCategoryColor") {
      (form.querySelector('[data-category-color][aria-pressed="true"]') || form.querySelector("[data-category-color]")).focus({ preventScroll: true });
    } else form.querySelector("input:enabled,select:enabled")?.focus();
});
$("#mBudgetCategory").addEventListener("change", event => {
  event.currentTarget.form.elements.amount.value = state.budgets.find(row => String(row.category_id) === event.currentTarget.value)?.amount ?? "";
});
const familyActions = {
  totalBudget: ["/api/budgets", "POST", "预算已保存"],
  categoryBudget: ["/api/budgets", "POST", "分类预算已保存"],
  addCategory: ["/api/categories", "POST", "分类已添加"],
  editCategoryColor: ["/api/categories", "PATCH", "分类颜色已更新"],
  addAccount: ["/api/accounts", "POST", "账户已添加"],
  renameFamily: ["/api/household", "PATCH", "家庭名称已更新"],
  addMember: ["/api/members", "POST", "成员已添加"],
  addLogin: ["/api/member-accounts", "POST", "登录账号已创建"],
  editLogin: ["/api/member-accounts", "PATCH", "登录账号已更新"],
  editMember: ["/api/members", "PATCH", "家庭成员已更新"]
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
      if (dialog.id === "editLogin" && data.password !== data.confirm_password) throw new Error("两次输入的新密码不一致");
      if (dialog.id === "editLogin") delete data.confirm_password;
      if (dialog.id === "editLogin" && data.unlink_wechat) data.unlink_wechat = true;
      if (path === "/api/budgets") data.month = selectedMonth;
      if (dialog.id === "addCategory" || dialog.id === "addAccount") data.color = "#38bdf8";
      await api(form.dataset.targetId ? `${path}/${form.dataset.targetId}` : path, { method, body: JSON.stringify(data) });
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

bindStatsCalendar($("#mDailyCalendar"), statsPickers.get("calendar"), openMobileDayRecords, toast);

$("#mDayRecordsDialog").addEventListener("click", (event) => {
  const editButton = event.target.closest("[data-mobile-edit-transaction]");
  if (editButton) selectMobileTransactionForEdit(state.dayRecords.find(row => row.id === Number(editButton.dataset.mobileEditTransaction)), "calendar");
  if (event.target.closest("[data-close-mobile-day-dialog]")) $("#mDayRecordsDialog").close();
});
$("#mAddDayTransaction").addEventListener("click", () => openCreateMobileDayTransaction());
$("#mDayTextEntryForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = form.querySelector('[type="submit"]');
  if (editingTransactionBusy()) return;
  const text = new FormData(form).get("text") || "";
  submit.disabled = true;
  try {
    await api("/api/text-transactions", { method: "POST", body: JSON.stringify({ text, occurred_on: state.selectedDate }) });
    form.reset();
    $("#mEditTransactionDialog").close();
    toast("文字记账已保存");
    await load();
    await openMobileDayRecords(state.selectedDate);
  } catch (error) {
    toast(error.message.includes("missing amount") ? "没有识别到金额" : error.message);
  } finally {
    submit.disabled = false;
  }
});

const editDialog = $("#mEditTransactionDialog");
function editingTransactionBusy() {
  return Boolean(editDialog.querySelector('[type="submit"]:disabled'));
}
$("#mEditTransactionDialog").addEventListener("click", (event) => {
  if (event.target.closest("[data-close-mobile-edit-dialog]") && !editingTransactionBusy()) editDialog.close();
});
editDialog.addEventListener("cancel", event => { if (editingTransactionBusy()) event.preventDefault(); });

$("#mEditTransactionForm").querySelector('[name="type"]').addEventListener("change", syncMobileEditFields);
$("#mEditTransactionForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = form.querySelector('[type="submit"]');
  if (editingTransactionBusy()) return;
  const data = Object.fromEntries(new FormData(form).entries());
  const id = data.id;
  delete data.id;
  if (id) data.version = form.dataset.version;
  submit.disabled = true;
  try {
    await api(id ? `/api/transactions/${id}` : "/api/transactions", { method: id ? "PATCH" : "POST", body: JSON.stringify(data) });
    $("#mEditTransactionDialog").close();
    toast(id ? "流水已更新" : "流水已新增");
    const fromCalendar = $("#mEditTransactionForm").dataset.source === "calendar";
    if (fromCalendar) {
      const picker = statsPickers.get("calendar");
      picker.select(picker.period, data.occurred_on, false);
    }
    await load();
    if (fromCalendar) await openMobileDayRecords(data.occurred_on);
  } catch (error) {
    toast(error.message);
  } finally {
    submit.disabled = false;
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
  if (editingTransactionBusy()) return;
  deleteMobileTransaction($("#mEditTransactionForm").querySelector('[name="id"]').value);
});

bindRecordFilter($("#mFilterForm"), loadMobileRecords);

const viewButtons = document.querySelectorAll("[data-view]");
viewButtons.forEach(button => {
  button.addEventListener("click", async () => {
    if (button.getAttribute("aria-pressed") === "true") return;
    viewButtons.forEach(item => item.disabled = true);
    try {
      await api("/api/me/active-ledger", {method:"POST", body:JSON.stringify({kind:button.dataset.view})});
      location.replace("/mobile");
    } catch (error) {
      viewButtons.forEach(item => item.disabled = false);
      toast(error.message);
    }
  });
});

const familyRemovalDialog = $("#familyRemovalDialog");
const familyRemovalCancel = familyRemovalDialog.querySelector("[data-family-removal-cancel]");
const familyRemovalConfirm = familyRemovalDialog.querySelector("[data-family-removal-confirm]");
const familyRemovalError = familyRemovalDialog.querySelector(".family-error");
let pendingFamilyRemoval;

function confirmFamilyRemoval(button, isMember) {
  const name = button.closest(".family-row").querySelector("strong").textContent;
  const action = isMember ? "确认移除" : "确认移除";
  pendingFamilyRemoval = {
    path: isMember ? "/api/members/" + button.dataset.deleteMember : "/api/member-accounts/" + button.dataset.deleteUser,
    action,
    success: isMember ? "成员已移除" : "已移出家庭",
  };
  $("#familyRemovalTitle").textContent = isMember ? "移除家庭成员" : "移出家庭";
  $("#familyRemovalMessage").textContent = isMember ? `确定移除家庭成员“${name}”？` : `确定将“${name}”移出家庭？`;
  $("#familyRemovalHint").textContent = isMember ? "移除后，该成员将从家庭成员列表中删除。" : "立即取消家庭访问，保留账号和家庭历史。本人可在 30 天内领取个人数据。";
  familyRemovalConfirm.textContent = action;
  familyRemovalError.textContent = "";
  familyRemovalDialog.showModal();
  familyRemovalCancel.focus();
}

familyRemovalCancel.addEventListener("click", () => familyRemovalDialog.close());
familyRemovalDialog.addEventListener("cancel", event => {
  if (familyRemovalConfirm.disabled) event.preventDefault();
});
familyRemovalDialog.addEventListener("close", () => {
  if (!familyRemovalDialog.open) pendingFamilyRemoval = null;
});
familyRemovalConfirm.addEventListener("click", async () => {
  if (!pendingFamilyRemoval || familyRemovalConfirm.disabled) return;
  const { path, action, success } = pendingFamilyRemoval;
  familyRemovalCancel.disabled = familyRemovalConfirm.disabled = true;
  familyRemovalConfirm.textContent = "处理中…";
  familyRemovalError.textContent = "";
  try {
    await api(path, { method: "DELETE" });
  } catch (error) {
    const messages = { "member in use": "该成员仍有关联流水，暂时无法移除。", "not found": "该记录已不存在，请刷新后重试。" };
    familyRemovalError.textContent = messages[error.message] || error.message;
    return;
  } finally {
    familyRemovalCancel.disabled = familyRemovalConfirm.disabled = false;
    familyRemovalConfirm.textContent = action;
  }
  familyRemovalDialog.close();
  toast(success);
  await load().catch(() => toast(success + "，请刷新查看"));
});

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
  const member = event.target.closest("[data-delete-member]");
  const user = event.target.closest("[data-delete-user]");
  if (member || user) confirmFamilyRemoval(member || user, Boolean(member));
});

bindEntry(load, toast);
bindExport(toast);
bindTransfer($("#mEditTransactionForm"));
// Let requests for the initial view finish before changing the session's ledger view.
load().catch(() => toast("加载失败，请重新登录")).finally(() => {
  viewButtons.forEach(button => button.disabled = false);
});

// Keep the small still image visible while the next animation loads.
const homeRabbit = $("#homeRabbit");
const stillRabbit = homeRabbit.getAttribute("src");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
let rabbitIndex = 0;
let rabbitTimer;
let rabbitLoading = false;
function scheduleRabbit() {
  clearTimeout(rabbitTimer);
  if (rabbitLoading || document.hidden || reducedMotion.matches || !$('[data-module="home"]').classList.contains("active")) return;
  rabbitTimer = setTimeout(async () => {
    rabbitLoading = true;
    const index = rabbitIndex % 4 + 1;
    const next = new Image();
    next.src = `/static/home-rabbit-${index}-clear-v2.webp?v=3`;
    try {
      await next.decode();
      if (!document.hidden && !reducedMotion.matches && $('[data-module="home"]').classList.contains("active")) {
        homeRabbit.src = next.src;
        rabbitIndex = index;
      }
    } catch { /* The current image stays visible if the animation cannot load. */ }
    rabbitLoading = false;
    scheduleRabbit();
  }, rabbitIndex === 0 ? 800 : 6000);
}
document.addEventListener("visibilitychange", scheduleRabbit);
reducedMotion.addEventListener("change", () => {
  if (reducedMotion.matches) homeRabbit.src = stillRabbit;
  scheduleRabbit();
});
scheduleRabbit();
