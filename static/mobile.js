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

function renderPie() {
  const rows = expenseShares(state.summary?.categoryTotals || []);
  const total = rows.reduce((sum, row) => sum + row.total, 0);
  const pie = $("#mPie");
  const legend = $("#mLegend");
  if (!total) {
    pie.style.background = "conic-gradient(#dbeafe 0deg 360deg)";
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
  pie.innerHTML = `<span>${Math.round((rows[0].total / total) * 100)}%</span>`;
  legend.innerHTML = rows
    .map((row) => `<div class="legend-row"><i style="background:${safeColor(row.color)}"></i><span>${esc(row.category)}</span><strong>${Math.round((row.total / total) * 100)}%</strong></div>`)
    .join("");
}

function renderDailyCalendar() {
  const calendar = $("#mDailyCalendar");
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
  const cells = Array.from({ length: firstWeekday }, () => '<div class="mobile-calendar-day is-empty" aria-hidden="true"></div>');
  for (let day = 1; day <= daysInMonth; day += 1) {
    const totals = dailyTotals.get(day) || { income: 0, expense: 0 };
    const dateKey = `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
    const amounts = [
      totals.income > 0 ? `<span class="is-income">+${money.format(totals.income)}</span>` : "",
      totals.expense > 0 ? `<span class="is-expense">-${money.format(totals.expense)}</span>` : "",
    ].join("");
    cells.push(`
      <button class="mobile-calendar-day${dateKey === todayKey ? " is-today" : ""}" type="button" data-mobile-calendar-date="${dateKey}" aria-label="查看 ${dateKey} 流水">
        <span class="mobile-calendar-date">${day}</span>
        <div class="mobile-calendar-amounts">${amounts}</div>
      </button>
    `);
  }
  calendar.innerHTML = cells.join("");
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

function selectMobileTransactionForEdit(id) {
  const item = [...state.dayRecords, ...state.records, ...(state.summary?.recent || [])].find((row) => row.id === Number(id));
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
  $("#mWorth").textContent = money.format(state.summary.netWorth);
  renderPie();
  renderBarList("#mCategoryBars", state.summary.categoryTotals.filter((row) => row.type === "expense"), "category", "total");
  renderBarList("#mMemberBars", state.summary.memberTotals.map((row) => ({ ...row, color: "#5eead4" })), "name", "expense");
  renderDailyCalendar();
  renderRecords("#mRecent", state.summary.recent || []);
  renderRecords("#mRecords", state.records);
}

function renderSettings() {
  const totalBudget = state.budgets.find((item) => item.category_id === null);
  const budgetAmount = totalBudget ? totalBudget.amount : state.summary?.budget || 0;
  const spent = state.summary?.expense || 0;
  const percent = budgetAmount > 0 ? Math.round((spent / budgetAmount) * 100) : 0;
  const degrees = Math.min(360, Math.round((percent / 100) * 360));
  if ($("#mBudgetRing")) {
    $("#mBudgetRing").style.background = `conic-gradient(#38bdf8 ${degrees}deg, rgba(220, 242, 255, 0.8) ${degrees}deg)`;
    $("#mBudgetPercent").textContent = `${percent}%`;
    $("#mBudgetHint").textContent = budgetAmount > 0 && spent > budgetAmount ? "本月超出预算 " + money.format(spent - budgetAmount) : budgetAmount > 0 ? `本月预算还剩 ${money.format(Math.max(budgetAmount - spent, 0))}` : "设置预算后可追踪本月支出压力。";
  }
  $("#mBudgetList").innerHTML =
    state.budgets.map((item) => {
      const category = state.categories.find((categoryItem) => categoryItem.id === item.category_id);
      return `<div class="list-item"><span>${esc(category?.name || "总预算")}</span><strong>${money.format(item.amount)}</strong></div>`;
    }).join("") || '<p class="muted">暂无预算。</p>';
  $("#mCategoryList").innerHTML = state.categories.map((item) => `<div class="list-item"><span><i style="background:${safeColor(item.color)}"></i>${esc(item.name)}</span><strong>${esc(typeText(item.type))}</strong></div>`).join("");
  $("#mMemberList").innerHTML = state.members.map((item) => `<div class="list-item"><span>${esc(item.name)}</span><strong>${esc(item.role)}</strong><button class="mini-danger" data-delete-member="${item.id}">删除</button></div>`).join("");
  $("#mUserList").innerHTML =
    (state.users || []).map((item) => {
      const canDelete = item.id !== state.currentUser?.id && item.role !== "super_admin";
      return `<div class="list-item"><span>${esc(item.display_name)}<small>${esc(item.member_name || "未绑定成员")} · ${esc(item.username)}</small></span><strong>${esc(item.role)}</strong>${canDelete ? `<button class="mini-danger" data-delete-user="${item.id}">删除</button>` : ""}</div>`;
    }).join("") || '<p class="muted">暂无登录账号。</p>';
  $("#mRecurringList").innerHTML = state.recurring.map((item) => `<div class="list-item action-row"><span>${esc(item.name)}<small>每月 ${item.day_of_month} 日 · ${esc(item.category_name || "")} · ${esc(item.account_name)}</small></span><strong>${money.format(item.amount)}</strong><button data-generate-recurring="${item.id}">生成本月</button></div>`).join("") || '<p class="muted">暂无周期账单。</p>';
  const accountTotal = state.accounts.reduce((sum, item) => sum + item.balance, 0);
  if ($("#mAssetValue")) {
    $("#mAssetValue").textContent = money.format(state.summary?.assetTotal || 0);
    $("#mLiabilityValue").textContent = money.format(state.summary?.liabilityTotal || 0);
    $("#mAccountTotalValue").textContent = money.format(accountTotal);
    $("#mAssetNetValue").textContent = money.format(state.summary?.netWorth || 0);
  }
  $("#mAssetList").innerHTML = state.assets.map((item) => `<div class="list-item"><span>${esc(item.name)}<small>${item.type === "asset" ? "资产" : "负债"}</small></span><strong>${money.format(item.amount)}</strong></div>`).join("") || '<p class="muted">暂无资产负债。</p>';
  $("#mAccountList").innerHTML = state.accounts.map((item) => `<div class="list-item"><span>${esc(item.name)}<small>${esc(item.type)}</small></span><strong>${money.format(item.balance)}</strong></div>`).join("");
  if ($("#mHouseholdNameInput") && state.household?.name) $("#mHouseholdNameInput").value = state.household.name;
}

function renderSelects() {
  renderEntry(state);
  $("#mFilterCategory").innerHTML = '<option value="">全部分类</option>' + optionList(state.categories);
  $("#mFilterAccount").innerHTML = '<option value="">全部账户</option>' + optionList(state.accounts);
  $("#mFilterMember").innerHTML = '<option value="">全部成员</option>' + optionList(state.members);
  $("#mBudgetCategory").innerHTML = optionList(typedCategories("expense"));
  const recurringType = $("#mRecurringType")?.value || "expense";
  $("#mRecurringCategory").innerHTML = optionList(typedCategories(recurringType));
  $("#mRecurringAccount").innerHTML = optionList(state.accounts);
  $("#mRecurringMember").innerHTML = optionList(state.members);
  $("#mAccountMemberSelect").innerHTML = optionList(state.members);
}

function renderAll() {
  $("#mobileHousehold").textContent = state.household?.name || "家庭名称";
  renderStats();
  renderSettings();
  renderSelects();
  enforceRole(state.currentUser);
}

async function load() {
  const [bootstrap, summary, records] = await Promise.all([
    api(`/api/bootstrap?month=${selectedMonth}`),
    api(`/api/summary?month=${selectedMonth}`),
    api("/api/transactions" + recordParams($("#mFilterForm"), selectedMonth)),
  ]);
  Object.assign(state, bootstrap, { summary, records });
  renderAll();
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

document.querySelectorAll(".bottom-tabs button").forEach((button) => {
  button.addEventListener("click", () => {
    const target = button.dataset.moduleTarget;
    document.querySelectorAll(".bottom-tabs button").forEach((item) => item.classList.toggle("active", item === button));
    document.querySelectorAll(".module").forEach((item) => item.classList.toggle("active", item.dataset.module === target));
    $("#mobileTitle").textContent = button.textContent;
  });
});

document.querySelectorAll(".subtabs button").forEach((button) => {
  button.addEventListener("click", () => {
    const wrapper = button.closest(".module");
    wrapper.querySelectorAll(".subtabs button").forEach((item) => item.classList.toggle("active", item === button));
    wrapper.querySelectorAll(".subview").forEach((item) => item.classList.toggle("active", item.dataset.subview === button.dataset.subtab));
  });
});

$("#mRecurringType").addEventListener("change", event => {
  $("#mRecurringCategory").innerHTML = optionList(typedCategories(event.currentTarget.value));
});
$("#mMonthInput").value = selectedMonth;
$("#mMonthInput").addEventListener("change", async (event) => {
  selectedMonth = event.currentTarget.value || localDay().slice(0, 7);
  event.currentTarget.value = selectedMonth;
  $("#mFilterForm").reset();
  await load();
});

bindPostForm("#mBudgetForm", "/api/budgets", "预算已保存", (data) => ({ month: selectedMonth, amount: data.amount }));
bindPostForm("#mCategoryBudgetForm", "/api/budgets", "分类预算已保存", (data) => ({ month: selectedMonth, category_id: data.category_id, amount: data.amount }));
bindPostForm("#mCategoryForm", "/api/categories", "分类已添加", (data) => ({ ...data, color: "#38bdf8" }));
bindPostForm("#mMemberForm", "/api/members", "成员已添加");
bindPostForm("#mMemberAccountForm", "/api/member-accounts", "成员登录账号已创建");
bindPostForm("#mRecurringForm", "/api/recurring", "周期账单已添加", (data) => ({ ...data, active: true }));
bindPostForm("#mAssetForm", "/api/assets", "资产负债已添加");
bindPostForm("#mAccountForm", "/api/accounts", "账户已添加", (data) => ({ ...data, color: "#38bdf8" }));

$("#mHouseholdNameForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("/api/household", { method: "PATCH", body: JSON.stringify(Object.fromEntries(new FormData(event.currentTarget).entries())) });
    toast("家庭名称已更新");
    await load();
  } catch (error) {
    toast("只有家庭管理员可以修改家庭名称");
  }
});

bindImport($("#mImportForm"), load, toast);

$("#mDailyCalendar").addEventListener("click", (event) => {
  const day = event.target.closest("[data-mobile-calendar-date]");
  if (day) openMobileDayRecords(day.dataset.mobileCalendarDate).catch(() => toast("当天流水加载失败"));
});

$("#mDayRecordsDialog").addEventListener("click", (event) => {
  const editButton = event.target.closest("[data-mobile-edit-transaction]");
  if (editButton) selectMobileTransactionForEdit(editButton.dataset.mobileEditTransaction);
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
    selectedMonth = data.occurred_on.slice(0, 7);
    $("#mMonthInput").value = selectedMonth;
    await load();
    await openMobileDayRecords(data.occurred_on);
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

$("#mFilterForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  state.records = await api("/api/transactions" + recordParams(event.currentTarget, selectedMonth));
  renderRecords("#mRecords", state.records);
  enforceRole(state.currentUser);
});

document.addEventListener("click", async (event) => {
  const editTransactionButton = event.target.closest("[data-mobile-edit-menu-transaction]");
  if (editTransactionButton) {
    const item = [...state.records, ...(state.summary?.recent || [])].find((row) => row.id === Number(editTransactionButton.dataset.mobileEditMenuTransaction));
    if (item) state.selectedDate = item.occurred_on;
    selectMobileTransactionForEdit(editTransactionButton.dataset.mobileEditMenuTransaction);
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
      if (!window.confirm("确定执行删除操作？")) return;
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
