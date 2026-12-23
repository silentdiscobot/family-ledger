(() => {
  const dialog = document.querySelector("#collab");
  const content = dialog.querySelector("#collab-content");
  const problem = dialog.querySelector("#collab-error");
  const statuses = {
    pending: "待审批", joined: "已加入", rejected: "已拒绝",
    cancelled: "已撤回", expired: "已失效", approved: "已通过", reversed: "已冲销"
  };
  const roles = '<option value="">选择授予的角色</option><option value="viewer">只读成员</option><option value="editor">记账成员</option><option value="household_admin">家庭管理员</option>';
  let center = "collab";
  let me;
  let invitation;
  let leave;
  let selection;
  let directInvite;
  const post = (path, data = {}) => api(path, { method: "POST", body: JSON.stringify(data) });
  const btn = (action, label, id = "", style = "") =>
    `<button type="button" class="${style}" data-act="${action}" data-key="${id}">${label}</button>`;
  const field = id => content.querySelector("#" + id);
  const date = seconds => new Date(seconds * 1000).toLocaleDateString();
  const back = btn("main", "‹ 返回", "", "quiet");

  function display(title, html) {
    dialog.querySelector("h2").textContent = title;
    problem.textContent = "";
    content.innerHTML = html;
    if (!dialog.open) dialog.showModal();
    content.scrollTop = 0;
  }

  function summary(info) {
    const span = info.start ? `${info.start} 至 ${info.end} · ` : "";
    return `<p>${span}${info.count} 笔 · ${info.notes ? "含备注" : "隐藏备注"}</p>
      <p>收入 ${money.format(info.income)}　支出 ${money.format(info.expense)}　转账 ${money.format(info.transfer)}</p>
      ${info.accounts.map(a => `<p>独立账户 · ${esc(a.name)}　${money.format(a.balance)}</p>`).join("")}
      ${info.assets.map(a => `<p>${a.type === "asset" ? "资产" : "负债"} · ${esc(a.name)}　${money.format(a.amount)}</p>`).join("")}
      <strong>净资产变化　${money.format(info.delta)}</strong>`;
  }

  function joinRow(row) {
    const mine = row.user_id === me.uid;
    const controls = mine ? btn("cancelJoin", "撤回", row.id, "quiet")
      : `<select aria-label="授予角色">${roles}</select>${btn("accept", "批准加入", row.id)}${btn("reject", "拒绝", row.id, "quiet")}`;
    return `<article><strong>${mine ? esc(row.name) : esc(row.display_name + " · " + row.username)} · ${statuses[row.status]}</strong>
      <p>${esc(row.inviter)} 邀请加入 · ${date(row.expires)} 到期 ${esc(roleNames[row.role] || "")}</p>
      ${row.status === "pending" ? controls : ""}</article>`;
  }

  function applicationRow(row) {
    const mine = row.user_id === me.uid;
    let actions = "";
    if (row.status === "pending") {
      if (mine) actions += btn("cancelMerge", "撤回", row.id, "quiet");
      if (me.family?.role === "household_admin" && me.family.household_id === row.household_id && (!mine || me.solo)) {
        actions += btn("approve", row.kind === "claim" ? "确认归属" : "确认合并", row.id) + btn("deny", "退回", row.id, "quiet");
      }
    } else if (row.status === "approved" && row.kind === "merge" && me.family?.role === "household_admin" && me.family.household_id === row.household_id) {
      actions += btn("reverse", "冲销本批次", row.id, "danger");
    }
    const title = row.kind === "claim" ? "归属认领" : "数据合并";
    return `<article><strong>${title} #${row.id} · ${statuses[row.status]}</strong>
      <p>${esc(row.display_name)}（${esc(row.username)}）→ ${esc(row.name)} · ${date(row.created)}</p>
      ${summary(row.summary)}
      ${row.summary.ids?.length && ["pending","approved"].includes(row.status) ? btn("claimList", "核对流水", row.id, "quiet") : ""}
      <div>${actions}</div></article>`;
  }

  async function refresh() {
    me = await api("/api/me");
    invitation ||= me.invite;
    const familyCount = me.joins.filter(row => row.status === "pending" && row.user_id !== me.uid).length + me.received.length;
    const dataCount = me.applications.filter(row =>
      row.status === "pending" && (row.user_id !== me.uid || me.solo)).length + me.packages.length;
    for (const [key, count] of [["collab", familyCount], ["data", dataCount]]) {
      const badge = document.querySelector(`[data-pending="${key}"]`);
      badge.textContent = count ? count + " 项待办" : key === "data" && me.offerMerge ? "待合并" : "";
      badge.hidden = !badge.textContent;
    }
  }

  function hero(title, description, icon) {
    const graphic = document.querySelector(".profile-menu-icon.is-" + icon).outerHTML;
    return `<article class="book center-heading">${graphic}<div><h3>${esc(title)}</h3><p>${esc(description)}</p></div></article>`;
  }

  function row(action, label, hint = "", key = "") {
    return `<button class="center-row" type="button" data-act="${action}" data-key="${key}">
      <span>${esc(label)}${hint ? `<small>${esc(hint)}</small>` : ""}</span>
      <span aria-hidden="true">›</span></button>`;
  }

  function requests(list, render) {
    const active = list.filter(item => item.status === "pending");
    const closed = list.filter(item => item.status !== "pending");
    return (active.length ? "<h3>待处理</h3>" + active.map(render).join("") : "") +
      (closed.length ? `<details><summary>申请与回执 · ${closed.length}</summary>${closed.map(render).join("")}</details>` : "");
  }

  function security() {
    const user = state.currentUser;
    if (!user) throw Error("账号信息正在加载，请稍后重试");
    const info = [user.username, user.wechat_bound ? "微信已绑定" : "微信未绑定"];
    display("账号与安全", `${hero(user.display_name, info.join(" · "), "security")}
      <article class="center-list">
        <button class="center-row" type="button" data-family-open="editLogin">
          <span>账号与密码<small>${me.hasPassword ? "修改昵称、用户名和登录密码" : "微信登录后 10 分钟内可设置密码"}</small></span><span aria-hidden="true">›</span>
        </button>
        ${row("recovery", "生成恢复码", "忘记密码时可用于找回账号")}
        ${row("combine", "合并本人账号", "验证两个账号，统一微信登录")}
      </article>
      <article class="center-list">${row("sessions", "退出其他设备", "仅保留本次登录")}</article>`);
  }

  function familyCenter() {
    const f = me.family;
    const joined = f ? `${hero(f.name, "家庭 #" + f.household_id + " · " + roleNames[f.role], "collab")}
      <article class="center-list">
        ${row("members", "成员与权限", f.role === "household_admin" ? "管理成员、分配家庭角色" : "查看家庭成员")}
        ${row("inviteForm", "邀请家人", "通过二维码、链接或邀请码加入")}
      </article>`
      : `${hero("尚未加入家庭", "加入后，新流水统一计入家庭账。", "collab")}
         <article class="center-list">${row("joinForm", "加入家庭", "使用邀请码或邀请链接")}
         ${row("createForm", "创建家庭")}</article>`;
    const inbox = me.received.map(item => `<article><strong>${esc(item.display_name)} 邀请你加入 ${esc(item.name)}</strong>
        ${btn("direct", "核对邀请", item.id)}</article>`).join("");
    display("家庭协作", `${joined}${inbox}${requests(me.joins, joinRow)}
      ${me.invites.length ? `<details><summary>有效邀请 · ${me.invites.length}</summary>
        ${me.invites.map(i => `<p>邀请 #${i.id} · ${date(i.expires)} 到期 ${btn("revoke","撤销",i.id,"quiet")}</p>`).join("")}</details>` : ""}
      ${me.events.length ? `<details><summary>家庭操作记录</summary>${me.events.map(e => `<p>${date(e.created)} · ${esc(e.display_name)} · ${esc(e.action)}</p>`).join("")}</details>` : ""}
      ${f ? btn("leave","退出家庭","","danger") : ""}`);
  }

  function dataCenter() {
    const current = me.family?.name || "个人账本";
    display("账本数据", `${hero(current, me.family ? "首页可切换个人或家庭视图。" : "加入家庭前的记录可在入户后申请合并。", "data")}
      <article class="center-list">
        ${row("details", "流水明细", me.personal ? "查看本人收支" : "查看全家收支")}
        ${me.family ? row("merge", "合并历史数据", "选择加入前的记录，提交家庭管理员审批") +
          row("claim", "认领家庭旧账", "确认退出家庭时可以携带的收支") : ""}
      </article>
      ${requests(me.applications, applicationRow)}
      ${me.packages.map(p => `<article><strong>离户记录副本</strong><p>${date(p.expires)} 前可领取</p>${btn("collect","领取历史记录",p.id)}</article>`).join("")}
      ${me.archives.length ? `<h3>历史归档</h3><article class="center-list">
        ${me.archives.map(a => row("archive",a.name,"查看归档流水",a.id)).join("")}</article>` : ""}`);
  }

  async function main() {
    await refresh();
    if (center === "security") return security();
    if (center === "data") return dataCenter();
    familyCenter();
  }

  function inviteForm() {
    display("邀请家人", `${back}<article>
      <h3>${esc(me.family.name)}</h3>
      <input id="recipient" placeholder="指定登录用户名（选填）" aria-label="受邀用户名">
      ${me.family.role === "household_admin" ? `<select id="target-member"><option value="">加入时新建或恢复成员</option>
        ${state.members.filter(m => !m.retired && !state.users.some(u => u.member_id === m.id)).map(m => `<option value="${m.id}">关联 · ${esc(m.name)}</option>`).join("")}</select>` : ""}
      ${btn("invite","生成邀请")}</article>`);
  }

  function joinForm() {
    display("加入家庭", `${back}<article>
      <input id="code" autocomplete="off" placeholder="输入邀请码或邀请链接" value="${esc(invitation || "")}">
      ${btn("previewInvite","核对邀请")}</article>`);
  }

  async function previewInvite(id) {
    directInvite = id;
    if (!id) invitation = field("code").value.trim().split("/").pop();
    const info = await post("/api/invites/preview", {code: invitation, invite_id:id});
    display("确认邀请", `${back}<article><h3>${esc(info.name)} · #${info.id}</h3>
      <p>${esc(info.inviter)} 邀请你加入。加入后，新记录统一计入家庭账。历史记录可单独申请合并。</p>
      ${btn("join","提交加入申请")}</article>`);
  }

  function line(item) {
    return `${esc(item.occurred_on)} · ${typeText(item.type)} ${money.format(item.amount)}
      <small>${esc([item.account, item.member, item.category, item.note].filter(Boolean).join(" · "))}</small>`;
  }

  async function choose(kind) {
    const data = await api("/api/merges/items?kind=" + kind);
    if (kind === "merge" && me.offerMerge) {
      await post("/api/me/merge-notice");
      await refresh();
    }
    const merge = kind === "merge";
    display(merge ? "选择历史数据" : "认领本人收支", `${back}
      <article><strong>${data.items.length} 笔可选 · 已跳过 ${data.skipped} 笔</strong>
      <p>${merge ? "默认只合并历史，不影响余额。家庭会保留已批准的副本。" : "只选择属于你本人的收支，经确认后可随你退出。共同支出留在家庭。"}</p>
      <input type="search" id="search" placeholder="筛选成员、账户、分类或备注">
      <div class="date-range"><input type="date" id="start" aria-label="起始日"><input type="date" id="end" aria-label="截止日"></div>
      <label><input type="checkbox" id="all" ${merge ? "checked" : ""}>选中筛选结果</label>
      <div class="picks">${data.items.map(i => `<label data-date="${i.occurred_on}"><input type="checkbox" name="ids" value="${i.id}" ${merge ? "checked" : ""}><span>${line(i)}</span></label>`).join("")}</div>
      ${merge ? `<label><input id="notes" type="checkbox">分享所选流水的备注</label>
      <label><input id="balances" type="checkbox">同时纳入全部独立账户余额</label>
      ${data.assets.map(a => `<label><input type="checkbox" name="assets" value="${a.id}">${a.type === "asset" ? "资产" : "负债"} · ${esc(a.name)} ${money.format(a.amount)}</label>`).join("")}` : ""}
      ${btn("preview", "核对清单", kind)}</article>`);
    const labels = content.querySelectorAll("[data-date]");
    function filter() {
      for (const label of labels) {
        const day = label.dataset.date;
        label.hidden = !label.textContent.includes(field("search").value.trim()) ||
          (field("start").value && day < field("start").value) || (field("end").value && day > field("end").value);
      }
    }
    for (const id of ["start","end","search"]) field(id).oninput = filter;
    field("all").onchange = () => labels.forEach(l => l.querySelector("input").checked = !l.hidden && field("all").checked);
  }

  async function action(button) {
    const kind = button.dataset.act;
    const key = button.dataset.key;
    const join = "/api/join-requests/" + key;
    const merge = "/api/merges/" + key;
    switch (kind) {
      case "details":
        dialog.close();
        showModule("bills");
        return;
      case "inviteForm": return inviteForm();
      case "createForm":
        return display("创建家庭", `${back}<article><input id="new-name" placeholder="家庭名称" maxlength="50">${btn("create","创建家庭")}</article>`);
      case "joinForm": return joinForm();
      case "members":
        dialog.close();
        showModule("settings");
        return showSubview(document.querySelector('[data-module="settings"]'),"members");
      case "create":
        await post("/api/me/families", {name:field("new-name").value});
        return location.reload();
      case "invite": {
        const result = await post("/api/family/invites", {username:field("recipient").value, member_id:field("target-member")?.value});
        return display("分享邀请", `${back}<article class="share"><h3>${esc(me.family.name)} · 邀请 #${result.id}</h3>
          <img src="data:image/png;base64,${result.qr}" alt="家庭邀请二维码"><strong>${result.code}</strong>
          <p>48 小时内有效，仅可使用一次。</p><input id="share" readonly value="${esc(result.url)}">
          ${btn("copy","复制邀请链接")}</article>`);
      }
      case "copy":
        field("share").select();
        if (navigator.clipboard) await navigator.clipboard.writeText(field("share").value);
        else if (!document.execCommand("copy")) throw Error("请长按复制链接");
        button.textContent = "已复制";
        return;
      case "revoke":
        await api("/api/family/invites/" + key, {method:"DELETE"});
        break;
      case "direct": return previewInvite(key);
      case "previewInvite": return previewInvite();
      case "join":
        await post("/api/join-requests", {code:invitation, invite_id:directInvite});
        invitation = "";
        break;
      case "cancelJoin": await post(join + "/cancel"); break;
      case "accept":
      case "reject":
        await post(join + "/decision", {approve:kind === "accept", role:button.parentNode.querySelector("select").value});
        break;
      case "leave":
        leave = await post("/api/family/leave/preview");
        return display("退出家庭", `${back}<article>
          <p>退出后将失去当前家庭的访问权限，家庭历史与余额保留。已有个人记录始终保留。</p>
          <details><summary>可带走 ${leave.items.length} 笔，已存在 ${leave.skipped} 笔</summary>
          ${leave.items.map(i => `<p>${line(i)}</p>`).join("")}</details>
          <p>离户副本仅统计收支，隐藏家庭账户与备注。</p>
          ${leave.archive ? '<label><input type="checkbox" id="archive">我是最后一位成员，确认归档家庭</label>' : ""}
          ${btn("carry", "携带并退出")}
          ${btn("drop", "直接退出","","danger")}</article>`);
      case "carry":
      case "drop":
        await post("/api/family/leave", {carry:kind === "carry", revision:leave.revision, archive:field("archive")?.checked});
        return location.reload();
      case "collect":
        await post("/api/me/exit-packages/" + key + "/claim");
        await load();
        break;
      case "restore":
        if (!confirm(me.family ? "将原账号的流水、余额和资产加入历史清单？提交家庭审批后才会计入家庭账。" : "将原账号的流水、余额和资产恢复到当前账本？")) return;
        await post("/api/me/archives/" + key + "/restore");
        await load();
        break;
      case "merge":
      case "claim": return choose(kind);
      case "preview": {
        const selected = name => [...content.querySelectorAll('input[name="' + name + '"]:checked')].filter(i => !i.closest("label").hidden).map(i => Number(i.value));
        selection = {kind:key, ids:selected("ids"), assets:selected("assets"), notes:!!field("notes")?.checked, balances:!!field("balances")?.checked};
        const result = await post("/api/merges/preview", selection);
        selection.revision = result.revision;
        return display("确认提交", `${back}<article><h3>${esc(me.family.name)}</h3>${summary(result.summary)}
          <p>确认后将提交给家庭管理员审批。</p>${btn("submit","提交申请")}</article>`);
      }
      case "submit": await post("/api/merges", selection); break;
      case "cancelMerge": await post(merge + "/cancel"); break;
      case "approve":
      case "deny":
        if (kind === "approve" && !confirm("确认通过这份清单并立即生效？")) return;
        await post(merge + "/decision",{approve:kind === "approve"});
        await load();
        break;
      case "reverse":
        if (!confirm("确认冲销此批次的记录、独立余额和资产？")) return;
        await post(merge + "/reverse");
        await load();
        break;
      case "claimList":
      case "archive": {
        const rows = await api(kind === "archive" ? "/api/me/archives/" + key : merge + "/records");
        const archive = kind === "archive" && me.archives.find(a => a.id === Number(key));
        const restore = archive?.can_restore ? btn("restore", me.family ? "加入待合并历史" : "恢复到当前账本", key) : "";
        return display("流水明细", back + restore + (rows.map(i => `<article>${line(i)}</article>`).join("") || "<p>暂无流水</p>"));
      }
      case "sessions":
        if (!confirm("确认退出其他设备？")) return;
        await post("/api/me/sessions");
        return location.reload();
      case "combine":
        return display("合并本人账号", back + `<article>
          <p>保留当前账号。请先用另一个账号退出所属家庭，并确保两个账号均已设置个人密码。</p>
          <input id="primary-password" type="password" placeholder="当前账号密码" autocomplete="off">
          <input id="secondary" placeholder="另一个账号的登录用户名" autocomplete="off">
          <input id="secondary-password" type="password" placeholder="另一个账号密码" autocomplete="off">
          ${btn("verifyBoth","核对两个账号")}</article>`);
      case "verifyBoth": {
        const credentials = {password:field("primary-password").value, username:field("secondary").value, other_password:field("secondary-password").value};
        const result = await post("/api/me/consolidate", credentials);
        display("确认主账号", back + `<article>
          <h3>保留 ${esc(result.primary)}</h3>
          <p>${esc(result.secondary)} 将停止登录，${result.wechat} 个微信绑定转入主账号，原账本归档。</p>
          <p>原记录可在「账本数据 → 历史归档」中单独处理。</p>
          <button type="button" id="confirm-combine">确认合并并停用原账号</button></article>`);
        field("confirm-combine").onclick = () => handle(async () => {
          await post("/api/me/consolidate", {...credentials, revision:result.revision, confirm:true});
          location.reload();
        });
        return;
      }
      case "recovery":
        return display("生成恢复码", back + `<article><p>重新生成会使旧恢复码失效。纯微信账号请先设置密码。</p>
          <input id="verify" type="password" autocomplete="current-password" placeholder="当前密码">${btn("issue","生成一次性恢复码")}</article>`);
      case "issue": {
        const result = await post("/api/me/recovery",{password:field("verify").value});
        return display("保存恢复码", back + `<article><strong>${result.code}</strong><p>请单独妥善保存，仅展示一次。</p></article>`);
      }
    }
    await main();
  }

  async function handle(task) {
    problem.textContent = "";
    try { await task(); }
    catch (error) {
      if (dialog.open) problem.textContent = error.message;
      else toast(error.message);
    }
  }
  dialog.querySelector("[data-close]").onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    if (!dialog.open) content.replaceChildren();
  });
  content.onclick = async event => {
    const button = event.target.closest("[data-act]");
    if (!button || button.disabled) return;
    button.disabled = true;
    await handle(() => action(button));
    button.disabled = false;
  };
  document.querySelectorAll("[data-center]").forEach(button => {
    button.onclick = () => {
      center = button.dataset.center;
      handle(main);
    };
  });
  handle(async () => {
    await refresh();
    if (invitation) {
      center = "collab";
      showModule("settings");
      if (me.family) {
        familyCenter();
        problem.textContent = "请先退出当前家庭，再打开邀请链接申请加入新家庭。";
        return;
      }
      joinForm();
      await previewInvite();
    }
  });
})();
