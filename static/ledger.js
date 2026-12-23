// Ledger page helpers.
async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      ...(options.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      "X-CSRF-Token": document.querySelector('meta[name="csrf-token"]').content,
    },
  });
  if (response.status === 401) {
    location.replace(location.pathname === "/admin" ? "/adminlogin" : "/login");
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

function safeColor(value) {
  return /^#[0-9a-f]{6}$/i.test(value) ? value : "#38bdf8";
}

function localDay() {
  const d = new Date();
  return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(x => String(x).padStart(2, "0")).join("-");
}

function bindSheetClose(dialog) {
  dialog.querySelector(".sheet-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", event => {
    if (event.target !== dialog) return;
    const { left, top, right, bottom } = dialog.getBoundingClientRect();
    if (event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom) dialog.close();
  });
}

// Search and type are live. Keep the sheet's draft separate until confirmation.
const recordFilters = new WeakMap();
const recordKeys = ["category_id", "account_id", "member_id"];

function recordParams(form, applied = recordFilters.get(form) || {}) {
  const params = new URLSearchParams();
  for (const [key, value] of new FormData(form)) {
    if (value.trim()) params.set(key, value.trim());
  }
  for (const key of [...recordKeys, "start", "end"]) {
    if (applied[key]) params.set(key, applied[key]);
  }
  if (!params.has("start") && !params.has("end") && applied.range !== "all") {
    const [year, month] = localDay().split("-").map(Number);
    const number = applied.range === "previous" ? month - 1 : month;
    const last = new Date(year, number, 0);
    const prefix = last.getFullYear() + "-" + String(last.getMonth() + 1).padStart(2, "0");
    params.set("start", prefix + "-01");
    params.set("end", prefix + "-" + last.getDate());
  }
  return "?" + params.toString();
}

function showRecordCount(form, count) {
  const range = recordFilters.get(form)?.range;
  const label = { previous: "上月", all: "全部时间", custom: "自定义" }[range] || "本月";
  form.querySelector(".filter-count").value = `${label} · ${count} 笔`;
}

function renderFilterChoices(form, { categories, accounts, members }) {
  const dialog = form.parentElement.querySelector(".record-sheet");
  for (const [key, items] of [["category_id", categories], ["account_id", accounts], ["member_id", members]]) {
    const group = dialog.querySelector(`[data-options="${key}"]`);
    const previous = dialog.querySelector(`input[name="${key}"]:checked`)?.value;
    const choices = [{ id: "", name: "全部" }, ...items];
    group.innerHTML = choices.map(item => {
      const kind = key === "category_id" ? item.type : "";
      const name = kind === "income" ? item.name + "（收入）" : item.name;
      return `<label><input type="radio" name="${key}" data-kind="${esc(kind)}" value="${esc(item.id)}"
        ${item.id === "" ? "checked" : ""}><span>${esc(name)}</span></label>`;
    }).join("");
    if (previous && choices.some(item => String(item.id) === previous)) {
      dialog.querySelector("form").elements[key].value = previous;
    }
  }
  form.querySelector(".filter-toggle").disabled = false;
}

function bindRecordFilter(form, applyFilters) {
  const dialog = form.parentElement.querySelector(".record-sheet");
  const sheet = dialog.querySelector("form");
  const { start, end, range } = sheet.elements;
  const tags = form.querySelector(".filter-applied");
  const toggle = form.querySelector(".filter-toggle");
  let timer;
  recordFilters.set(form, {});
  bindSheetClose(dialog);

  function renderTags() {
    const applied = recordFilters.get(form);
    const labels = [];
    if (applied.range === "custom") {
      const dates = startEndLabel(applied.start, applied.end);
      labels.push(["range", dates]);
    } else if (applied.range === "previous" || applied.range === "all") {
      labels.push(["range", applied.range === "previous" ? "上月" : "全部时间"]);
    }
    for (const key of recordKeys) {
      if (!applied[key]) continue;
      const input = [...sheet.querySelectorAll(`input[name="${key}"]`)].find(el => el.value === applied[key]);
      if (input) labels.push([key, input.nextElementSibling.textContent]);
    }
    toggle.classList.toggle("has-filters", labels.length > 0);
    tags.hidden = !labels.length;
    tags.innerHTML = labels.map(([key, label]) =>
      `<button type="button" data-remove="${key}" aria-label="移除${esc(label)}">${esc(label)} <span aria-hidden="true">×</span></button>`
    ).join("") + '<button type="button" class="filter-clear">清空</button>';
  }

  function startEndLabel(first, last) {
    if (!first) return "截至 " + last;
    if (!last) return first + " 起";
    return first === last ? first : first + " 至 " + last;
  }

  function refresh() {
    clearTimeout(timer);
    applyFilters().catch(error => toast(error.message));
  }

  function updateDates() {
    const custom = range.value === "custom";
    sheet.querySelector(".filter-dates").hidden = !custom;
    start.disabled = end.disabled = !custom;
    start.setCustomValidity(custom && !start.value && !end.value ? "请选择起止日期" : "");
    end.setCustomValidity(custom && start.valueAsNumber > end.valueAsNumber ? "结束日期不能早于开始日期" : "");
  }

  toggle.addEventListener("click", () => {
    const applied = recordFilters.get(form);
    for (const key of recordKeys) sheet.elements[key].value = applied[key] || "";
    range.value = applied.range || "month";
    start.value = applied.start || "";
    end.value = applied.end || "";
    const memberField = sheet.querySelector('[data-options="member_id"]').closest("fieldset");
    memberField.hidden = memberField.disabled = document.querySelector(".mobile-shell")?.dataset.ledgerView === "personal";
    const type = form.elements.type.value;
    const categories = sheet.querySelector('[data-options="category_id"]');
    categories.closest("fieldset").hidden = type === "transfer";
    for (const input of categories.querySelectorAll("input")) {
      input.parentElement.hidden = !!(type && input.dataset.kind && input.dataset.kind !== type);
    }
    updateDates();
    dialog.showModal();
    sheet.querySelector(".filter-body").scrollTop = 0;
  });
  sheet.addEventListener("input", updateDates);
  sheet.querySelector(".filter-reset").addEventListener("click", () => {
    sheet.reset();
    updateDates();
    sheet.querySelector(".filter-body").scrollTop = 0;
  });
  sheet.addEventListener("submit", event => {
    event.preventDefault();
    recordFilters.set(form, Object.fromEntries(new FormData(sheet)));
    dialog.close();
    renderTags();
    refresh();
  });
  tags.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    const applied = recordFilters.get(form);
    const key = button.dataset.remove;
    if (key === "range") {
      delete applied.range;
      delete applied.start;
      delete applied.end;
    } else if (key) delete applied[key];
    else {
      form.reset();
      recordFilters.set(form, {});
    }
    renderTags();
    refresh();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    refresh();
  });
  form.elements.q.addEventListener("compositionend", () => {
    clearTimeout(timer);
    timer = setTimeout(refresh, 250);
  });
  form.elements.q.addEventListener("input", event => {
    clearTimeout(timer);
    if (!event.isComposing) timer = setTimeout(refresh, 250);
  });
  form.addEventListener("change", event => {
    if (event.target.name !== "type") return;
    const type = event.target.value;
    const applied = recordFilters.get(form);
    const category = [...sheet.querySelectorAll('[name="category_id"]')].find(el => el.value === applied.category_id);
    if (type && category?.dataset.kind && category.dataset.kind !== type) {
      delete applied.category_id;
      renderTags();
    }
    refresh();
  });


}

function syncTransfer(form) {
  const fields = form.elements;
  const target = fields.namedItem("to_account_id");
  const source = fields.namedItem("account_id").value;
  target.disabled = fields.namedItem("type").value !== "transfer";
  for (const option of target.options) option.disabled = option.value === source;
  if (!target.value || target.value === source) {
    target.value = Array.from(target.options).find(option => !option.disabled)?.value || "";
  }
  target.required = !target.disabled;
}

function bindTransfer(form) {
  form.elements.namedItem("account_id").addEventListener("change", () => syncTransfer(form));
}

// Refreshing after a text entry must not overwrite an unfinished manual entry.
function entryOptions(select, items, defaultId) {
  const previous = select.value;
  select.innerHTML = optionList(items);
  const preferred = Array.from(select.options).find(option => option.value === String(defaultId));
  if (preferred) preferred.defaultSelected = true;
  if (items.some(item => String(item.id) === previous)) select.value = previous;
}

function updateEntryKind(form) {
  const type = form.elements.type.value;
  const transfer = type === "transfer";
  const category = form.elements.category_id;
  entryOptions(category, transfer ? [] : typedCategories(type));
  category.disabled = transfer;
  category.closest("label").hidden = transfer;
  form.elements.to_account_id.closest("label").hidden = !transfer;
  form.querySelector("[data-account-title]").textContent = transfer ? "转出账户" : "账户";
  syncTransfer(form);
}

function renderEntry(state) {
  const form = document.querySelector('[data-entry="manual"]');
  const fields = form.elements;
  entryOptions(fields.account_id, state.accounts.filter(item => !item.historical));
  entryOptions(fields.to_account_id, state.accounts.filter(item => !item.historical));
  fields.occurred_on.value ||= localDay();
  updateEntryKind(form);
}

function bindEntry(refresh, notify) {
  const manual = document.querySelector('[data-entry="manual"]');
  const textForm = document.querySelector('[data-entry="text"]');
  const successDialog = document.querySelector("#textEntrySuccessDialog");
  let successTimer;
  manual.querySelectorAll("[name=type]").forEach(radio => radio.addEventListener("change", () => updateEntryKind(manual)));
  bindTransfer(manual);
  for (const form of [manual, textForm]) {
    const isText = form === textForm;
    const button = form.querySelector("[type=submit]");
    form.addEventListener("submit", async event => {
      event.preventDefault();
      if (button.disabled) return;
      button.disabled = true;
      try {
        const path = isText ? "/api/text-transactions" : "/api/transactions";
        const data = Object.fromEntries(new FormData(form));
        await api(path, { method: "POST", body: JSON.stringify(data) });
        form.reset();
        if (!isText) {
          manual.elements.occurred_on.value = localDay();
          updateEntryKind(manual);
        }
        form.closest("dialog")?.close();
        if (isText && successDialog) {
          clearTimeout(successTimer);
          if (!successDialog.open) successDialog.showModal();
          successTimer = setTimeout(() => successDialog.close(), 2000);
        } else {
          notify("已保存这笔记录");
        }
        await refresh().catch(() => notify("已保存，请刷新页面查看"));
      } catch (error) {
        notify(error.message === "missing amount" ? "请在文字中写明金额" : error.message);
      } finally {
        button.disabled = false;
      }
    });
  }
}

function bindImport(form, refresh, notify) {
  const upload = form.elements.file;
  const paste = form.elements.csv;
  const drop = form.querySelector(".file-drop");
  const name = form.querySelector("[data-filename]");
  const toggle = form.querySelector("[data-toggle-source]");
  const preview = form.querySelector("[data-preview]");
  const feedback = form.querySelector(".flow-feedback");
  const button = form.querySelector("[type=submit]");
  const cancel = form.querySelector("[data-cancel]");
  let pending = null;

  function showSource() {
    pending = null;
    preview.hidden = true;
    feedback.hidden = true;
    form.querySelector(".import-source").hidden = false;
    form.querySelector(".flow-hint").hidden = false;
    button.textContent = "预览导入";
  }
  function message(text, error = false) {
    feedback.hidden = false;
    feedback.textContent = text;
    feedback.classList.toggle("error", error);
  }
  function selectFile() {
    name.textContent = upload.files[0]?.name || "选择流水文件";
    feedback.hidden = true;
  }
  upload.addEventListener("change", selectFile);
  drop.addEventListener("dragover", event => {
    event.preventDefault();
    drop.classList.add("dragging");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("dragging"));
  drop.addEventListener("drop", event => {
    event.preventDefault();
    drop.classList.remove("dragging");
    if (button.disabled) return;
    if (event.dataTransfer.files.length !== 1) return message("每次请选择一个文件", true);
    upload.files = event.dataTransfer.files;
    selectFile();
  });
  toggle.addEventListener("click", () => {
    paste.hidden = !paste.hidden;
    drop.hidden = !paste.hidden;
    toggle.textContent = paste.hidden ? "改用粘贴 CSV 文本" : "改用上传文件";
    feedback.hidden = true;
    if (!paste.hidden) paste.focus();
  });
  cancel.addEventListener("click", showSource);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (button.disabled) return;
    const checking = pending === null;
    let body = pending;
    if (checking && paste.hidden) {
      const file = upload.files[0];
      if (!file) return message("请先选择文件", true);
      if (file.size >= 16 * 1024 * 1024) return message("请将文件拆分为 16 MB 以内", true);
      body = new FormData();
      body.append("file", file);
    } else if (checking) {
      if (!paste.value.trim()) return message("请先粘贴 CSV 内容", true);
      body = JSON.stringify({ csv: paste.value });
    }
    button.disabled = cancel.disabled = toggle.disabled = upload.disabled = paste.disabled = true;
    button.textContent = checking ? "正在核对…" : "正在导入…";
    feedback.hidden = true;
    try {
      const result = await api("/api/import/transactions" + (checking ? "?preview=1" : ""), { method: "POST", body });
      if (checking) {
        pending = body;
        form.querySelector(".import-source").hidden = true;
        form.querySelector(".flow-hint").hidden = true;
        preview.hidden = false;
        preview.querySelector("strong").textContent = "待导入 " + result.count + " 笔流水";
        preview.querySelectorAll("[data-total]").forEach(el => {
          el.textContent = "¥" + result.totals[el.dataset.total].toFixed(2);
        });
      } else {
        form.reset();
        selectFile();
        showSource();
        message("已成功导入 " + result.created + " 笔流水");
        await refresh().catch(() => notify("已导入，请刷新页面查看"));
      }
    } catch (error) {
      showSource();
      message(error.message, true);
    } finally {
      button.disabled = cancel.disabled = toggle.disabled = upload.disabled = paste.disabled = false;
      button.textContent = pending ? "确认导入" : "预览导入";
    }
  });
}

function bindExport(notify) {
  const form = document.querySelector("[data-export]");
  const button = form.querySelector("[type=submit]");
  const fields = form.elements;
  fields.month.value = localDay().slice(0, 7);
  function sync() {
    fields.month.closest("label").hidden = fields.month.disabled = fields.scope.value === "all";
    const label = form.querySelector(":checked + span strong").textContent;
    button.textContent = "下载 " + label;
  }
  form.addEventListener("change", sync);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (button.disabled) return;
    const extension = fields.extension.value;
    const month = fields.month.disabled ? "" : fields.month.value;
    button.disabled = true;
    button.textContent = "正在生成文件…";
    try {
      const path = "/api/export/transactions." + extension + (month ? "?month=" + encodeURIComponent(month) : "");
      const response = await fetch(path);
      if (response.status === 401) return location.replace("/login");
      if (!response.ok) throw new Error((await response.json().catch(() => null))?.error || "导出失败，请稍后重试");
      const link = document.createElement("a");
      link.href = URL.createObjectURL(await response.blob());
      link.download = "家庭流水-" + (month || "全部") + "." + extension;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    } catch (error) {
      notify(error.message);
    } finally {
      button.disabled = false;
      sync();
    }
  });
}

function enforceRole(user) {
  const admin = ["household_admin", "super_admin"].includes(user.role);
  if (!admin && user.role !== "personal") {
    document.querySelectorAll('[data-entry-open="importEntryDialog"], [data-export-open]').forEach(el => el.hidden = true);
  }
  if (!admin) {
    document.querySelectorAll("[data-delete-member], [data-delete-user], form[id$='MemberForm'], #mMemberAccountForm, #mHouseholdNameForm")
      .forEach(el => el.hidden = true);
  }
  document.querySelectorAll(".compose, [data-import-panel]").forEach(el => el.hidden = user.role === "viewer");
  document.querySelectorAll("[data-readonly]").forEach(el => el.hidden = user.role !== "viewer");
  if (user.role === "viewer") {
    document.querySelectorAll("form[id]:not(#mFilterForm):not(#mLoginEditForm):not(#mMemberEditForm), [data-mobile-edit-menu-transaction], [data-delete-transaction], [data-generate], [data-generate-recurring]")
      .forEach(el => el.hidden = true);
  }
}
