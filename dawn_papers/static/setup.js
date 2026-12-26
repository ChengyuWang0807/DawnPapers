const byId = id => document.getElementById(id);
const names = {
  directions: "研究方向", research_preference: "我的研究偏好",
  initial_limit: "首批展示数量", append_count: "每次追加数量", issue_limit: "每期普通卡片上限",
  auto_run: "每天自动生成日报", reading_time: "阅读时间", notify: "完成后通知我",
};
const topics = ["模型架构", "模型训练", "模型推理", "AI Infra", "Agent", "上下文工程", "多模态", "具身智能", "AI 产品"];
const boxes = topics.map(topic => {
  const box = document.createElement("input");
  box.type = "checkbox";
  box.value = topic;
  const label = document.createElement("label");
  label.append(box, topic);
  byId("directions").append(label);
  return box;
});

let state, token, pick, draft, pending;
let busy = false;

function notice(text = "", kind = "") {
  const area = byId("notice");
  area.textContent = text;
  area.className = kind;
  area.hidden = !text;
  if (text) area.focus();
}

async function request(path, method = "GET", data) {
  const options = { method, mode: "same-origin", cache: "no-store", redirect: "error" };
  if (data) {
    options.headers = { "Content-Type": "application/json", "X-Session-Token": token };
    options.body = JSON.stringify(data);
  }
  // 原生选择器由用户关闭，不能套用普通请求的短超时。
  if (path !== "/setup/pick") options.signal = AbortSignal.timeout(15000);
  const response = await fetch(path, options);
  if (response.status === 204 && path === "/setup/pick") return null;
  const result = await response.json();
  if (!response.ok) {
    throw Object.assign(new Error(result.message || "本机服务返回错误。"), {
      status: response.status, code: result.code,
    });
  }
  if (path === "/bootstrap") {
    const next = response.headers.get("X-Session-Token");
    if (!next) throw new Error("缺少会话令牌，请重新打开本机页面。");
    if (token !== next) pending = null;
    token = next;
  }
  return result;
}

const ready = () => state?.state === "ready";
const existing = () => pick?.result === "existing";
const values = () => ready() ? state.settings : state.defaults;
const canEditLimit = () => ready() && Number.isSafeInteger(state.field_revisions.issue_limit);
const limitText = value => value == null ? "不限" : value + " 条";

function fill(settings) {
  for (const box of boxes) box.checked = settings.directions.includes(box.value);
  for (const key of ["auto_run", "notify"]) byId(key).checked = settings[key];
  for (const key of ["reading_time", "research_preference", "initial_limit", "append_count"]) {
    byId(key).value = settings[key];
  }
  byId("issue_limit").value = settings.issue_limit ?? "";
}

function readCount(key) {
  const text = byId(key).value;
  if (key === "issue_limit" && text === "") return null;
  // 先检查原文，避免小数转换后被舍入为合法整数。
  if (!/^[0-9]+$/.test(text)) return NaN;
  const value = Number(text);
  return Number.isSafeInteger(value) && value > 0 ? value : NaN;
}

function read() {
  return {
    directions: boxes.filter(box => box.checked).map(box => box.value),
    research_preference: byId("research_preference").value,
    initial_limit: readCount("initial_limit"),
    append_count: readCount("append_count"),
    ...(canEditLimit() ? { issue_limit: readCount("issue_limit") } : {}),
    auto_run: byId("auto_run").checked,
    reading_time: byId("reading_time").value,
    notify: byId("notify").checked,
  };
}

function changes() {
  const base = values();
  return Object.fromEntries(Object.entries(read()).filter(([key, value]) => {
    if (key === "research_preference") return value !== base[key].replace(/\r\n?/g, "\n");
    if (key === "issue_limit") return value !== (base[key] ?? null);
    if (key !== "directions") return value !== base[key];
    return value.length !== base.directions.length || value.some(item => !base.directions.includes(item));
  }));
}

function update() {
  if (byId("setup").hidden) return;
  const changed = changes();
  for (const key of ["initial_limit", "append_count"]) {
    byId(key).setCustomValidity(Number.isNaN(changed[key]) ? "请输入 1 至 15 的整数。" : "");
  }
  byId("issue_limit").setCustomValidity(Number.isNaN(changed.issue_limit)
    ? "请输入 1 至 9007199254740991 的整数，或留空表示不限。" : "");
  const count = boxes.filter(box => box.checked).length;
  byId("count").textContent = "已选 " + count + " / " + boxes.length;
  byId("toggle").textContent = count === boxes.length ? "全部关闭" : "全部开启";
  byId("paused").hidden = count !== 0;
  byId("paused").textContent = existing() || (ready() && !("directions" in changed))
    ? "日常推荐已暂停，仍可查看历史日报和资料库。"
    : "全部关闭后将暂停日常推荐，仍可查看历史日报和资料库。";
  byId("save").disabled = busy || !!draft || (ready() ? !Object.keys(changed).length : !pick?.pick_id);
}

function showLocation() {
  byId("path").textContent = ready() ? state.display_path : pick?.display_path ?? "";
  byId("pick").hidden = ready();
  byId("pick").textContent = pick ? "重新选择" : "选择文件夹";
  byId("hint").className = pick?.result === "blocked" ? "error" : "";
  byId("hint").textContent = ready() ? "当前资料库" : {
    empty: "空文件夹，确认后将在这里新建资料库。",
    existing: "已找到资料库。下方为原设置的只读预览，关联后可修改。",
    blocked: pick?.message,
  }[pick?.result] ?? "空文件夹可新建资料库，已有资料库可直接关联。";
  byId("personal").hidden = !ready() && !existing();
  byId("limit-row").hidden = !canEditLimit();
  byId("limit-preview").hidden = !existing();
  byId("limit-preview").textContent = existing()
    ? "每期普通卡片上限　" + limitText(pick.settings.issue_limit) + "，AI 产品短讯另计。" : "";
  byId("options").disabled = existing();
  byId("toggle").hidden = existing();
  showDraft();
  byId("save").textContent = ready() ? "保存修改" : existing() ? "关联并使用" : "保存并使用";
  update();
}

// 冲突时展示服务器最新值。草稿只包含改动，切库后不得直接填回。
function showDraft() {
  byId("review").hidden = !draft;
  byId("draft").replaceChildren();
  if (!draft) return;
  byId("restore").hidden = byId("setup").hidden || existing() || draft.epoch !== state.library_epoch;
  for (const [key, value] of Object.entries(draft.changes)) {
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = names[key];
    if (key === "issue_limit") detail.textContent = limitText(value);
    else if (Array.isArray(value)) detail.textContent = value.join("、") || "全部关闭";
    else if (typeof value === "boolean") detail.textContent = value ? "开启" : "关闭";
    else detail.textContent = value === "" ? "清空" : value;
    byId("draft").append(term, detail);
  }
}

function render(result, message, kind) {
  if (!result?.library_epoch || !["unconfigured", "ready", "unavailable"].includes(result.state)) {
    throw new Error("无法识别本机设置状态。");
  }
  if (result.state === "ready" && (!result.settings || !result.field_revisions || !result.display_path)) {
    throw new Error("资料库信息不完整。");
  }
  state = result;
  pick = null;
  const offline = state.state === "unavailable";
  byId("title").textContent = ready() ? "个人设置" : offline ? "资料库不可用" : "首次设置";
  document.title = byId("title").textContent + " · 朝闻道";
  byId("setup").hidden = offline;
  byId("refresh").hidden = !offline;
  byId("advanced").open = false;
  if (offline) {
    pending = null;
    showDraft();
    notice(state.message + " 请恢复原资料库连接后重新读取。", "error");
  } else {
    fill(values());
    showLocation();
    notice(message, kind);
  }
}

function failClosed(message, forbidden = false) {
  byId("setup").hidden = true;
  byId("refresh").hidden = forbidden;
  pick = pending = token = null;
  showDraft();
  notice(message, "error");
}

async function reload(message, kind) {
  try {
    render(await request("/bootstrap"), message, kind);
  } catch (error) {
    const forbidden = error.status === 403;
    failClosed(forbidden ? "会话已失效，请重新打开本机页面。" :
      "未能读取设置。请确认本机服务正在运行，再重新读取。", forbidden);
  }
}

async function run(progress, action) {
  if (busy) return;
  busy = true;
  byId("discard").disabled = byId("restore").disabled = true;
  byId("controls").disabled = byId("refresh").disabled = true;
  byId("progress").textContent = progress;
  notice();
  try {
    await action();
  } finally {
    busy = false;
    byId("discard").disabled = byId("restore").disabled = false;
    byId("controls").disabled = byId("refresh").disabled = false;
    byId("progress").textContent = "";
    update();
  }
}

async function recover(error, fields) {
  if (error.code === "pick_invalid") {
    if (existing()) fill(values());
    pick = pending = null;
    showLocation();
    notice(error.message, "error");
    return;
  }
  if (error.status === 422) {
    pending = null;
    notice(error.message, "error");
    return;
  }

  if (Object.keys(fields).length) draft = { epoch: state.library_epoch, changes: fields };
  if (error.status === 403 || error.status === 503) {
    const forbidden = error.status === 403;
    failClosed(forbidden ? "会话已失效，请重新打开本机页面。" :
      error.message + " 恢复连接后请重新读取。", forbidden);
    return;
  }

  const previous = pick;
  if (error.status === 409) pending = null;
  await reload((error.status ? error.message : "未收到操作结果。") + " 已重新读取，请核对当前状态。", "error");
  // 同一会话、同一库才保留重试机会。回读本身不能证明写入成功。
  if (!pending) return;
  if (pending.body.library_epoch !== state.library_epoch || ready() !== (pending.path === "/settings")) {
    pending = null;
  } else if (previous) {
    pick = previous;
    if (existing()) fill(pick.settings);
    showLocation();
  }
}

async function choose() {
  pending = null;
  if (existing()) fill(values());
  pick = null;
  showLocation();
  const fields = changes();
  try {
    const result = await request("/setup/pick", "POST", { library_epoch: state.library_epoch });
    if (!result) {
      notice("已取消选择，请重新选择文件夹后再保存。");
      return;
    }
    if (result.result === "blocked") {
      pick = { result: "blocked", message: result.message, display_path: result.display_path };
    } else if (["empty", "existing"].includes(result.result) && result.pick_id) {
      if (result.result === "existing") fill(result.settings);
      pick = result;
    } else {
      throw new Error("无效的目录预览。");
    }
    showLocation();
  } catch (error) {
    await recover(error, fields);
  }
}

async function save() {
  const fields = existing() ? {} : changes();
  const body = { library_epoch: state.library_epoch };
  const path = ready() ? "/settings" : "/setup/confirm";
  if (ready()) {
    body.changes = fields;
    body.field_revisions = Object.fromEntries(
      Object.keys(fields).map(key => [key, state.field_revisions[key]])
    );
  } else {
    body.pick_id = pick.pick_id;
    if (!existing()) body.settings = read();
  }
  const signature = JSON.stringify([path, body]);
  if (signature !== pending?.signature) {
    body.operation_id = crypto.randomUUID();
    pending = { signature, path, body };
  }
  try {
    const result = await request(path, ready() ? "PATCH" : "POST", pending.body);
    if (result?.state !== "ready") throw new Error("未确认保存结果。");
    const message = existing() ? "已关联资料库，原设置已保留。" : "设置已保存。";
    render(result, message, "success");
    pending = draft = null;
    showDraft();
  } catch (error) {
    await recover(error, fields);
  }
}

function edited() {
  notice();
  update();
}
byId("setup").addEventListener("input", edited);
byId("toggle").onclick = () => {
  const enable = boxes.some(box => !box.checked);
  for (const box of boxes) box.checked = enable;
  edited();
};
byId("discard").onclick = () => {
  draft = null;
  showDraft();
  update();
};
byId("restore").onclick = () => {
  fill({ ...read(), ...draft.changes });
  draft = null;
  showDraft();
  edited();
};
byId("cancel").onclick = () => {
  draft = pending = null;
  render(state, ready() ? "已取消修改。" : "已取消设置，未写入资料库。");
};
byId("pick").onclick = () => run("请在系统窗口中选择文件夹…", choose);
byId("setup").onsubmit = event => {
  event.preventDefault();
  update();
  if (!byId("save").disabled && event.currentTarget.reportValidity()) run("正在保存…", save);
};
byId("refresh").onclick = () => run("正在读取…", reload);
run("正在读取…", reload);
