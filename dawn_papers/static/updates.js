// 仅当正式版页面打开并完成首次设置后检查。多页面和重新启动共用服务端的检查时间。
export function programUpdates(request, initial) {
  const get = id => document.getElementById(id);
  const panel = get("program-updates"), box = get("automatic-check"), check = get("version-check");
  const result = get("version-result"), banner = get("new-version");
  const notes = get("version-notes"), download = get("version-download");
  let state = initial, timer, started = false;
  panel.hidden = false;

  function show() {
    const version = state.available;
    const errors = {
      access: "暂时无法访问发布页，请确认本机 Git 已登录有权限的 GitHub 账号。",
      limit: "GitHub 暂时限制了访问频率，请稍后再试。",
      error: "未能检查版本，请确认网络连接后重试。",
    };
    const message = errors[state.status] || ({
      idle: "还没有检查过程序版本。",
      empty: "仓库中暂时没有正式发布的版本。",
      ok: version ? "" : "暂未发现更高的正式版本。",
    })[state.status];
    box.checked = state.enabled;
    get("installed-version").textContent = "当前 " + state.current + (version ? " · 已发布 " + version : "");
    const found = version ? (errors[state.status] ? "上次检查发现了更高版本。" : "") +
      (state.download ? "请登录有权限的 GitHub 账号下载，解压到新目录后再切换版本。" : "暂未找到对应的 Windows 安装包。") : "";
    result.textContent = message + found;
    get("version-time").textContent = state.checked
      ? "上次检查 " + new Date(state.checked * 1000).toLocaleString("zh-CN", {hour12: false}) : "";
    notes.href = state.notes;
    notes.textContent = version ? "查看更新说明" : "查看发布页";
    download.hidden = !state.download;
    if (state.download) download.href = state.download;
    else download.removeAttribute("href");
    banner.hidden = !version;
    banner.textContent = version ? "朝闻道 " + version + " 已发布 · 查看程序更新 →" : "";
  }

  function schedule(wait) {
    clearTimeout(timer);
    if (started && state.enabled) {
      timer = setTimeout(() => change({action: "due"}), Math.max(60, wait) * 1000);
    }
  }

  async function change(body) {
    if (check.disabled) return;
    clearTimeout(timer);
    box.disabled = check.disabled = true;
    if (body.action) result.textContent = "正在检查 GitHub 正式版…";
    try {
      state = await request("/updates", "POST", body);
      show();
      schedule(state.wait);
    } catch {
      show();
      result.textContent = body.action ? "未能完成检查，请稍后重新打开朝闻道。" : "设置未确认，请刷新页面核对。";
      schedule(6 * 3600);
    } finally {
      box.disabled = check.disabled = false;
    }
  }

  box.onchange = () => change({enabled: box.checked});
  check.onclick = () => change({action: "check"});
  show();
  if (location.hash === "#program-updates") {
    panel.open = true;
    requestAnimationFrame(() => panel.scrollIntoView({block: "center"}));
  }
  return {
    start() {
      if (started) return;
      started = true;
      schedule(state.wait);
    },
  };
}
