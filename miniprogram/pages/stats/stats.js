const app = getApp();
const { request, transferFile } = require("../../utils/api");

function localMonth() {
  const d = new Date();
  return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0");
}

function money(value, digits = 2) {
  return `¥${Number(value || 0).toFixed(digits)}`;
}

function recordAmount(item) {
  return `${item.type === "income" ? "+" : item.type === "expense" ? "-" : ""}${money(item.amount, 2)}`;
}

Page({
  data: { active: "overview", importing: false, exporting: false, paste: false, importText: "", summary: {}, recent: [], records: [],
    formats: [{ ext: "xlsx", name: "Excel" }, { ext: "pdf", name: "PDF" }, { ext: "docx", name: "Word" }, { ext: "csv", name: "CSV" }] },
  onShow() {
    if (!app.globalData.cookie) return wx.redirectTo({ url: "/pages/login/login" });
    this.load();
  },
  setTab(event) {
    this.setData({ active: event.currentTarget.dataset.tab });
  },
  onInput(event) {
    this.setData({ [event.currentTarget.dataset.field]: event.detail.value });
  },
  async load() {
    const month = localMonth();
    const [summary, records] = await Promise.all([request(`/api/summary?month=${month}`), request("/api/transactions")]);
    this.setData({
      summary: { incomeText: money(summary.income), expenseText: money(summary.expense), netText: money(summary.net), netWorthText: money(summary.netWorth) },
      recent: summary.recent.map((item) => ({ ...item, amountText: recordAmount(item) })),
      records: records.map((item) => ({ ...item, amountText: recordAmount(item) }))
    });
  },
  copyExport() {
    const header = "date,type,amount,category,account,member,note,to_account,format";
    function field(input) {
      let value = String(input ?? "");
      if (/^['\t\n\r]|^\s*[=+@＝＋－＠-]/.test(value)) value = "'" + value;
      return '"' + value.replace(/"/g, '""') + '"';
    }
    const lines = this.data.records.map(item => [
      item.occurred_on, item.type, item.amount, item.category_name, item.account_name,
      item.member_name, item.note, item.type === "transfer" ? item.to_account_name : "", "ledger-v2"
    ].map(field).join(","));
    wx.setClipboardData({ data: [header, ...lines].join("\n") });
  },
  togglePaste() { this.setData({ paste: !this.data.paste }); },
  chooseFile() {
    if (this.data.importing) return;
    wx.chooseMessageFile({
      count: 1, type: "file", extension: ["csv", "xlsx"],
      success: ({ tempFiles }) => this.importRecords(tempFiles[0]),
      fail: error => {
        if (!error.errMsg?.includes("cancel")) wx.showToast({ title: "未能选择文件", icon: "none" });
      }
    });
  },
  importCsv() { return this.importRecords(null); },
  async importRecords(file) {
    if (this.data.importing) return;
    this.setData({ importing: true });
    try {
      const csv = this.data.importText;
      const submit = path => file ? transferFile(path, file) : request(path, { method: "POST", data: { csv } });
      const path = "/api/import/transactions";
      const { count, totals } = await submit(path + "?preview=1");
      const confirm = await new Promise(resolve => wx.showModal({
        title: "待导入 " + count + " 笔流水",
        content: "收入 " + money(totals.income) + "\n支出 " + money(totals.expense) + "\n转账 " + money(totals.transfer)
          + "\n确认后会更新余额，重复导入会重复记账。",
        confirmText: "确认导入", success: res => resolve(res.confirm), fail: () => resolve(false)
      }));
      if (!confirm) return;
      const result = await submit(path);
      wx.showToast({ title: "已导入 " + result.created + " 笔" });
      if (!file) this.setData({ importText: "" });
      await this.load().catch(() => wx.showToast({ title: "已导入，请刷新查看", icon: "none" }));
    } catch (error) {
      wx.showModal({ title: "导入失败", content: error.message, showCancel: false });
    } finally {
      this.setData({ importing: false });
    }
  },
  async exportFile(event) {
    if (this.data.exporting) return;
    const ext = event.currentTarget.dataset.ext;
    this.setData({ exporting: true });
    try {
      const filePath = await transferFile("/api/export/transactions." + ext);
      const fail = () => wx.showToast({ title: "无法打开，请使用网页版下载", icon: "none" });
      if (ext === "csv") {
        if (!wx.shareFileMessage) return fail();
        wx.shareFileMessage({ filePath, fileName: "家庭流水.csv", fail });
      } else {
        wx.openDocument({ filePath, fileType: ext, showMenu: true, fail });
      }
    } catch (error) {
      wx.showToast({ title: error.message, icon: "none" });
    } finally {
      this.setData({ exporting: false });
    }
  }
});
