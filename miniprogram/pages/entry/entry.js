const app = getApp();
const { request } = require("../../utils/api");

function localDay() {
  const d = new Date();
  return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(n => String(n).padStart(2, "0")).join("-");
}

Page({
  data: { day: localDay(), saving: false, kind: "expense", allCategories: [], targetIndex: 1, quickText: "", amount: "", note: "", accounts: [], categories: [], members: [], accountNames: [], categoryNames: [], memberNames: [], accountIndex: 0, categoryIndex: 0, memberIndex: 0 },
  onShow() {
    if (!app.globalData.cookie) return wx.redirectTo({ url: "/pages/login/login" });
    this.load();
  },
  onInput(event) {
    this.setData({ [event.currentTarget.dataset.field]: event.detail.value });
  },
  async load() {
    const data = await request("/api/bootstrap");
    const draft = this.data;
    const categories = data.categories.filter(item => item.type === draft.kind);
    const indexOf = (items, id, fallback = 0) => {
      const index = items.findIndex(item => item.id === id);
      return index < 0 ? fallback : index;
    };
    const currentMemberId = data.currentUser.member_id;
    const memberIndex = indexOf(data.members, draft.members[draft.memberIndex]?.id, indexOf(data.members, currentMemberId));
    const accountIndex = indexOf(data.accounts, draft.accounts[draft.accountIndex]?.id);
    const targetIndex = indexOf(data.accounts, draft.accounts[draft.targetIndex]?.id, accountIndex === 0 ? 1 : 0);
    const categoryIndex = indexOf(categories, draft.categories[draft.categoryIndex]?.id);
    this.setData({ currentMemberId, memberIndex, categoryIndex, accountIndex, targetIndex,
      allCategories: data.categories, accounts: data.accounts, categories, members: data.members, accountNames: data.accounts.map((item) => item.name), categoryNames: categories.map((item) => item.name), memberNames: data.members.map((item) => item.name) });
  },
  setKind(event) {
    const kind = event.detail.value;
    const categories = this.data.allCategories.filter(c => c.type === kind);
    this.setData({ kind, categories, categoryNames: categories.map(c => c.name), categoryIndex: 0 });
  },
  setTarget(event) { this.setData({ targetIndex: Number(event.detail.value) }); },
  setCategory(event) { this.setData({ categoryIndex: Number(event.detail.value) }); },
  setAccount(event) {
    const accountIndex = Number(event.detail.value);
    this.setData({ accountIndex, targetIndex: accountIndex === 0 ? 1 : 0 });
  },
  setMember(event) { this.setData({ memberIndex: Number(event.detail.value) }); },
  inferText(text) {
    const numbers = text.match(/(?:[￥¥]\s*)?-?\d+(?:\.\d+)?(?:\s*(?:元|块|rmb))?/gi) || [];
    const marked = numbers.filter(n => /[￥¥元块]|rmb/i.test(n));
    const choices = marked.length ? marked : numbers;
    if (choices.length !== 1) throw new Error("请明确一笔金额");
    const amount = Number(choices[0].match(/-?\d+(?:\.\d+)?/)[0]);
    if (!(amount > 0)) throw new Error("金额须大于零");
    const type = /转账|转给|划转|转入|转出|互转/.test(text) ? "transfer"
      : /工资|薪水|薪资|奖金|收入|到账|入账|收款|进账|回款|利息|分红|收益/.test(text) ? "income" : "expense";
    return { type, amount, member_id: this.data.currentMemberId, occurred_on: localDay() };
  },
  async saveText() {
    if (this.data.saving) return;
    this.setData({ saving: true });
    try {
      const text = this.data.quickText.trim();
      const preview = this.inferText(text);
      const result = await request("/api/text-transactions", { method: "POST",
        data: { text, occurred_on: preview.occurred_on, member_id: preview.member_id } });
      this.setData({ quickText: "" });
      wx.showToast({ title: "已记 " + result.amount + " 元" });
      await this.load();
    } catch (error) {
      wx.showToast({ title: error.message || "识别失败", icon: "none" });
    } finally {
      this.setData({ saving: false });
    }
  },
  async saveManual() {
    if (this.data.saving) return;
    const d = this.data;
    if (!/^\d+(\.\d{1,2})?$/.test(d.amount) || Number(d.amount) <= 0) {
      return wx.showToast({ title: "请填写有效金额", icon: "none" });
    }
    const transfer = d.kind === "transfer";
    const source = d.accounts[d.accountIndex];
    const target = d.accounts[d.targetIndex];
    const member = d.members[d.memberIndex];
    const category = d.categories[d.categoryIndex];
    if (!source || !member || (transfer ? !target || source.id === target.id : !category)) {
      return wx.showToast({ title: "请检查账户、成员和分类", icon: "none" });
    }
    const payload = {
      type: d.kind, amount: Number(d.amount), category_id: transfer ? null : category.id,
      account_id: source.id, to_account_id: transfer ? target.id : null,
      member_id: member.id, occurred_on: d.day, note: d.note
    };
    this.setData({ saving: true });
    try {
      await request("/api/transactions", { method: "POST", data: payload });
      this.setData({ amount: "", note: "" });
      wx.showToast({ title: "已保存" });
    } catch (error) {
      wx.showToast({ title: error.message || "保存失败", icon: "none" });
    } finally {
      this.setData({ saving: false });
    }
  }
});
