import { openReader } from "./reader.js";
import { timeLabel } from "./tasks.js";
import { scheduleEditor } from "./schedule.js";
import { programUpdates } from "./updates.js";
import { setDiagnosticVersion } from "./diagnostics.js";
import { openStatistics } from "./statistics.js";

const byId = id => document.getElementById(id);
const names = {
  directions: "研究方向", research_preference: "我的研究偏好",
  initial_limit: "首批展示数量", append_count: "每次追加数量",
  write_one_by_one: "逐条生成",
  advanced: "自动生成时间", auto_run: "每天自动生成日报", reading_time: "阅读时间", notify: "完成后通知我",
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
const plan = scheduleEditor(request, run, timeLabel, update);
let versions;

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
  // 系统选择器和整库离线保存的耗时无法按普通读取估计。
  if (!["/setup/pick", "/exports"].includes(path)) {
    // 系统计划可能需要多次回查和回退。等待服务返回已确认的状态。
    const slow = path.startsWith("/schedule") || (path === "/updates" && method === "POST");
    options.signal = AbortSignal.timeout(slow ? 90000 : 15000);
  }
  const response = await fetch(path, options);
  if (response.status === 204 && ["/setup/pick", "/setup/open"].includes(path)) return null;
  const result = await response.json();
  if (!response.ok) {
    throw Object.assign(new Error(result.message || "本机服务返回错误。"), {
      status: response.status, code: result.code, diagnostic: result.diagnostic,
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
const values = () => pick?.settings ?? (ready() ? state.settings : state.defaults);

function fill(settings) {
  for (const box of boxes) box.checked = settings.directions.includes(box.value);
  for (const key of ["auto_run", "notify", "write_one_by_one"]) byId(key).checked = settings[key];
  for (const key of ["reading_time", "research_preference", "initial_limit", "append_count"]) {
    byId(key).value = settings[key];
  }
}

function readCount(key) {
  const text = byId(key).value;
  return /^[0-9]+$/.test(text) ? Number(text) : NaN;
}

function read() {
  return {
    directions: boxes.filter(box => box.checked).map(box => box.value),
    research_preference: byId("research_preference").value,
    initial_limit: readCount("initial_limit"),
    append_count: readCount("append_count"),
    write_one_by_one: byId("write_one_by_one").checked,
    auto_run: byId("auto_run").checked,
    reading_time: byId("reading_time").value,
    notify: byId("notify").checked,
  };
}

function changes() {
  const base = values();
  return Object.fromEntries(Object.entries(read()).filter(([key, value]) => {
    if (key === "research_preference") return value !== base[key].replace(/\r\n?/g, "\n");
    if (key !== "directions") return value !== base[key];
    return value.length !== base.directions.length || value.some(item => !base.directions.includes(item));
  }));
}

function installBlock() {
  if (busy || !token) return "请等本机设置操作完成后再更新。";
  if (pick) return "请先完成或取消资料库选择。";
  if (draft || window.onbeforeunload) return "请先保存或取消未提交的设置。";
  return "";
}

function update() {
  byId("open-statistics").hidden = !ready() || !!pick || byId("setup").hidden;
  byId("open-statistics").disabled = busy;
  if (byId("setup").hidden) return versions?.guard();
  const changed = changes();
  const modified = Object.keys(changed).length || "advanced" in plan.changes();
  plan.update(!!draft || !!modified, existing());
  byId("restore").disabled = busy || !!(plan.waiting() && draft && "advanced" in draft.changes);
  window.onbeforeunload = modified || draft ? event => {
    event.preventDefault();
    event.returnValue = true;
  } : null;
  versions?.guard();
  for (const key of ["initial_limit", "append_count"]) {
    const field = byId(key);
    field.setCustomValidity(Number.isNaN(changed[key]) ? `请输入 1 至 ${field.max} 的整数。` : "");
  }
  const count = boxes.filter(box => box.checked).length;
  byId("count").textContent = "已选 " + count + " / " + boxes.length;
  byId("toggle").textContent = count === boxes.length ? "全部关闭" : "全部开启";
  byId("paused").hidden = count !== 0;
  byId("paused").textContent = !pick && ready() && !("directions" in changed)
    ? "日常推荐已暂停，仍可查看历史日报和资料库。"
    : "全部关闭后将暂停日常推荐，仍可查看历史日报和资料库。";
  byId("pick").disabled = !!draft;
  byId("save").disabled = busy || !!draft || (!pick && (!ready() || !modified ||
    (plan.waiting() && "reading_time" in changed)));
}

function showLocation() {
  plan.preview(!!pick);
  byId("path").textContent = pick?.display_path ?? state.display_path ?? "";
  byId("pick").textContent = pick ? "重新选择" : ready() ? "更换资料库" : "选择文件夹";
  byId("open-folder").hidden = !ready();
  byId("open-folder").disabled = !!pick;
  byId("back-to-paper").hidden = !ready() || !!pick;
  byId("back-to-paper").textContent = state.issue_days?.length ? "← 返回日报" : "前往日报 →";
  byId("hint").className = pick ? "pending" : "";
  byId("hint").textContent = pick
    ? (ready() ? "尚未切换。" : "尚未关联。") +
      (existing() ? "可直接修改目标库的设置。" : "保存时将在空文件夹中新建资料库。")
    : ready() ? "当前资料库" : "空文件夹可新建资料库，已有资料库可直接关联。";
  byId("personal").hidden = !ready() && !pick;
  showDraft();
  byId("save").textContent = !ready() ? "保存并使用" : pick ? "保存并切换" : "保存修改";
  byId("cancel").textContent = ready() && pick ? "取消切换" : "取消";
  update();
}

// 冲突时展示服务器最新值。草稿只包含改动，切库后不得直接填回。
function showDraft() {
  byId("review").hidden = !draft;
  byId("draft").replaceChildren();
  if (!draft) return;
  byId("restore").hidden = byId("setup").hidden || draft.epoch !== state.library_epoch ||
    draft.pickId !== pick?.pick_id;
  for (const [key, value] of Object.entries(draft.changes)) {
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = names[key];
    if (key === "advanced") detail.textContent = value
      ? value.evening + " 准备，" + value.morning + " 更新，间隔 " + value.retry_minutes + " 分钟，最多重试 " + value.retries + " 次"
      : "跟随阅读时间";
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
  window.onbeforeunload = null;
  byId("settings-page").hidden = false;
  byId("back-to-paper").hidden = !ready();
  const offline = state.state === "unavailable";
  byId("title").textContent = ready() ? "个人设置" : offline ? "资料库不可用" : "首次设置";
  document.title = byId("title").textContent + " · 朝闻道";
  byId("setup").hidden = offline;
  byId("refresh").hidden = !offline;
  byId("advanced").open = false;
  if (offline) {
    pending = null;
    showDraft();
    notice(state.message, "error");
  } else {
    fill(values());
    plan.reset(ready() ? state.library_epoch : null);
    showLocation();
    notice(message, kind);
  }
}

function failClosed(message, forbidden = false) {
  byId("settings-page").hidden = false;
  byId("back-to-paper").hidden = true;
  byId("open-statistics").hidden = true;
  byId("setup").hidden = true;
  byId("refresh").hidden = forbidden;
  pick = pending = token = null;
  showDraft();
  notice(message, "error");
}

async function reload(message, kind, startup = false) {
  try {
    const result = await request("/bootstrap");
    setDiagnosticVersion(result.updates?.current);
    if (result.updates) versions ??= programUpdates(request, result.updates, installBlock);
    if (result.state === "ready") versions?.start();
    if (startup && result.state === "ready" && new URLSearchParams(location.search).get("settings") !== "1") {
      byId("settings-page").hidden = true;
      await openReader(result.issue_days ?? [], topics, request, result.library_epoch, result.settings, result.prepared_day, result.display_path);
    } else {
      render(result, message, kind);
    }
  } catch (error) {
    const forbidden = error.status === 403;
    failClosed(forbidden ? "会话已失效，请重新打开本机页面。" :
      "未能读取设置。请确认本机服务正在运行，再重新读取。", forbidden);
  }
}

async function run(progress, action) {
  if (busy) return;
  busy = true;
  byId("open-statistics").disabled = true;
  byId("statistics")?.close();
  versions?.guard();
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

// 只有确认选择才切库。取消预览时恢复最初的输入。
function cancelPreview() {
  const { form, advanced, baseline } = pick.before;
  // 超时回读可能已取得另一页的新版本。旧输入必须和旧修订号一起恢复。
  state = baseline;
  pick = pending = draft = null;
  fill(form);
  byId("advanced").open = advanced;
  showLocation();
}

async function recover(error, fields) {
  if (pick && ["pick_invalid", "field_conflict"].includes(error.code)) {
    cancelPreview();
    notice(error.message + " 请重新选择目标资料库。", "error");
    return;
  }
  if (error.status === 422) {
    pending = null;
    notice(error.message, "error");
    return;
  }

  if (Object.keys(fields).length) {
    draft = { epoch: state.library_epoch, pickId: pick?.pick_id, changes: fields };
  }
  if (error.status === 403 || (error.status === 503 && !pick)) {
    const forbidden = error.status === 403;
    failClosed(forbidden ? "会话已失效，请重新打开本机页面。" :
      error.message, forbidden);
    return;
  }

  const previous = pick;
  if (error.status === 409) pending = null;
  await reload((error.status ? error.message : "未收到操作结果。") + " 已重新读取，请核对当前状态。", "error");
  // 同一会话、同一原库才保留手动重试机会。回读本身不能证明写入成功。
  if (!pending) return;
  if (pending.body.library_epoch !== state.library_epoch) {
    pending = null;
  } else if (previous) {
    pick = previous;
    fill(pick.settings);
    showLocation();
    notice((error.message || "未收到操作结果。") + " 尚未切换，请核对目标设置后重试或重新选择。", "error");
  }
}

async function choose() {
  const modified = Object.keys(changes()).length || "advanced" in plan.changes();
  if (modified && (pick || ready()) && !window.confirm(pick
    ? "选择其他资料库会替换尚未保存的设置。取消选择仍会保留输入。继续吗？"
    : "本库有未保存的修改。切换成功后会丢弃，取消切换可恢复。继续吗？")) return;
  pending = null;
  const form = { ...read(), initial_limit: byId("initial_limit").value, append_count: byId("append_count").value };
  const before = pick?.before ?? { form, advanced: byId("advanced").open, baseline: state };
  try {
    byId("hint").textContent = "正在等待选择，请先完成或取消已打开的选择窗口。";
    const result = await request("/setup/pick", "POST", { library_epoch: state.library_epoch });
    showLocation();
    if (!result) return notice("已取消选择。");
    if (result.result === "current") return notice("已在使用这个资料库。");
    if (result.result === "blocked") {
      byId("hint").className = "error";
      byId("hint").textContent = result.message;
      return;
    }
    const settings = result.settings ?? (result.result === "empty" ? state.defaults : null);
    if (!["empty", "existing"].includes(result.result) || !result.pick_id || !settings) {
      throw new Error("无效的目录预览。");
    }
    // 首次新建时沿用已填写的内容。切库时只显示目标库的值。
    const keep = !ready() && !existing() && result.result === "empty";
    if (!keep) {
      fill(settings);
      byId("advanced").open = false;
    }
    pick = { ...result, settings, before };
    showLocation();
  } catch (error) {
    showLocation();
    if (error.code === "picker_busy") return notice("已有选择窗口，请先完成或取消选择。", "error");
    if (!error.status) return notice("未能选择资料库，请重试。", "error");
    await recover(error, changes());
  }
}

async function openFolder() {
  if (!ready() || pick) return;
  try {
    await request("/setup/open", "POST", { library_epoch: state.library_epoch });
    notice("已打开当前资料库文件夹。");
  } catch (error) {
    if ([403, 409].includes(error.status)) await recover(error, changes());
    else notice(error.status ? error.message : "未能打开文件夹，请重试。", "error");
  }
}

async function save() {
  const fields = changes();
  const body = { library_epoch: state.library_epoch };
  const path = pick ? "/setup/confirm" : "/settings";
  if (pick) {
    body.pick_id = pick.pick_id;
    if (!existing()) body.settings = read();
    else if (Object.keys(fields).length) body.changes = fields;
  } else {
    Object.assign(body, plan.changes());
    body.changes = fields;
    body.field_revisions = Object.fromEntries(
      Object.keys(fields).map(key => [key, state.field_revisions[key]])
    );
  }
  const signature = JSON.stringify([path, body]);
  if (signature !== pending?.signature) {
    body.operation_id = crypto.randomUUID();
    pending = { signature, path, body };
  }
  try {
    const result = await request(path, pick ? "POST" : "PATCH", pending.body);
    if (result?.state !== "ready") throw new Error("未确认保存结果。");
    const first = !ready();
    const message = first ? "设置已保存。" + (result.issue_days.length ? "可以开始阅读了。" :
      result.settings.directions.length ? "可以生成第一期了。" : "研究方向已全部关闭，可在日报中指定主题。") :
      pick ? "已保存并切换资料库。" : "设置已保存。";
    render(result, message, "success");
    versions?.start();
    if (first) byId("back-to-paper").textContent = "前往日报 →";
    pending = draft = null;
    showDraft();
  } catch (error) {
    await recover(error, "advanced" in body ? { ...fields, advanced:body.advanced } : fields);
  }
}

function edited() {
  notice();
  update();
}
byId("setup").addEventListener("input", edited);
// 数量填错后即使收起了高级设置，保存时也要让浏览器能定位到输入框。
byId("advanced").addEventListener("invalid", () => { byId("advanced").open = true; }, true);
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
  if ("advanced" in draft.changes) plan.fill(draft.changes.advanced, byId("reading_time").value);
  draft = null;
  showDraft();
  edited();
};
byId("cancel").onclick = () => {
  if (pick) {
    cancelPreview();
    notice(ready() ? "已取消切换，保留原输入。" : "已取消设置，未写入资料库。");
    return;
  }
  draft = pending = null;
  render(state, ready() ? "已取消修改。" : "已取消设置，未写入资料库。");
};
byId("pick").onclick = () => run("请在系统窗口中选择文件夹…", choose);
byId("open-folder").onclick = () => run("正在打开文件夹…", openFolder);
byId("open-statistics").onclick = () => {
  if (ready() && !pick && !busy && !byId("setup").inert) openStatistics(request, state.library_epoch);
};
byId("setup").onsubmit = event => {
  event.preventDefault();
  update();
  if (!byId("save").disabled && event.currentTarget.reportValidity()) run("正在保存…", save);
};
const start = () => run("正在读取…", () => reload(undefined, undefined, !draft));
byId("refresh").onclick = start;
start();
