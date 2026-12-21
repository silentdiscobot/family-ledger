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

test("share chart annotates every expense category including tiny slices", () => {
  const chart = {}, legend = { replaceChildren() { this.innerHTML = ""; } };
  const totals = Array.from({ length: 9 }, (_, i) => ({
    category: "分类" + i, type: "expense", total: i === 0 ? 100 : 0.01
  }));
  totals.push({ type: "income", category: "工资", total: 999 });
  stats.renderShareChart(chart, legend, totals, { format: String });
  for (let i = 0; i < 9; i++) assert.ok(legend.innerHTML.includes(">分类" + i + "</span>"));
  assert.ok(legend.innerHTML.includes("&lt;0.1%"));
  assert.ok(legend.innerHTML.includes("99.9%"));
  assert.ok(chart.innerHTML.includes("支出合计"));
  assert.ok(chart.innerHTML.includes("100.08"));
  assert.ok(chart.innerHTML.includes('class="share-callout"'));
  assert.ok(chart.innerHTML.includes('class="share-callout-percent"'));
  assert.equal((chart.innerHTML.match(/class="share-callout"/g) || []).length, 9);
  assert.ok(!legend.innerHTML.includes("工资"));
  stats.renderShareChart(chart, legend, [], { format: String });
  assert.ok(chart.innerHTML.includes("暂无支出"));
  assert.equal(legend.innerHTML, "");
});

test("share chart renders a continuous ring for a single expense category", () => {
  const chart = {}, legend = {};
  stats.renderShareChart(chart, legend, [{ category: "餐饮", type: "expense", total: 12.34 }], { format: String });
  assert.ok(chart.innerHTML.includes('stroke-dasharray="100 100"'));
  assert.ok(chart.innerHTML.includes('class="share-callout-name"'));
  assert.ok(legend.innerHTML.includes("100%"));
  assert.ok(legend.innerHTML.includes("12.34"));
});

test("share chart balances all callouts across the ring", () => {
  const chart = {}, legend = {};
  const amounts = [42.6, 21.9, 14.7, 10.8, 7.2, 2.1, .7];
  stats.renderShareChart(chart, legend, amounts.map((total, i) => ({ category: "分类" + i, type: "expense", total })), { format: String });
  const left = (chart.innerHTML.match(/class="share-callout" text-anchor="end"/g) || []).length;
  const right = (chart.innerHTML.match(/class="share-callout" text-anchor="start"/g) || []).length;
  assert.equal(left + right, amounts.length);
  assert.ok(Math.abs(left - right) <= 1);
});

test("clustered expense slices use separate ordered leader heads and smooth noncrossing paths", () => {
  const chart = {}, legend = {};
  const amounts = [54.3, 17.6, 13.4, 5.1, 2.9, 2.4, 1.8, 1.5, 1];
  stats.renderShareChart(chart, legend, amounts.map((total, i) => ({ category: "分类" + i, type: "expense", total })), { format: String });
  const leaders = [...chart.innerHTML.matchAll(/class="share-leader" d="([^"]+)"/g)].map(match =>
    match[1].match(/-?\d+(?:\.\d+)?/g).map(Number));
  assert.equal(leaders.length, amounts.length);
  assert.equal((chart.innerHTML.match(/class="share-leader-dot"/g) || []).length, amounts.length);
  assert.ok(!chart.innerHTML.includes("<polyline"));
  for (const side of [-1, 1]) {
    const group = leaders.filter(points => Math.sign(points[2] - 180) === side);
    assert.ok(group.length >= 2);
    for (let index = 0; index < group.length; index++) {
      // All horizontal segments stop at one rail; the curve starts and ends
      // at ordered heights with matching horizontal tangents.
      const [x, y, rail, c1x, c1y, c2x, c2y, tip, targetY] = group[index];
      assert.equal(c1y, y);
      assert.equal(c2y, targetY);
      assert.equal(c1x, c2x);
      assert.ok((rail - x) * side >= 0);
      assert.ok((tip - rail) * side > 0);
      if (index) {
        assert.ok(y > group[index - 1][1]);
        assert.ok(targetY - group[index - 1][8] >= 37.999);
      }
    }
  }
});

test("share chart expands vertically rather than dropping annotations for many categories", () => {
  const chart = {}, legend = {};
  const rows = Array.from({ length: 24 }, (_, i) => ({ category: "分类" + i, type: "expense", total: i + 1 }));
  stats.renderShareChart(chart, legend, rows, { format: String });
  assert.equal((chart.innerHTML.match(/class="share-callout"/g) || []).length, rows.length);
  const height = Number(chart.innerHTML.match(/viewBox="0 0 360 (\d+)"/)[1]);
  assert.ok(height > 260);
  for (const match of chart.innerHTML.matchAll(/class="share-callout-percent" x="[^"]+" y="([\d.]+)"/g)) {
    assert.ok(Number(match[1]) < height);
  }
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
