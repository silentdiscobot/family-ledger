// node --test qa/mini_checks.cjs. No calls to WeChat, the network, or the OS clipboard.
const assert = require("node:assert/strict");
const { test } = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
process.env.TZ = "Asia/Shanghai";

class LocalClock extends Date {
  constructor(...args) {
    super(...(args.length ? args : ["2026-12-01T07:30:00+08:00"]));
  }
}

async function load(name, confirm = true) {
  const fixture = {
    accounts: [{ id: 1, name: "家庭银行卡" }, { id: 2, name: "微信钱包" }],
    categories: [{ id: 1, name: "餐饮", type: "expense" }, { id: 2, name: "工资", type: "income" }],
    members: [{ id: 1, name: "小明" }, { id: 2, name: "小雨" }],
    currentUser: { member_id: 2 }, recurring: [], assets: [], budgets: []
  };
  const entries = [{
    type: "transfer", amount: 20.5, account_name: "家庭银行卡", to_account_name: "微信钱包",
    occurred_on: "2026-12-01", member_name: "小明", note: "充值,周末用"
  }];
  const requests = [];
  const ui = {};
  const wx = {
    showToast: ({ title }) => { ui.toast = title; },
    showModal: ({ title, success }) => { ui.modal = title; success?.({ confirm }); },
    openDocument: options => { ui.document = options; },
    shareFileMessage: options => { ui.share = options; },
    setClipboardData: ({ data }) => { ui.clipboard = data; },
    switchTab: ({ url }) => { ui.tab = url; }
  };
  const app = { globalData: { cookie: "fixture" }, setUser(user) { ui.user = user; } };
  const transferFile = async (url, file) => {
    requests.push({ url, file });
    if (!file) return "temporary-file";
    return url.endsWith("?preview=1") ? { count: 2, totals: { income: 10, expense: 9, transfer: 0 } } : { created: 2 };
  };
  const request = async (url, options = {}) => {
    requests.push({ url, ...options });
    if (url.startsWith("/api/bootstrap")) return fixture;
    if (url.startsWith("/api/summary")) return { expense: 10.59, recent: entries };
    if (url === "/api/login") return { username: "tester" };
    if (url === "/api/transactions" && !options.method) return entries;
    return { id: 42 };
  };
  let page;
  const file = path.resolve(__dirname, "../miniprogram/pages", name, name + ".js");
  vm.runInNewContext(fs.readFileSync(file, "utf8"), {
    wx, getApp: () => app, Date: LocalClock, require: () => ({ request, transferFile }),
    Page(definition) { page = definition; }
  }, { filename: file });
  page.setData = (data) => Object.assign(page.data, data);
  if (page.load) await page.load();
  return { page, ui, requests };
}

test("login success goes to statistics", async () => {
  const { page, ui } = await load("login");
  page.setData({ username: "tester", password: "test fixture" });
  await page.login();
  assert.equal(ui.tab, "/pages/stats/stats");
  assert.equal(page.data.loading, false);
});

test("entry handles decimal expense", async () => {
  const { page } = await load("entry");
  assert.equal(page.inferText("早餐8.50元").amount, 8.5);
});

test("entry recognizes income", async () => {
  const { page } = await load("entry");
  assert.equal(page.inferText("工资到账8000元").type, "income");
});

test("entry recognizes transfer", async () => {
  const { page } = await load("entry");
  assert.equal(page.inferText("家庭银行卡转账到微信钱包100元").type, "transfer");
});

test("entry uses explicit currency rather than item count", async () => {
  const { page } = await load("entry");
  assert.equal(page.inferText("买2杯咖啡共38元").amount, 38);
});

test("entry defaults to current member", async () => {
  const { page } = await load("entry");
  assert.equal(page.inferText("早餐8元").member_id, 2);
});

test("manual selection and decimals survive save", async () => {
  const { page, requests } = await load("entry");
  page.setMember({ detail: { value: "1" } });
  page.setAccount({ detail: { value: "1" } });
  page.setData({ amount: "12.50" });
  await page.saveManual();
  const data = requests.at(-1).data;
  assert.deepEqual([data.amount, data.member_id, data.account_id], [12.5, 2, 2]);
});

test("blank amount does not post a transaction", async () => {
  const { page, requests } = await load("entry");
  await page.saveManual();
  assert.equal(requests.filter(r => r.method === "POST").length, 0);
});

test("local day at 07:30 in Shanghai", async () => {
  const { page } = await load("entry");
  assert.equal(page.inferText("早餐8元").occurred_on, "2026-12-01");
});

test("statistics use local month", async () => {
  const { requests } = await load("stats");
  assert.ok(requests.some(r => r.url.includes("month=2026-12")), requests[0].url);
});

test("budget saves to local month", async () => {
  const { page, requests } = await load("settings");
  page.setData({ budgetAmount: "800" });
  await page.saveBudget();
  assert.equal(requests.find(r => r.method === "POST").data.month, "2026-12");
});

test("statistics preserve cents", async () => {
  const { page } = await load("stats");
  assert.equal(page.data.summary.expenseText, "¥10.59");
});

test("transfer is not displayed as an expense", async () => {
  const { page } = await load("stats");
  assert.doesNotMatch(page.data.recent[0].amountText, /^-/);
});

test("CSV quotes notes containing commas", async () => {
  const { page, ui } = await load("stats");
  page.copyExport();
  assert.ok(ui.clipboard.includes('"充值,周末用"'), ui.clipboard);
});

test("text entry leaves a separate manual draft intact", async () => {
  const { page, requests } = await load("entry");
  page.setKind({ detail: { value: "income" } });
  page.setData({ day: "2024-02-29", amount: "19.81", memberIndex: 0, accountIndex: 1, quickText: "早餐8元" });
  await page.saveText();
  assert.equal(requests.find(r => r.url === "/api/text-transactions").data.member_id, 2);
  await page.saveManual();
  assert.equal(requests.at(-1).data.type, "income");
  assert.equal(requests.at(-1).data.member_id, 1);
  assert.equal(requests.at(-1).data.account_id, 2);
  assert.equal(requests.at(-1).data.occurred_on, "2024-02-29");
  assert.equal(requests.at(-1).data.amount, 19.81);
});

test("file preview is read-only until confirmed", async () => {
  for (const confirm of [false, true]) {
    const { page, requests, ui } = await load("stats", confirm);
    await page.importRecords({ name: "流水.xlsx", path: "sample.tmp" });
    assert.equal(ui.modal, "待导入 2 笔流水");
    assert.equal(requests.filter(r => r.file).length, confirm ? 2 : 1);
    assert.equal(requests.find(r => r.file).url, "/api/import/transactions?preview=1");
    assert.equal(page.data.importing, false);
  }
});

test("export routes distinguish documents and CSV", async () => {
  const { page, requests, ui } = await load("stats");
  for (const ext of ["pdf", "xlsx", "docx", "csv"]) {
    await page.exportFile({ currentTarget: { dataset: { ext } } });
    assert.equal(requests.at(-1).url, "/api/export/transactions." + ext);
    if (ext === "csv") assert.equal(ui.share.fileName, "家庭流水.csv");
    else assert.equal(ui.document.fileType, ext);
  }
});
