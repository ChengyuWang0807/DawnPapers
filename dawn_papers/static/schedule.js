import { setDiagnostic } from "./diagnostics.js";

// 本库偏好随设置一起保存。只有明确点击本机开启、同步或停止才更改系统任务。
export function scheduleEditor(request, run, timeLabel, refresh) {
  const $ = id => document.getElementById(id);
  const status = $("schedule-note"), hint = $("schedule-hint"), panel = $("schedule-panel");
  const custom = $("custom-plan"), fields = $("plan-fields"), time = $("reading_time");
  const install = $("install-plan"), remove = $("remove-plan"), check = $("schedule-check");
  let epoch, plan, active, failed = "", revision = 0, baseline;
  const minutes = text => Number(text.slice(0, 2)) * 60 + Number(text.slice(3));
  const clock = n => new Date(n * 60000).toISOString().slice(11, 16);
  const number = id => /^\d+$/.test($(id).value) ? Number($(id).value) : NaN;

  function fill(value, reading = baseline) {
    custom.checked = !!value;
    $("evening").value = value?.evening ?? "21:30";
    $("lead").value = value ? minutes(reading) - minutes(value.morning) : 60;
    $("retry_minutes").value = value?.retry_minutes ?? 15;
    $("retries").value = value?.retries ?? 2;
  }

  function value() {
    if (!active || !plan || !custom.checked) return null;
    const lead = number("lead");
    return {evening:$("evening").value, morning:time.value && lead > 0 && lead < 1440
      ? clock(minutes(time.value) - lead) : "", retry_minutes:number("retry_minutes"), retries:number("retries")};
  }

  function changes() {
    if (!active || !plan) return {};
    const advanced = value(), saved = plan.advanced;
    const same = advanced && saved ? Object.keys(advanced).every(k => advanced[k] === saved[k]) : advanced === saved;
    return same ? {} : {advanced, expected_advanced:saved};
  }

  function update(dirty, existing) {
    const on = $("auto_run").checked, hasTopics = !!document.querySelector("#directions :checked");
    const customTime = value();
    fields.disabled = fields.hidden = !customTime;
    const target = minutes(time.value);
    const morning = target - (customTime ? number("lead") : 60);
    const evening = target - 660;
    const valid = time.value && Number.isInteger(morning) && morning >= -1440 && morning < target;
    const issue = customTime && (!valid || morning < 0 || morning >= 720)
      ? "自定义更新需在阅读当天 00:00～11:59 且早于阅读时间。请调整提前分钟数，或取消自定义使用自动时间。" : "";
    $("lead").setCustomValidity(issue);
    $("plan-message").textContent = issue;
    for (const key of ["retry_minutes", "retries"]) {
      $(key).setCustomValidity(customTime && !Number.isInteger(number(key)) ? "请填写整数。" : "");
    }
    const when = customTime ? "前夜 " + customTime.evening : (evening < 0 ? "前夜 " : "当天 ") + clock(evening);
    const preview = valid ? when + " 准备，" + (morning < 0 ? "前夜 " : "当天 ") + clock(morning) + " 更新。" : "";
    $("schedule-intent").textContent = !on || !hasTopics ? "暂停自动生成，仍可手动生成。" :
      existing ? "保存后可查看该库的准备和更新时间，以及本机是否已开启自动生成。" :
      !active ? preview + "保存后可查看本机自动生成状态。" :
      !plan ? "仅对当前资料库生效。" : issue || !valid ? "请检查阅读时间和高级设置。" :
      preview + "仅运行当前资料库。";
    if (!active) return;
    const paused = !on || !hasTopics;
    panel.hidden = !plan;
    if (issue) panel.open = true;
    check.hidden = !failed;
    check.disabled = !!failed && dirty && !!plan;
    install.hidden = install.disabled = !plan?.official || paused || dirty || !!failed || plan.synced;
    $("schedule-scope").hidden = !plan?.official || !plan.enabled || !!failed;
    remove.disabled = $("schedule-scope").hidden || dirty;
    install.textContent = plan?.enabled ? "同步到本机" : "在本机开启";
    status.className = failed || plan?.enabled && !plan.synced && !paused ? "error" : "";
    status.textContent = failed || (!plan ? "正在检查本机状态…" :
      !plan.official ? "体验环境不会自动生成。" :
      !plan.enabled ? "本机尚未开启自动生成。" :
      dirty ? "修改尚未保存，当前安排不变。" :
      paused ? "当前资料库已暂停。" :
      !plan.synced ? "已保存，新的时间尚未在本机生效。" :
      plan.next_run ? "已开启 · 下次运行 " + timeLabel(plan.next_run) + "（北京时间）" : "已开启自动生成。");
    hint.textContent = plan?.official && !failed && !paused &&
      (!plan.enabled || !plan.synced) ? dirty ? "保存修改后，可在这里" +
      (plan.enabled ? "同步时间。" : "开启自动生成。") : "自动生成需要联网，会使用 Codex 额度。" : "";
    hint.hidden = !hint.textContent;
  }

  async function send(action) {
    const current = epoch, id = ++revision;
    setDiagnostic("schedule", null);
    try {
      const result = action
        ? await request("/schedule", "POST", {library_epoch:current, action})
        : await request("/schedule?epoch=" + encodeURIComponent(current));
      if (epoch !== current || revision !== id) return;
      if (typeof result?.official !== "boolean" || typeof result.enabled !== "boolean" ||
          typeof result.synced !== "boolean") throw Error();
      plan = result;
      failed = result.available === false ? result.status || "暂时无法确认自动生成状态。" : "";
      if (failed) setDiagnostic("schedule", {plan, action, reading:baseline});
      fill(result.advanced);
    } catch (error) {
      if (epoch !== current || revision !== id) return;
      failed = error.status ? error.message : action
        ? "尚未确认操作结果，请重新检查本机状态。"
        : "暂时无法确认自动生成状态，请重新检查。";
      if (error.code !== "stale_library") setDiagnostic("schedule", {action, error, reading:baseline});
    }
  }

  function reset(current) {
    baseline = time.value;
    epoch = current;
    active = !!epoch;
    plan = null;
    failed = "";
    setDiagnostic("schedule", null);
    panel.open = false;
    $("schedule-controls").hidden = !active;
    if (!active) return;
    send().finally(refresh);
  }

  function perform(action) {
    if (!active || (action && !plan?.official)) return;
    return run("正在核对本机状态…", () => send(action));
  }

  $("schedule-help").onclick = event => {
    const info = $("how-it-works");
    info.hidden = !info.hidden;
    event.currentTarget.setAttribute("aria-expanded", String(!info.hidden));
  };
  check.onclick = () => perform();
  install.onclick = () => perform("install");
  remove.onclick = () => {
    if (window.confirm("停止后，这台电脑上的所有资料库都不再自动生成。确定停止吗？")) perform("remove");
  };
  panel.addEventListener("invalid", () => { panel.open = true; }, true);
  return {reset, update, changes, fill,
    waiting: () => active && !plan,
    preview(isPreview) {
      active = !!epoch && !isPreview;
      $("schedule-controls").hidden = !active;
    }
  };
}
