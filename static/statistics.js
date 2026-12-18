// Date keys represent local calendar dates. Use UTC only for date arithmetic,
// so time zones and daylight saving cannot move a key to a different day.
function statsDate(key) {
  return new Date(key + "T00:00:00Z");
}

function shiftDay(key, days) {
  const date = statsDate(key);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function monday(key) {
  return shiftDay(key, -((statsDate(key).getUTCDay() + 6) % 7));
}

function daysIn(year, month) {
  return new Date(Date.UTC(year, month, 0)).getUTCDate();
}

function dateKey(year, month, day) {
  return [year, month, Math.min(day, daysIn(year, month))].map(n => String(n).padStart(2, "0")).join("-");
}

function shiftPeriod(period, key, n) {
  if (period === "week" || period === "day") return shiftDay(key, n * (period === "week" ? 7 : 1));
  const [year, month, day] = key.split("-").map(Number);
  const target = new Date(Date.UTC(year, month - 1 + (period === "year" ? n * 12 : n), 1));
  return dateKey(target.getUTCFullYear(), target.getUTCMonth() + 1, day);
}

const statsArrows = {
  year: ["上一年", "下一年"], month: ["上个月", "下个月"],
  week: ["上周", "下周"], day: ["前一天", "后一天"]
};

function isCurrentPeriod(period, date, today) {
  if (period === "week") return monday(date) === monday(today);
  const length = { year: 4, month: 7, day: 10 }[period];
  return date.slice(0, length) === today.slice(0, length);
}

function statsCaption(period, key) {
  const [year, month, day] = key.split("-").map(Number);
  if (period === "year") return year + "年";
  if (period === "month") return year + "年" + month + "月";
  if (period === "day") return `${year}年${month}月${day}日`;
  const start = monday(key);
  const end = shiftDay(start, 6);
  return start.replaceAll("-", "/") + " – " + end.slice(start.slice(0, 4) === end.slice(0, 4) ? 5 : 0).replaceAll("-", "/");
}

// One page of choices, shared by desktop and mobile. Week entries use a
// date in the displayed month, including for weeks spanning two months.
function periodChoices(scope, key) {
  const [year, month, day] = key.split("-").map(Number);
  const first = dateKey(year, month, 1);
  const last = dateKey(year, month, 31);
  const choices = [];
  if (scope === "year") {
    const base = year - (year % 12);
    for (let y = base; y < base + 12; y++) {
      if (y >= 1000 && y <= 9998) choices.push([dateKey(y, month, day), y + "年"]);
    }
  } else if (scope === "month") {
    for (let m = 1; m <= 12; m++) choices.push([dateKey(year, m, day), m + "月"]);
  } else if (scope === "week") {
    for (let start = monday(first); start <= last; start = shiftDay(start, 7)) {
      choices.push([start < first ? first : start, statsCaption("week", start)]);
    }
  } else {
    for (let d = 1; d <= daysIn(year, month); d++) choices.push([dateKey(year, month, d), d]);
  }
  return choices;
}

class StatsPicker {
  constructor(onChange) {
    this.period = "month";
    this.date = localDay();
    this.onChange = onChange;
    this.el = document.querySelector(".stats-period");
    this.dialog = document.querySelector("#statsDateDialog");
    this.year = this.dialog.querySelector('[data-part="year"]');
    this.month = this.dialog.querySelector('[data-part="month"]');
    this.month.replaceChildren(...Array.from({length: 12}, (_, i) => new Option((i + 1) + "月", i + 1)));
    this.el.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      const { quick, move } = button.dataset;
      if (move) this.select(this.period, shiftPeriod(this.period, this.date, Number(move)));
      else if (quick && quick !== "custom") this.select(quick, localDay());
      else {
        this.browse(this.period, this.date);
        this.dialog.showModal();
      }
    });
    bindSheetClose(this.dialog);
    this.dialog.addEventListener("change", () => {
      this.browse(this.scope, dateKey(+this.year.value, +this.month.value, +this.cursor.slice(-2)));
    });
    this.dialog.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button) return;
      const { scope, step, key } = button.dataset;
      if (scope) this.browse(scope, this.cursor);
      else if (step) this.browse(this.scope, this.pageDate(Number(step)));
      else if (key) {
        this.dialog.close();
        this.select(this.scope, key);
      }
    });
    this.render();
  }

  get query() {
    return new URLSearchParams({ period: this.period, date: this.date }).toString();
  }

  select(period, key, reload = true) {
    const changed = period !== this.period || this.date !== key;
    this.period = period;
    this.date = key;
    this.render();
    if (reload && changed) this.onChange();
  }

  pageDate(step) {
    if (this.scope === "year") return shiftPeriod("year", this.cursor, step * 12);
    return shiftPeriod(this.scope === "month" ? "year" : "month", this.cursor, step);
  }

  browse(scope, cursor) {
    // Browsing changes only the dialog. Closing it preserves the applied range.
    this.scope = scope;
    this.cursor = cursor;
    const [year, month] = cursor.split("-").map(Number);
    const choices = periodChoices(scope, cursor);
    for (const button of this.dialog.querySelectorAll("button[data-scope]")) {
      button.setAttribute("aria-pressed", String(button.dataset.scope === scope));
    }
    const range = this.dialog.querySelector(".year-range");
    range.hidden = scope !== "year";
    this.year.hidden = scope === "year";
    this.month.hidden = scope !== "day" && scope !== "week";
    if (scope === "year") {
      range.textContent = choices[0][1] + " – " + choices[choices.length - 1][1];
    } else {
      if (!this.year.options.length || year < +this.year.options[0].value || year > +this.year.options[this.year.length - 1].value) {
        const min = Math.min(1900, year);
        const max = Math.max(2100, year);
        this.year.replaceChildren(...Array.from({ length: max - min + 1 }, (_, i) => new Option((min + i) + "年", min + i)));
      }
      this.year.value = year;
      this.month.value = month;
    }
    for (const button of this.dialog.querySelectorAll("[data-step]")) {
      const target = +this.pageDate(Number(button.dataset.step)).split("-")[0];
      button.disabled = target < 1000 || target > 9998;
    }
    const grid = this.dialog.querySelector(".period-options");
    grid.dataset.scope = scope;
    const weekdays = scope === "day" ? Array.from("一二三四五六日", d => `<span>${d}</span>`).join("") : "";
    const offset = (statsDate(dateKey(year, month, 1)).getUTCDay() + 6) % 7;
    const selected = scope === this.period ? statsCaption(scope, this.date) : "";
    const current = statsCaption(scope, localDay());
    grid.innerHTML = weekdays + choices.map(([key, label], index) => {
      const caption = statsCaption(scope, key);
      if (scope === "week") {
        const first = monday(key);
        const last = shiftDay(first, 6);
        const shortDate = d => Number(d.slice(5, 7)) + "月" + Number(d.slice(-2)) + "日";
        const crossYear = first.slice(0, 4) !== last.slice(0, 4);
        label = `<span>${shortDate(first)} – ${shortDate(last)}</span><small>${crossYear ? "跨年" : "周一至周日"}</small>`;
      }
      const column = scope === "day" && index === 0 ? ` style="grid-column: ${offset + 1}"` : "";
      return `<button type="button" data-key="${key}" aria-label="${caption}" aria-pressed="${caption === selected}"
        ${caption === current ? 'aria-current="date"' : ""}${column}>${label}</button>`;
    }).join("");
  }

  render() {
    const { period, date } = this;
    const [previous, next] = statsArrows[period];
    this.el.dataset.unit = period;
    const active = isCurrentPeriod(period, date, localDay()) ? period : "custom";
    for (const button of this.el.querySelectorAll("[data-quick]")) {
      button.setAttribute("aria-pressed", String(button.dataset.quick === active));
    }
    for (const button of this.el.querySelectorAll("[data-move]")) {
      const step = Number(button.dataset.move);
      const nextYear = +shiftPeriod(period, date, step).split("-")[0];
      button.disabled = nextYear < 1000 || nextYear > 9998;
      const label = step < 0 ? previous : next;
      button.title = label;
      button.setAttribute("aria-label", label);
    }
    this.el.querySelector(".period-caption").textContent = statsCaption(period, date);
  }
}

function calendarTotals(summary) {
  const totals = new Map();
  for (const row of summary.trend) {
    if (!["income", "expense"].includes(row.type)) continue;
    const key = summary.period === "year" ? row.occurred_on.slice(0, 7) : row.occurred_on;
    const entry = totals.get(key) || { income: 0, expense: 0 };
    entry[row.type] += Math.round(row.total * 100);
    totals.set(key, entry);
  }
  return totals;
}

function renderStatsCalendar(calendar, summary, money) {
  const { period, start, end } = summary;
  const totals = calendarTotals(summary);
  const mobile = calendar.id === "mDailyCalendar";
  const prefix = mobile ? "mobile-calendar-" : "calendar-";
  const today = localDay();
  const yearMode = period === "year";
  const caption = statsCaption(period, start);
  const title = { year: "每月收支", month: "每日收支日历", week: "一周收支", day: "当日收支" }[period];
  const heading = document.querySelector("[data-calendar-title]");
  const range = document.createElement("small");
  range.textContent = caption;
  heading.replaceChildren(title, range);
  const container = calendar.parentElement;
  container.dataset.period = period;
  container.setAttribute("aria-label", caption + " " + title);
  calendar.previousElementSibling.hidden = yearMode || period === "day";
  const compact = mobile && (period === "month" || period === "week");
  const shortAmount = cents => cents < 1000000 ? String(cents / 100) : Number((cents / 1000000).toFixed(1)) + "万";
  const cells = [];
  if (period === "month") {
    const offset = (statsDate(start).getUTCDay() + 6) % 7;
    for (let i = 0; i < offset; i++) cells.push(`<div class="${prefix}day is-empty" aria-hidden="true"></div>`);
  }
  const incomeClass = mobile ? "is-income" : "calendar-income";
  const expenseClass = mobile ? "is-expense" : "calendar-expense";
  function addCell(key, label) {
    const { income, expense } = totals.get(key) || { income: 0, expense: 0 };
    const plus = "+" + money.format(income / 100);
    const minus = "−" + money.format(expense / 100);
    const isToday = today.startsWith(key) ? " is-today" : "";
    const attr = yearMode ? "data-jump-month" : "data-calendar-date";
    cells.push(`<button type="button" class="${prefix}day${isToday}" ${attr}="${key}"
      aria-label="查看 ${key} ${yearMode ? "月度统计" : "流水"}，收入 ${plus}，支出 ${minus}">
      <span class="${prefix}date">${label}</span>
      <span class="${prefix}amounts">
        ${income || period === "day" ? `<span class="${incomeClass}">${compact ? "+" + shortAmount(income) : plus}</span>` : ""}
        ${expense || period === "day" ? `<span class="${expenseClass}">${compact ? "−" + shortAmount(expense) : minus}</span>` : ""}
        ${!income && !expense && yearMode ? "<span>—</span>" : ""}
      </span>
      ${period === "day" ? "<strong>查看流水 ›</strong>" : ""}
    </button>`);
  }
  if (yearMode) {
    for (let m = 1; m <= 12; m++) addCell(start.slice(0, 5) + String(m).padStart(2, "0"), m + "月");
  } else {
    for (let key = start; key <= end; key = shiftDay(key, 1)) {
      const [, m, d] = key.split("-").map(Number);
      addCell(key, period === "month" ? d : m + "/" + d);
    }
  }
  calendar.innerHTML = cells.join("");
}

function bindStatsCalendar(calendar, picker, openDay, notify) {
  calendar.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.jumpMonth) picker.select("month", button.dataset.jumpMonth + "-01");
    else if (button.dataset.calendarDate) openDay(button.dataset.calendarDate).catch(() => notify("当天流水加载失败"));
  });
}

// Place the labels in separate columns, in arc order, so even thin slices
// can show their category and percentage without covering each other.
function renderShareChart(chart, details, totals, money) {
  const rows = totals.filter(row => row.type === "expense" && row.total > 0);
  const total = rows.reduce((sum, row) => sum + Math.round(row.total * 100), 0);
  if (!total) {
    chart.innerHTML = '<p class="muted">该时段暂无支出</p>';
    details.replaceChildren();
    return;
  }
  // Alternate large and small categories between the two sides of the ring.
  // Keep the legend in descending order regardless of the drawing order.
  const slices = rows.map(row => {
    const fraction = Math.round(row.total * 100) / total;
    const percent = fraction < 0.001 ? "&lt;0.1%" : Number((fraction * 100).toFixed(1)) + "%";
    return { ...row, color: safeColor(row.color), fraction, percent };
  });
  const order = slices.filter((_, i) => i % 2 === 0).reverse().concat(slices.filter((_, i) => i % 2 === 1));
  let cursor = 0;
  for (const slice of order) {
    const angle = (cursor + slice.fraction / 2) * 2 * Math.PI;
    Object.assign(slice, { start: cursor, x: Math.sin(angle), y: -Math.cos(angle) });
    cursor += slice.fraction;
  }
  const sides = [-1, 1].map(sign => slices.filter(s => (s.x < 0 ? -1 : 1) === sign).sort((a, b) => a.y - b.y));
  const height = Math.max(212, Math.max(...sides.map(side => side.length)) * 39 + 12);
  const cy = height / 2;
  const ring = slices.map(s => `<circle cx="170" cy="${cy}" r="62" fill="none" stroke="${s.color}" stroke-width="32"
    pathLength="100" stroke-dasharray="${100 * s.fraction} 100" stroke-dashoffset="${-100 * s.start}" transform="rotate(-90 170 ${cy})">
    <title>${esc(s.category)} ${s.percent} · ${money.format(s.total)}</title></circle>`).join("");
  const labels = sides.map((side, which) => {
    const sign = which ? 1 : -1;
    let previous = 20 - 39;
    return side.map((s, index) => {
      const y = Math.min(height - 20 - 39 * (side.length - index - 1), Math.max(previous + 39, cy + 81 * s.y));
      previous = y;
      const name = Array.from(s.category);
      const label = name.length > 5 ? name.slice(0, 4).join("") + "…" : s.category;
      const x = 170 + sign * 133;
      const point = radius => (170 + s.x * radius) + "," + (cy + s.y * radius);
      return `<g><title>${esc(s.category)} ${s.percent}</title>
        <polyline points="${point(77)} ${point(81)} ${170 + sign * 81},${cy + s.y * 81} ${170 + sign * 99},${y}" fill="none" stroke="${s.color}" stroke-width="1.5"/>
        <text x="${x}" y="${y - 2}">${esc(label)}</text><text x="${x}" y="${y + 14}" font-weight="750">${s.percent}</text></g>`;
    }).join("");
  }).join("");
  chart.innerHTML = `<svg viewBox="0 0 340 ${height}" role="img" aria-label="支出比例，按分类显示占比" text-anchor="middle">
    ${ring}${labels}<text x="170" y="${cy - 1}" font-size="23" font-weight="750">${rows.length}</text>
    <text x="170" y="${cy + 18}" fill="#587792">支出分类</text></svg>`;
  details.innerHTML = slices.map(s => `<div><i style="background:${s.color}"></i><span>${esc(s.category)}</span>
    <span>${money.format(s.total)}</span><b>${s.percent}</b></div>`).join("");
}
