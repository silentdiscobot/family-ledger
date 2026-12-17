const page = document.documentElement.dataset.page || "dashboard";
window.addEventListener("pageshow", (event) => {
  if (event.persisted) window.location.reload();
});

const state = {
  accounts: [],
  categories: [],
  members: [],
  budgets: [],
  recurring: [],
  assets: [],
  users: [],
  currentUser: null,
  summary: null,
  transactions: [],
  dayRecords: [],
  selectedDate: "",
};

const money = new Intl.NumberFormat("zh-CN", {
  style: "currency",
  currency: "CNY",
  maximumFractionDigits: 2,
});

const titles = {
  dashboard: ["Family Finance", "家庭财务操作台"],
  entry: ["Quick Entry", "记一笔"],
  records: ["Transactions", "流水查询"],
  budget: ["Budget", "预算管理"],
  accounts: ["Accounts", "账户管理"],
  categories: ["Categories", "分类管理"],
  members: ["Members", "家庭成员"],
  recurring: ["Recurring", "周期账单"],
  assets: ["Balance Sheet", "资产负债"],
  "import-export": ["Data", "导入导出"],
};

const monthInput = document.querySelector("#monthInput");
const calendarMonthInput = document.querySelector("#calendarMonthInput");
monthInput.value = localDay().slice(0, 7);
if (calendarMonthInput) calendarMonthInput.value = monthInput.value;
const currentTitle = titles[page] || titles.dashboard;
document.querySelector("#pageKicker").textContent = currentTitle[0];
document.querySelector("#pageTitle").textContent = currentTitle[1];
document.querySelectorAll("nav a").forEach((link) => link.classList.toggle("active", link.dataset.page === page));
document.querySelectorAll(".page").forEach((view) => view.classList.toggle("active", view.dataset.view === page));

function $(selector) {
  return document.querySelector(selector);
}

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.add("show");
  window.setTimeout(() => el.classList.remove("show"), 1800);
}

function optionList(items, labelKey = "name") {
  return items.map((item) => `<option value="${item.id}">${esc(item[labelKey])}</option>`).join("");
}

function typedCategories(type) {
  return state.categories.filter((category) => category.type === type);
}

function typeText(type) {
  return { expense: "支出", income: "收入", transfer: "转账" }[type] || type;
}

function roleText(role) {
  return {
    super_admin: "超级管理员",
    household_admin: "家庭管理员",
    editor: "可记账成员",
    viewer: "只读成员",
  }[role] || role || "账号";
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
            <div class="bar-meta">
              <strong>${esc(row[labelKey])}</strong>
              <span>${money.format(row[valueKey])}</span>
            </div>
            <div class="bar-track"><div class="bar-fill" style="width:${width}%;background:${safeColor(row[colorKey])}"></div></div>
          </div>
        `;
      })
      .join("") || '<p class="muted">暂无数据。</p>';
}

function renderExpensePie() {
  const pie = $("#expensePie");
  const legend = $("#expenseLegend");
  if (!pie || !legend || !state.summary) return;
  const rows = expenseShares(state.summary.categoryTotals);
  const total = rows.reduce((sum, row) => sum + row.total, 0);
  if (!total) {
    pie.style.background = "conic-gradient(rgba(204, 235, 252, 0.9) 0deg 360deg)";
    pie.innerHTML = "<span>0%</span>";
    legend.innerHTML = '<p class="muted">暂无支出数据。</p>';
    return;
  }
  let cursor = 0;
  const segments = rows.map((row) => {
    const start = cursor;
    const degrees = (row.total / total) * 360;
    cursor += degrees;
    return `${safeColor(row.color)} ${start}deg ${cursor}deg`;
  });
  pie.style.background = `conic-gradient(${segments.join(", ")})`;
  const top = rows[0];
  pie.innerHTML = `<span>${Math.round((top.total / total) * 100)}%</span>`;
  legend.innerHTML = rows
    .map(
      (row) => `
        <div class="legend-item">
          <i style="background:${safeColor(row.color)}"></i>
          <span>${esc(row.category)}</span>
          <strong>${Math.round((row.total / total) * 100)}%</strong>
        </div>
      `,
    )
    .join("");
}

function transactionRows(items) {
  return items
    .map((item) => {
      const sign = item.type === "income" ? "+" : item.type === "expense" ? "-" : "";
      const amountClass = item.type === "income" ? "income" : item.type === "expense" ? "expense" : "";
      const account = item.type === "transfer" && item.to_account_name ? `${esc(item.account_name)} -> ${esc(item.to_account_name)}` : esc(item.account_name);
      return `
        <tr>
          <td>${esc(item.occurred_on)}</td>
          <td><span class="pill">${esc(typeText(item.type))}</span></td>
          <td>${esc(item.category_name || (item.type === "transfer" ? "转账" : "未分类"))}</td>
          <td>${account}</td>
          <td>${esc(item.member_name)}</td>
          <td>${esc(item.note || "")}</td>
          <td class="${amountClass}">${sign}${money.format(item.amount)}</td>
          <td><div class="table-row-actions"><button class="table-edit-btn" type="button" data-edit-menu-transaction="${item.id}">修改</button><button class="table-delete-btn" type="button" data-delete-transaction="${item.id}">删除</button></div></td>
        </tr>
      `;
    })
    .join("");
}

function renderDailyCalendar() {
  const calendar = $("#dailyCalendar");
  if (!calendar || !state.summary) return;

  const [year, month] = state.summary.month.split("-").map(Number);
  const firstWeekday = new Date(year, month - 1, 1).getDay();
  const daysInMonth = new Date(year, month, 0).getDate();
  const dailyTotals = new Map();
  state.summary.trend.forEach((row) => {
    const day = Number(row.occurred_on.slice(-2));
    const totals = dailyTotals.get(day) || { income: 0, expense: 0 };
    if (row.type === "income" || row.type === "expense") totals[row.type] += Number(row.total);
    dailyTotals.set(day, totals);
  });

  const todayKey = localDay();
  const cells = Array.from({ length: firstWeekday }, () => '<div class="calendar-day is-empty" aria-hidden="true"></div>');
  for (let day = 1; day <= daysInMonth; day += 1) {
    const totals = dailyTotals.get(day) || { income: 0, expense: 0 };
    const dateKey = `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
    const amounts = [
      totals.income > 0 ? `<span class="calendar-income">+${money.format(totals.income)}</span>` : "",
      totals.expense > 0 ? `<span class="calendar-expense">-${money.format(totals.expense)}</span>` : "",
    ].join("");
    cells.push(`
      <button class="calendar-day${dateKey === todayKey ? " is-today" : ""}" type="button" data-calendar-date="${dateKey}" aria-label="查看 ${dateKey} 流水">
        <span class="calendar-date">${day}</span>
        <div class="calendar-amounts">${amounts}</div>
      </button>
    `);
  }
  calendar.innerHTML = cells.join("");
}

function canEditTransactions() {
  return ["super_admin", "household_admin", "editor"].includes(state.currentUser?.role);
}

function renderDayRecords() {
  const list = $("#dayRecordsList");
  if (!list) return;
  list.innerHTML = state.dayRecords.length
    ? state.dayRecords.map((item) => `
        <button class="day-record-item" type="button" data-edit-transaction="${item.id}" ${canEditTransactions() ? "" : "disabled"}>
          <span><strong>${esc(item.category_name || (item.type === "transfer" ? "转账" : "未分类"))}</strong><small>${esc(item.account_name)}${item.type === "transfer" && item.to_account_name ? ` → ${esc(item.to_account_name)}` : ""} · ${esc(item.member_name)}${item.note ? ` · ${esc(item.note)}` : ""}</small></span>
          <b class="${item.type === "income" ? "income" : item.type === "expense" ? "expense" : ""}">${item.type === "income" ? "+" : item.type === "expense" ? "-" : ""}${money.format(item.amount)}</b>
        </button>
      `).join("")
    : '<p class="muted">当天暂无流水。</p>';
}

async function openDayRecords(dateKey) {
  state.selectedDate = dateKey;
  state.dayRecords = await api(`/api/transactions?start=${dateKey}&end=${dateKey}`);
  $("#dayRecordsTitle").textContent = `${dateKey} 流水`;
  $("#addDayTransaction").classList.toggle("hidden", !canEditTransactions());
  renderDayRecords();
  if (!$("#dayRecordsDialog").open) $("#dayRecordsDialog").showModal();
}

function syncEditTransactionFields() {
  const form = $("#editTransactionForm");
  if (!form) return;
  const type = form.querySelector('[name="type"]').value;
  const category = form.querySelector('[name="category_id"]');
  category.innerHTML = type === "transfer" ? '<option value="">转账</option>' : optionList(typedCategories(type));
  category.disabled = type === "transfer";
  syncTransfer(form);
  form.querySelector(".edit-to-account").classList.toggle("hidden", type !== "transfer");
}

function selectTransactionForEdit(id) {
  const item = [...state.dayRecords, ...state.transactions, ...(state.summary?.recent || [])].find((row) => row.id === Number(id));
  if (!item || !canEditTransactions()) return;
  const form = $("#editTransactionForm");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  field("type").value = item.type;
  field("account_id").innerHTML = optionList(state.accounts);
  field("to_account_id").innerHTML = optionList(state.accounts);
  field("member_id").innerHTML = optionList(state.members);
  syncEditTransactionFields();
  field("id").value = item.id;
  form.dataset.version = item.version;
  field("amount").value = item.amount;
  field("category_id").value = item.category_id || "";
  field("account_id").value = item.account_id;
  field("to_account_id").value = item.to_account_id || "";
  syncTransfer(form);
  field("member_id").value = item.member_id;
  field("occurred_on").value = item.occurred_on;
  field("note").value = item.note || "";
  $("#transactionFormTitle").textContent = "修改流水";
  $("#manualEntryTitle").textContent = "修改详情";
  $("#dayTextEntrySection").classList.add("hidden");
  form.querySelector('button[type="submit"]').textContent = "保存修改";
  $("#deleteEditingTransaction").classList.remove("hidden");
  $("#dayRecordsDialog").close();
  $("#editTransactionDialog").showModal();
}

function openCreateDayTransaction() {
  if (!canEditTransactions()) return;
  const form = $("#editTransactionForm");
  const field = (name) => form.querySelector(`[name="${name}"]`);
  form.reset();
  field("id").value = "";
  delete form.dataset.version;
  field("type").value = "expense";
  field("account_id").innerHTML = optionList(state.accounts);
  field("to_account_id").innerHTML = optionList(state.accounts);
  field("member_id").innerHTML = optionList(state.members);
  syncEditTransactionFields();
  if (state.currentUser?.member_id) field("member_id").value = state.currentUser.member_id;
  field("occurred_on").value = state.selectedDate;
  $("#transactionFormTitle").textContent = "新增流水";
  $("#manualEntryTitle").textContent = "手动记账";
  $("#dayTextEntrySection").classList.remove("hidden");
  form.querySelector('button[type="submit"]').textContent = "保存新增";
  $("#deleteEditingTransaction").classList.add("hidden");
  $("#dayRecordsDialog").close();
  $("#editTransactionDialog").showModal();
}

function renderDashboard() {
  if (!state.summary) return;
  $("#incomeValue").textContent = money.format(state.summary.income);
  $("#expenseValue").textContent = money.format(state.summary.expense);
  $("#netValue").textContent = money.format(state.summary.net);
  $("#worthValue").textContent = money.format(state.summary.netWorth);
  renderBarList("#categoryBars", state.summary.categoryTotals.filter((row) => row.type === "expense"), "category", "total");
  renderExpensePie();
  renderDailyCalendar();
  renderBarList("#memberBars", state.summary.memberTotals.map((row) => ({ ...row, color: "#5eead4" })), "name", "expense");
  if ($("#recentRows")) {
    $("#recentRows").innerHTML = transactionRows(state.summary.recent);
  }
}

function renderSelects() {
  renderEntry(state);
  $("#recurringAccount").innerHTML = optionList(state.accounts);
  $("#recurringMember").innerHTML = optionList(state.members);
  $("#accountMemberSelect").innerHTML = optionList(state.members);
  if ($("#recurringCategory")) $("#recurringCategory").innerHTML = optionList(typedCategories($("#recurringType")?.value || "expense"));
  if ($("#budgetCategory")) $("#budgetCategory").innerHTML = optionList(typedCategories("expense"));
  if ($("#filterCategory")) $("#filterCategory").innerHTML = '<option value="">全部分类</option>' + optionList(state.categories);
  if ($("#filterAccount")) $("#filterAccount").innerHTML = '<option value="">全部账户</option>' + optionList(state.accounts);
  if ($("#filterMember")) $("#filterMember").innerHTML = '<option value="">全部成员</option>' + optionList(state.members);
}

function renderBrand() {
  if ($("#brandHouseholdName")) {
    $("#brandHouseholdName").textContent = state.household?.name || "家庭名称";
  }
}

function renderBudget() {
  if (!$("#budgetLabel")) return;
  const totalBudget = state.budgets.find((item) => item.category_id === null);
  const amount = totalBudget ? totalBudget.amount : state.summary.budget;
  const spent = state.summary.expense;
  const percent = amount > 0 ? Math.round((spent / amount) * 100) : 0;
  const degrees = Math.min(360, Math.round((percent / 100) * 360));
  $("#budgetLabel").textContent = `${money.format(spent)} / ${money.format(amount || 0)}`;
  $("#budgetPercent").textContent = `${percent}%`;
  $("#budgetRing").style.background = `conic-gradient(#38bdf8 ${degrees}deg, rgba(220, 242, 255, 0.8) ${degrees}deg)`;
  $("#budgetHint").textContent = amount > 0 && spent > amount ? "本月超出预算 " + money.format(spent - amount) : amount > 0 ? `本月预算还剩 ${money.format(Math.max(amount - spent, 0))}` : "设置预算后可追踪本月支出压力。";
  $("#budgetList").innerHTML =
    state.budgets
      .filter((budget) => budget.category_id !== null)
      .map((budget) => {
        const category = state.categories.find((item) => item.id === budget.category_id);
        return `<div class="list-item"><span>${esc(category?.name || "分类")}</span><strong>${money.format(budget.amount)}</strong></div>`;
      })
      .join("") || '<p class="muted">暂无分类预算。</p>';
}

function renderAccounts() {
  if (!$("#accountList")) return;
  $("#accountList").innerHTML = state.accounts
    .map(
      (account) => `
        <div class="account-item">
          <div class="account-name"><span class="dot" style="background:${safeColor(account.color)}"></span>${esc(account.name)}<small>${esc(account.type)}</small></div>
          <strong>${money.format(account.balance)}</strong>
        </div>
      `,
    )
    .join("");
}

function renderSettings() {
  if ($("#householdNameInput") && state.household?.name) {
    $("#householdNameInput").value = state.household.name;
  }
  if ($("#categoryList")) {
    $("#categoryList").innerHTML = state.categories
      .map((item) => `<div class="list-item"><span><i style="background:${safeColor(item.color)}"></i>${esc(item.name)}</span><strong>${esc(typeText(item.type))}</strong></div>`)
      .join("");
  }
  if ($("#memberList")) {
    $("#memberList").innerHTML = state.members
      .map((item) => {
        const user = state.users.find((account) => account.member_id === item.id);
        const status = user ? `账号：${user.username}` : "未创建账号";
        return `
          <div class="list-item managed-item">
            <span>${esc(item.name)}<small>${esc(status)}</small></span>
            <strong>${esc(item.role)}</strong>
            <button class="danger-btn" data-delete-member="${item.id}">删除</button>
          </div>
        `;
      })
      .join("");
  }
  if ($("#userList")) {
    $("#userList").innerHTML =
      state.users
        .map((item) => {
          const canDelete = item.id !== state.currentUser?.id && item.role !== "super_admin";
          return `
            <div class="list-item managed-item">
              <span>${esc(item.display_name)}<small>${esc(item.member_name || "未绑定成员")} · ${esc(item.username)}</small></span>
              <strong>${esc(roleText(item.role))}</strong>
              ${canDelete ? `<button class="danger-btn" data-delete-user="${item.id}">删除</button>` : '<em>当前账号</em>'}
            </div>
          `;
        })
        .join("") || '<p class="muted">暂无登录账号。</p>';
  }
}

function renderRecurring() {
  if (!$("#recurringList")) return;
  $("#recurringList").innerHTML =
    state.recurring
      .map(
        (item) => `
          <div class="list-item action-item">
            <span>${esc(item.name)}<small>每月 ${item.day_of_month} 日 · ${esc(item.category_name || (item.type === "transfer" ? "转账" : "未分类"))} · ${esc(item.account_name)}</small></span>
            <strong>${money.format(item.amount)}</strong>
            <button data-generate="${item.id}">生成本月</button>
          </div>
        `,
      )
      .join("") || '<p class="muted">暂无周期账单。</p>';
}

function renderAssets() {
  if (!$("#assetList")) return;
  const accountTotal = state.accounts.reduce((sum, item) => sum + item.balance, 0);
  $("#assetValue").textContent = money.format(state.summary.assetTotal);
  $("#liabilityValue").textContent = money.format(state.summary.liabilityTotal);
  $("#accountTotalValue").textContent = money.format(accountTotal);
  $("#assetNetValue").textContent = money.format(state.summary.netWorth);
  $("#assetList").innerHTML =
    state.assets
      .map((item) => `<div class="list-item"><span>${esc(item.name)}<small>${esc(item.note || "")}</small></span><strong class="${item.type === "liability" ? "expense" : "income"}">${money.format(item.amount)}</strong></div>`)
      .join("") || '<p class="muted">暂无资产负债条目。</p>';
}

async function loadTransactions(params = "") {
  state.transactions = await api(`/api/transactions${params}`);
  if ($("#transactionRows")) $("#transactionRows").innerHTML = transactionRows(state.transactions);
}

async function load() {
  const month = monthInput.value;
  if (calendarMonthInput && calendarMonthInput.value !== month) calendarMonthInput.value = month;
  const [bootstrap, summary] = await Promise.all([api(`/api/bootstrap?month=${month}`), api(`/api/summary?month=${month}`)]);
  Object.assign(state, bootstrap, { summary });
  renderBrand();
  renderSelects();
  renderDashboard();
  renderBudget();
  renderAccounts();
  renderSettings();
  renderRecurring();
  renderAssets();
  if (page === "records") await loadTransactions(recordParams($("#filterForm"), month));
  enforceRole(state.currentUser);
}

function bindForm(selector, path, success, payloadMapper = (data) => data) {
  const form = $(selector);
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form).entries());
    try {
      await api(path, { method: "POST", body: JSON.stringify(payloadMapper(data)) });
      form.reset();
      toast(success);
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
                : error.message;
      toast(message);
    }
  });
}

if ($("#recurringType")) $("#recurringType").addEventListener("change", renderSelects);
monthInput.addEventListener("change", () => {
  monthInput.value ||= localDay().slice(0, 7);
  $("#filterForm").reset();
  load().catch(error => toast(error.message));
});
if (calendarMonthInput) {
  calendarMonthInput.addEventListener("change", () => {
    monthInput.value = calendarMonthInput.value || localDay().slice(0, 7);
    load();
  });
}
bindForm("#budgetForm", "/api/budgets", "总预算已更新", (data) => ({ month: monthInput.value, amount: data.amount }));
bindForm("#categoryBudgetForm", "/api/budgets", "分类预算已保存", (data) => ({ month: monthInput.value, category_id: data.category_id, amount: data.amount }));
bindForm("#accountForm", "/api/accounts", "账户已添加");
bindForm("#categoryForm", "/api/categories", "分类已添加");
bindForm("#memberForm", "/api/members", "成员已添加");
bindForm("#memberAccountForm", "/api/member-accounts", "成员登录账号已创建");
bindForm("#recurringForm", "/api/recurring", "周期账单已添加");
bindForm("#assetForm", "/api/assets", "资产负债条目已添加");

if ($("#dailyCalendar")) {
  $("#dailyCalendar").addEventListener("click", (event) => {
    const day = event.target.closest("[data-calendar-date]");
    if (day) openDayRecords(day.dataset.calendarDate).catch(() => toast("当天流水加载失败"));
  });
}
if ($("#dayRecordsDialog")) {
  $("#dayRecordsDialog").addEventListener("click", (event) => {
    const editButton = event.target.closest("[data-edit-transaction]");
    if (editButton) selectTransactionForEdit(editButton.dataset.editTransaction);
    if (event.target.closest("[data-close-day-dialog]")) $("#dayRecordsDialog").close();
  });
}
if ($("#addDayTransaction")) $("#addDayTransaction").addEventListener("click", openCreateDayTransaction);
if ($("#dayTextEntryForm")) {
  $("#dayTextEntryForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const text = new FormData(form).get("text") || "";
    try {
      await api("/api/text-transactions", { method: "POST", body: JSON.stringify({ text, occurred_on: state.selectedDate }) });
      form.reset();
      $("#editTransactionDialog").close();
      toast("文字记账已保存");
      await load();
      await openDayRecords(state.selectedDate);
    } catch (error) {
      toast(error.message.includes("missing amount") ? "没有识别到金额" : error.message);
    }
  });
}
if ($("#editTransactionDialog")) {
  $("#editTransactionDialog").addEventListener("click", (event) => {
    if (event.target.closest("[data-close-edit-dialog]")) $("#editTransactionDialog").close();
  });
}
if ($("#editTransactionForm")) {
  $("#editTransactionForm").querySelector('[name="type"]').addEventListener("change", syncEditTransactionFields);
  $("#editTransactionForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget).entries());
    const id = data.id;
    delete data.id;
      if (id) data.version = event.currentTarget.dataset.version;
    try {
      await api(id ? `/api/transactions/${id}` : "/api/transactions", { method: id ? "PATCH" : "POST", body: JSON.stringify(data) });
      toast(id ? "流水已更新" : "流水已新增");
      $("#editTransactionDialog").close();
      monthInput.value = data.occurred_on.slice(0, 7);
      await load();
      await openDayRecords(data.occurred_on);
    } catch (error) {
      toast(error.message);
    }
  });
}

async function deleteTransaction(id) {
  if (!window.confirm("确定删除这条流水吗？账户余额将同步恢复。")) return;
  const buttonVersion = document.querySelector("#editTransactionForm").dataset.version;
  const version = document.querySelector("#editTransactionForm").closest("dialog").open
    ? buttonVersion
    : [...(state.transactions || state.records), ...state.summary.recent].find(t => t.id === Number(id))?.version;
  if (!version) return toast("请刷新流水后重试");
  try {
    await api("/api/transactions/" + id + "?version=" + version, { method: "DELETE" });
    if ($("#editTransactionDialog")?.open) $("#editTransactionDialog").close();
    if ($("#dayRecordsDialog")?.open) $("#dayRecordsDialog").close();
    toast("流水已删除");
    await load();
  } catch (error) {
    toast(error.message);
  }
}

if ($("#deleteEditingTransaction")) {
  $("#deleteEditingTransaction").addEventListener("click", () => {
    deleteTransaction($("#editTransactionForm").querySelector('[name="id"]').value);
  });
}

async function deleteResource(path, success) {
  if (!window.confirm("确定执行删除操作？")) return;
  try {
    await api(path, { method: "DELETE" });
    toast(success);
    await load();
  } catch (error) {
    const message = error.message.includes("member in use")
      ? "该成员已有流水，不能删除"
      : error.message.includes("cannot delete self")
        ? "不能删除当前登录账号"
        : error.message.includes("protected household")
          ? "不能删除默认家庭或当前家庭"
          : error.message;
    toast(message);
  }
}

document.addEventListener("click", async (event) => {
  const editTransactionButton = event.target.closest("[data-edit-menu-transaction]");
  if (editTransactionButton) {
    const item = [...state.transactions, ...(state.summary?.recent || [])].find((row) => row.id === Number(editTransactionButton.dataset.editMenuTransaction));
    if (item) state.selectedDate = item.occurred_on;
    selectTransactionForEdit(editTransactionButton.dataset.editMenuTransaction);
    return;
  }
  const transactionButton = event.target.closest("[data-delete-transaction]");
  if (transactionButton) {
    await deleteTransaction(transactionButton.dataset.deleteTransaction);
    return;
  }
  const memberButton = event.target.closest("[data-delete-member]");
  if (memberButton) {
    await deleteResource(`/api/members/${memberButton.dataset.deleteMember}`, "成员已删除");
    return;
  }
  const userButton = event.target.closest("[data-delete-user]");
  if (userButton) {
    await deleteResource(`/api/member-accounts/${userButton.dataset.deleteUser}`, "账号已删除");
    return;
  }
});

if ($("#householdNameForm")) {
  $("#householdNameForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget).entries());
    try {
      await api("/api/household", {
        method: "PATCH",
        body: JSON.stringify(data),
      });
      toast("家庭名称已更新");
      await load();
    } catch (error) {
      toast("只有家庭管理员可以修改家庭名称");
    }
  });
}

if ($("#filterForm")) {
  $("#filterForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    await loadTransactions(recordParams(event.currentTarget, monthInput.value));
    enforceRole(state.currentUser);
  });
}

if ($("#recurringList")) {
  $("#recurringList").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-generate]");
    if (!button) return;
    try {
      await api("/api/recurring/" + button.dataset.generate + "/generate", {
        method: "POST", body: JSON.stringify({ month: monthInput.value }),
      });
      toast("已生成本月流水");
      await load();
    } catch (error) {
      toast(error.message);
    }
  });
}

bindImport($("#importForm"), load, toast);

bindEntry(load, toast);
bindExport(toast);
bindTransfer($("#editTransactionForm"));
load().catch((error) => {
  console.error(error);
  toast("加载失败，请检查服务是否正常");
});
