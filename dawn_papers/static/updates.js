import { setDiagnostic } from "./diagnostics.js";

// 仅当正式版页面打开并完成首次设置后检查。多页面和重新启动共用服务端的检查时间。
export function programUpdates(request, initial, installBlock) {
  const get = id => document.getElementById(id);
  const panel = get("program-updates"), box = get("automatic-check"), check = get("version-check");
  const result = get("version-result"), banner = get("new-version");
  const notes = get("version-notes"), download = get("version-download");
  const install = get("version-install"), resume = get("version-resume"), hint = get("version-hint");
  const phases = {
    checking: "正在复核发布版本…", downloading: "正在下载更新包…",
    verifying: "正在校验更新包…", restarting: "正在重启朝闻道，页面会自动恢复…",
  };
  let state = initial, timer, started = false, target = "";
  panel.hidden = false;

  function guard() {
    const block = installBlock();
    install.hidden = !!target || state.can_install !== true || !/^\d+\.\d+\.\d+$/.test(state.available);
    install.disabled = install.hidden || check.disabled || !!block;
    hint.hidden = install.hidden;
    hint.textContent = block || "更新到 " + state.available + " 后将自动重启朝闻道，请保持本页打开。";
  }

  function outcome() {
    const job = state.install;
    if (job?.stage === "failed") return job.message || "更新失败，请稍后重试。";
    if (job?.stage === "done" && state.current === job.target) return "已更新至 " + state.current + "。";
    if (job?.stage === "rolled_back" && state.current !== job.target) {
      return "更新未完成，已恢复到 " + state.current + "。" + (job.message || "");
    }
    return "";
  }

  function show() {
    const version = state.available;
    const errors = {
      access: "暂时无法访问公开发布页，请检查网络连接和联网权限。",
      limit: "GitHub 暂时限制了访问频率，请稍后再试。",
      error: "未能检查版本，请确认网络连接后重试。",
    };
    const message = {
      idle: "还没有检查过程序版本。",
      empty: "仓库中暂时没有正式发布的版本。",
      ok: version ? "" : "暂未发现更高的正式版本。",
    }[state.status] || "";
    box.checked = state.enabled;
    get("installed-version").textContent = "当前 " + state.current + (version ? " · 已发布 " + version : "");
    const found = !version ? "" : (errors[state.status] ? "上次检查发现了更高版本。" : "") +
      (!state.download ? "暂未找到对应的 Windows 安装包。" :
        state.can_install ? "可以更新到 " + version + "。" : "可查看更新说明或手动下载。");
    const last = outcome();
    const installFailed = ["rolled_back","failed"].includes(state.install?.stage);
    const action = errors[state.status] ? "check" : installFailed ? "install" : null;
    setDiagnostic("version", action ? {action, updates:state} : null);
    result.textContent = errors[state.status] ? errors[state.status] + found : last || (message + found);
    get("version-time").textContent = state.checked
      ? "上次检查 " + new Date(state.checked * 1000).toLocaleString("zh-CN", {hour12: false}) : "";
    notes.href = state.notes;
    notes.textContent = version ? "查看更新说明" : "查看发布页";
    download.hidden = !state.download;
    if (state.download) download.href = state.download;
    else download.removeAttribute("href");
    banner.hidden = !version;
    banner.textContent = version ? "朝闻道 " + version + " 已发布 · 查看程序更新 →" : "";
    guard();
  }

  function schedule(wait) {
    clearTimeout(timer);
    if (started && state.enabled && !target) {
      timer = setTimeout(() => change({action: "due"}), Math.max(60, wait) * 1000);
    }
  }

  async function change(body) {
    if (check.disabled) return;
    clearTimeout(timer);
    box.disabled = check.disabled = true;
    setDiagnostic("version", null);
    guard();
    if (body.action) result.textContent = "正在检查 GitHub 正式版…";
    try {
      state = await request("/updates", "POST", body);
      show();
      schedule(state.wait);
    } catch (error) {
      show();
      result.textContent = body.action ? "未能完成检查，请稍后重新打开朝闻道。" : "设置未确认，请刷新页面核对。";
      setDiagnostic("version", {action:body.action || "preference", error, updates:state});
      schedule(6 * 3600);
    } finally {
      box.disabled = check.disabled = false;
      guard();
    }
  }

  function lock(active) {
    clearTimeout(timer);
    box.disabled = check.disabled = active;
    for (const id of ["setup", "review", "refresh", "back-to-paper"]) get(id).inert = active;
    resume.hidden = true;
    guard();
  }

  // 安装只提交一次。服务切换期间只读状态，不能把断连或端口恢复当作成功。
  async function follow(version, submit = false) {
    target = version;
    setDiagnostic("version", null);
    lock(true);
    panel.open = true;
    result.textContent = submit ? "正在提交更新请求…" : "正在确认更新状态…";
    result.focus();
    let snapshot;
    if (submit) {
      try {
        snapshot = await request("/updates", "POST", {action:"install", target});
      } catch (error) {
        if (error.status) return finish(error.message, error);
      }
    }
    let deadline = Date.now() + 90000;
    while (Date.now() < deadline) {
      try {
        snapshot ??= await request("/updates");
        const job = snapshot.install;
        if (job?.target !== target) break;
        const stage = job.stage;
        if (stage === "failed") {
          state = snapshot;
          return finish(job.message || "更新失败，请稍后重试。");
        }
        if (stage === "done" || stage === "rolled_back") {
          const confirmed = (await request("/bootstrap")).updates;
          const expected = stage === "done" ? target : state.current;
          if (confirmed?.install?.target !== target || confirmed.install.stage !== stage ||
              confirmed.current !== snapshot.current || confirmed.current !== expected) break;
          history.replaceState(null, "", "?settings=1#program-updates");
          location.reload();
          return;
        }
        if (!phases[stage]) break;
        if (stage !== "restarting") deadline = Date.now() + 90000;
        const text = job.message || phases[stage];
        if (result.textContent !== text) result.textContent = text;
      } catch {
        const text = "暂时无法连接朝闻道，正在重连…";
        if (result.textContent !== text) result.textContent = text;
      }
      snapshot = null;
      await new Promise(resolve => setTimeout(resolve, 1500));
    }
    panel.open = true;
    result.textContent = "尚未确认更新结果。请重新连接，或重新打开朝闻道查看当前版本。";
    resume.hidden = false;
    setDiagnostic("version", {action:"install", updates:{install:{target}}});
  }

  function finish(message, error) {
    target = "";
    lock(false);
    show();
    if (error) setDiagnostic("version", {action:"install", updates:state, error});
    result.textContent = message;
    schedule(state.wait);
  }

  install.onclick = () => {
    guard();
    if (!install.disabled) follow(state.available, true);
  };
  resume.onclick = () => follow(target);
  box.onchange = () => change({enabled: box.checked});
  check.onclick = () => change({action: "check"});
  show();
  if (phases[state.install?.stage] && new URLSearchParams(location.search).get("settings") === "1") {
    follow(state.install.target);
  }
  if (target || location.hash === "#program-updates") {
    panel.open = true;
    requestAnimationFrame(() => panel.scrollIntoView({block: "center"}));
  }
  return {
    guard,
    start() {
      if (started) return;
      started = true;
      schedule(state.wait);
    },
  };
}
