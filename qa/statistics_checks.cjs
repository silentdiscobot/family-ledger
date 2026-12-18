// node --test qa/statistics_checks.cjs
const assert = require("node:assert/strict");
const { test } = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const stats = { esc: String, safeColor: () => "#0876ac" };
vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../static/statistics.js"), "utf8"), stats);

test("changing month and year clamps the day before navigating", () => {
  assert.equal(stats.shiftPeriod("month", "2024-01-31", 1), "2024-02-29");
  assert.equal(stats.shiftPeriod("year", "2024-02-29", 1), "2025-02-28");
  assert.equal(stats.shiftPeriod("month", "2025-01-31", -1), "2024-12-31");
  assert.equal(stats.shiftPeriod("day", "2024-02-29", 1), "2024-03-01");
});

test("Monday to Sunday keeps both years on a cross-year week", () => {
  for (const day of ["2024-12-30", "2025-01-01", "2025-01-05"]) {
    assert.equal(stats.statsCaption("week", day), "2024/12/30 – 2025/01/05");
    assert.equal(stats.monday(stats.shiftPeriod("week", day, 1)), "2025-01-06");
  }
});

test("calendar keys keep matching day numbers separate and exclude transfers", () => {
  const trend = [
    { occurred_on: "2024-01-01", type: "expense", total: 0.11 },
    { occurred_on: "2024-01-02", type: "expense", total: 0.18 },
    { occurred_on: "2024-01-02", type: "income", total: 15 },
    { occurred_on: "2024-02-01", type: "expense", total: 7 },
    { occurred_on: "2024-02-01", type: "transfer", total: 32 },
  ];
  const months = stats.calendarTotals({ period: "year", trend });
  assert.equal(months.get("2024-01").expense, 29);
  assert.equal(months.get("2024-01").income, 1500);
  assert.equal(months.get("2024-02").expense, 700);
  const days = stats.calendarTotals({ period: "month", trend });
  assert.equal(days.get("2024-01-01").expense, 11);
  assert.equal(days.get("2024-02-01").expense, 700);
});

test("share chart labels all expense categories including small slices and clears empty periods", () => {
  const chart = {}, legend = { replaceChildren() { this.innerHTML = ""; } };
  const totals = Array.from({ length: 9 }, (_, i) => ({
    category: "分类" + i, type: "expense", total: i === 0 ? 100 : 0.01
  }));
  totals.push({ type: "income", category: "工资", total: 999 });
  stats.renderShareChart(chart, legend, totals, { format: String });
  for (let i = 0; i < 9; i++) assert.ok(chart.innerHTML.includes(">分类" + i + "</text>"));
  assert.ok(chart.innerHTML.includes("&lt;0.1%"));
  assert.ok(chart.innerHTML.includes("99.9%"));
  assert.ok(!legend.innerHTML.includes("工资"));
  stats.renderShareChart(chart, legend, [], { format: String });
  assert.ok(chart.innerHTML.includes("暂无支出"));
  assert.equal(legend.innerHTML, "");
});

test("picker offers complete months, leap days and cross-year weeks", () => {
  const months = stats.periodChoices("month", "2024-01-31");
  assert.equal(months.length, 12);
  assert.equal(months[1][0], "2024-02-29");
  assert.equal(stats.periodChoices("day", "2024-02-03").length, 29);
  assert.equal(stats.periodChoices("day", "2025-02-03").length, 28);
  const weeks = stats.periodChoices("week", "2024-12-09");
  assert.equal(weeks.length, 6);
  assert.equal(weeks.at(-1)[1], "2024/12/30 – 2025/01/05");
  const jan = stats.periodChoices("week", "2025-01-01");
  assert.equal(jan[0][1], weeks.at(-1)[1]);
  assert.equal(jan[0][0], "2025-01-01");
});

test("records use the current local month unless a date range is supplied", () => {
  const ledger = { URLSearchParams, FormData: class { constructor(fields) { return fields; } } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../static/ledger.js"), "utf8"), ledger);
  ledger.localDay = () => "2024-02-05";
  assert.equal(ledger.recordParams([]), "?start=2024-02-01&end=2024-02-29");
  assert.equal(ledger.recordParams([["type", "expense"]]), "?type=expense&start=2024-02-01&end=2024-02-29");
  assert.equal(ledger.recordParams([], { range: "custom", start: "2022-12-15", end: "2023-01-09" }),
    "?start=2022-12-15&end=2023-01-09");
  assert.equal(ledger.recordParams([["q", " test "]], { range: "all", member_id: "2" }), "?q=test&member_id=2");
  ledger.localDay = () => "2025-01-01";
  assert.equal(ledger.recordParams([], { range: "previous" }), "?start=2024-12-01&end=2024-12-31");
  assert.equal(ledger.recordParams([], { range: "custom", end: "2024-12-02" }), "?end=2024-12-02");
  ledger.localDay = () => "2025-04-30";
  assert.equal(ledger.recordParams([]), "?start=2025-04-01&end=2025-04-30");
});

test("quick periods follow the local date, including weeks shared by two years", () => {
  const now = "2025-01-01";
  assert.equal(stats.isCurrentPeriod("week", "2024-12-30", now), true);
  assert.equal(stats.isCurrentPeriod("month", "2024-12-30", now), false);
  assert.equal(stats.isCurrentPeriod("month", "2025-01-31", now), true);
  assert.equal(stats.isCurrentPeriod("year", "2025-08-08", now), true);
  assert.equal(stats.isCurrentPeriod("day", "2024-12-31", now), false);
});
