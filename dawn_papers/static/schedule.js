// 本机计划和库级时间通过独立接口保存。注册或取消必须由读者明确点击。
export function scheduleEditor(request, run, timeLabel) {
  const $ = id => document.getElementById(id);
  const panel = $("schedule-panel"), note = $("schedule-note"), hint = $("schedule-hint");
  const custom = $("custom-plan"), fields = $("plan-fields"), message = $("plan-message");
  const install = $("install-plan"), remove = $("remove-plan"), save = $("save-plan");
  const defaults = {evening:"21:30", morning:"07:30", retry_minutes:15, retries:2};
  let epoch, plan, dirty;

  function reset(current) {
    epoch = current;
    plan = null;
    panel.hidden = !epoch;
    panel.open = $("plan-advanced").open = false;
    $("schedule-controls").hidden = true;
    fields.replaceChildren();
    note.textContent = message.textContent = "";
  }

  function changed() {
    if (custom.checked !== !!plan.advanced) return true;
    return custom.checked && Object.keys(defaults).some(k => $(k).value !== String(plan.advanced[k]));
  }

  function update(unsaved = dirty) {
    dirty = unsaved;
    if (!plan) return;
    fields.hidden = fields.disabled = !custom.checked;
    const edited = changed();
    install.textContent = plan.enabled ? "更新 Windows 计划" : "启用 Windows 计划";
    const paused = !$("auto_run").checked || !document.querySelector("#directions :checked");
    install.disabled = !plan.official || paused || edited || dirty;
    remove.disabled = !plan.official || !plan.enabled;
    save.disabled = !edited;
    hint.textContent = !plan.official ? "测试环境不允许启用、更新或取消 Windows 计划。" :
      paused ? "启用或更新计划前，请开启自动运行、至少选择一个方向并保存设置。" :
      dirty || edited ? "请先分别保存修改的偏好或高级时间，再更新系统计划。" :
      "仅按当前库已保存的设置注册。取消计划不会删除日报或偏好。";
  }

  function show(result, action) {
    if (typeof result?.official !== "boolean" || typeof result.enabled !== "boolean" ||
        typeof result.synced !== "boolean" || !result.status) throw Error();
    plan = result;
    const labels = [plan.status];
    if (plan.enabled && !plan.synced) labels.push("与本库设置未同步");
    if (plan.next_run) labels.push("下次运行 " + timeLabel(plan.next_run) + "（北京时间）");
    note.textContent = labels.join(" · ");
    note.className = plan.enabled && !plan.synced ? "error" : "";
    $("schedule-controls").hidden = false;
    if (!fields.children.length) fields.append($("plan-inputs").content.cloneNode(true));
    custom.checked = !!plan.advanced;
    for (const [key, value] of Object.entries(plan.advanced ?? defaults)) {
      if (Object.hasOwn(defaults, key)) $(key).value = value;
    }
    message.textContent = action === "save" ? "已保存到当前库，未改动 Windows 计划。" : "";
    update();
  }

  function send(action, advanced) {
    if (!epoch || (action && !plan) || (["install","remove"].includes(action) && !plan.official)) return;
    const current = epoch;
    return run(action ? "正在提交计划操作…" : "正在读取本机计划…", async () => {
      note.textContent = action ? "正在确认结果…" : "正在读取…";
      message.textContent = "";
      try {
        const result = action
          ? await request("/schedule", "POST", {library_epoch:current, action, advanced})
          : await request("/schedule?epoch=" + encodeURIComponent(current));
        if (epoch === current) show(result, action);
      } catch (error) {
        if (epoch !== current) return;
        note.className = "error";
        note.textContent = error.status ? error.message : "未确认计划状态，请重新读取后再操作。";
        if (error.status === 422 && action === "save") {
          message.textContent = error.message;
          return;
        }
        plan = null;
        $("schedule-controls").hidden = true;
      }
    });
  }

  panel.ontoggle = () => { if (panel.open && !plan) send(); };
  $("schedule-check").onclick = () => send();
  panel.oninput = () => { message.textContent = ""; update(); };
  install.onclick = () => send("install");
  remove.onclick = () => send("remove");
  $("plan-editor").onsubmit = event => { event.preventDefault(); save.click(); };
  save.onclick = () => {
    if (!custom.checked) return send("save", null);
    if (!$("plan-editor").reportValidity()) return;
    const advanced = {evening:$("evening").value, morning:$("morning").value};
    for (const key of ["retry_minutes", "retries"]) {
      const text = $(key).value;
      if (!/^[0-9]+$/.test(text) || !Number.isSafeInteger(Number(text))) {
        message.textContent = "重试间隔和次数请填写整数。";
        $(key).focus();
        return;
      }
      advanced[key] = Number(text);
    }
    send("save", advanced);
  };
  return {reset, update};
}
