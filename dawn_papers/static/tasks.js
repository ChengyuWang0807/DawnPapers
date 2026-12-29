import { setDiagnostic } from "./diagnostics.js";

// 状态查询不会启动任务。仅按钮操作提交写请求，同次未确认的请求沿用原编号。
const clock = new Intl.DateTimeFormat("zh-CN", {
  timeZone:"Asia/Shanghai", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit",
});

export function timeLabel(value) {
  const date = new Date(value);
  return value && Number.isFinite(date.getTime()) ? clock.format(date) : value;
}

export function coverageLabel(item) {
  const labels = {complete:"已检查", empty:"未发现内容", unchanged:"无变化", partial:"有缺口", failed:"检查失败"};
  return [item.channel || item.source_id, labels[item.status] || "未检查",
    Number.isInteger(item.count) && item.status !== "failed" && item.count + " 条线索",
    item.message].filter(Boolean).join(" · ");
}

export function taskPanel({request, epoch, settings, displayed, sync, view, stale, prepared, readToday, warn, reportCoverage}) {
  const $ = id => document.getElementById(id);
  const scope = "?epoch=" + encodeURIComponent(epoch);
  const panel = $("task"), toggle = $("task-toggle"), meter = $("task-meter");
  const recent = $("task-recent");
  const update = $("check-update"), create = $("generate"), append = $("append");
  const form = $("append-form"), options = $("append-options");
  const count = $("once-count"), topic = $("once-topic");
  const jobPath = job => "/tasks/" + encodeURIComponent(job.job_id);
  const running = () => job?.status === "running";
  const waiting = () => job?.status === "retry_wait";
  const active = () => running() || waiting();
  const eligibleDay = value => value.draft
    ? Date.parse(value.day) - Date.parse(state.today) === 86400000
    : value.day === state.today;
  const retryTime = () => waiting() && job.retryable !== false && job.automatic !== false && Number.isFinite(Date.parse(job.next_retry_at))
    ? job.next_retry_at : null;
  const paused = () => settings.directions?.length === 0;
  const hasDraft = () => state && prepared() === state.today;
  let state, job, timer, busy = false, expired = false, pending, sequence = 0;
  let blocked = false, dismissed = false, compact = false, needsClear = false;
  let switching = false, locating = false;

  function checkTopic() {
    const text = topic.value.trim();
    const privateText = /https?:|www\.|@|账户|账号|帐号|私密|密码|密钥|手机号|邮箱/i.test(text);
    topic.setCustomValidity(text.length > 80 ? "临时主题最多 80 字。" :
      privateText ? "仅填可公开搜索的技术关键词，请移除账号、网址和私密信息。" : "");
  }

  function clearOptions() {
    options.open = false;
    form.reset();
    checkTopic();
  }

  function setState(result) {
    if (state && state.today !== result.today) clearOptions();
    state = result;
  }

  function caption() {
    count.placeholder = settings.append_count;
    const amount = options.open && count.value && count.validity.valid ? count.value : settings.append_count;
    const targeted = paused() || (options.open && topic.value.trim());
    const prefix = targeted && displayed()?.day !== state?.today ? "为今天生成 " : targeted ? "按主题再加 " : "再加 ";
    const term = topic.value.trim().normalize("NFKC").replace(/\s/g, "").replace(/^查一下/, "");
    const reset = /^(?:codex|chatgpt|openai|gpt|gemini|(?:gemini|谷歌)?(?:antigravity|反重力)|claude|claudecode)?的?(?:(?:用量|额度|配额|次数|usage|quota|limit)?(?:重置|reset)|重置(?:额度|配额)|(?:额度|配额)刷新)$/i;
    append.textContent = options.open && reset.test(term)
      ? "核对重置并追加短讯" : prefix + amount + " 条";
  }
  form.oninput = () => { checkTopic(); caption(); };
  options.ontoggle = () => {
    if (!options.open) clearOptions();
    caption();
  };

  function redraw() {
    const daily = displayed();
    const current = state && daily?.day === state.today;
    reportCoverage?.(daily, job, state?.today);
    update.hidden = !state || !daily || (paused() && !hasDraft());
    update.textContent = hasDraft() ? "阅读今日预备稿" :
      current || state?.revision ? "更新今日日报" : "生成今日日报";
    $("daily-cost").hidden = update.hidden || hasDraft();
    update.title = state ? "日报内容 · " + state.today + (state.prepared ? " · 已预备 " + state.prepared + " 条" : "") : "";
    const needsTopic = paused() && !state?.revision && !hasDraft();
    create.hidden = !state || daily !== null || needsTopic;
    create.textContent = state?.revision || hasDraft() ? "读取今日日报" : "生成今日日报";
    $("generate-hint").hidden = !!state?.revision || !!hasDraft();
    append.hidden = form.hidden = !current && !(state && daily !== undefined && needsTopic);
    $("topic-required").hidden = !paused();
    caption();
    for (const el of [update, append, create]) el.disabled = busy || switching || running() || expired || blocked;
    count.disabled = topic.disabled = append.disabled;
    $("task-refresh").hidden = expired || !blocked;
    $("task-refresh").disabled = busy;
    recent.hidden = expired || blocked || !dismissed || !job;
    panel.hidden = expired || dismissed || !(job || busy || blocked);
    if (!blocked || expired || dismissed) {
      const failed = !panel.hidden && !busy && (job?.status === "failed" || waiting());
      setDiagnostic("task", failed ? {job} : null);
    }
    toggle.setAttribute("aria-expanded", String(!compact));
    $("task-body").hidden = compact;
    if (panel.hidden) return;
    const kind = job?.brief_target ? "重置核验" : job?.action === "append" ? "追加" : "出刊";
    const status = {running:"进行中", done:"已完成", failed:"失败", cancelled:"已停止", retry_wait:"等待重试"};
    const stopped = ["retry_wait","failed","cancelled"].includes(job?.status);
    const retry = stopped && job.retryable !== false && eligibleDay(job);
    toggle.textContent = (job ? kind + " · " + status[job.status] : "出刊任务") +
      (compact ? retry ? "　展开重试" : "　展开" : "　收起");
    $("task-stage").textContent = busy ? "正在确认操作…" : [job?.day, job?.stage].filter(Boolean).join(" · ");
    const counts = [];
    if (Number.isInteger(job?.found)) counts.push("线索 " + job.found + " 条");
    const measured = job?.total > 0 && Number.isInteger(job.checked) && job.checked >= 0 && job.checked <= job.total;
    if (measured) counts.push("已检查 " + job.checked + " 条原文");
    // 进度只表示本次已经保存的普通卡。短讯不计入首批目标。
    const tracked = !job?.brief_target && job?.target > 0 && Number.isInteger(job.saved);
    meter.hidden = !running() || !tracked;
    if (tracked) {
      meter.max = job.target;
      meter.value = job.saved;
      counts.unshift((job.action === "append" ? "已追加 " : "已保存 ") + job.saved + " / " + job.target + " 条");
    }
    if (job?.briefs) counts.push("短讯 " + job.briefs + " 条");
    if (Number.isInteger(job?.pdf_count)) counts.push("PDF " + job.pdf_count + " 份");
    const end = job?.failure_stage === "interrupted" ? NaN : (running() ? Date.now() : Date.parse(job?.updated_at));
    const seconds = Math.floor((end - Date.parse(job?.attempt_started_at || job?.started_at)) / 1000);
    if (seconds >= 0) counts.push((job?.attempt_started_at ? "本次重试用时 " : "用时 ") + (seconds >= 60 ? Math.floor(seconds / 60) + " 分 " : "") + seconds % 60 + " 秒");
    $("task-count").textContent = counts.join(" · ");
    const gap = job?.target - job?.saved;
    const detail = [job?.message, job?.reason, ...(job?.warnings ?? [])];
    if (stopped && job.retryable === false) detail.unshift("资料库、设置或日期已变化，或已有更新的任务。旧任务无法重试。");
    if (job?.status === "done" && !job.saved && !job.briefs && !detail.some(Boolean)) {
      detail.push("本次没有新增内容。");
    }
    if (retry && gap > 0) {
      const retryLabel = job.action === "append" ? "按原条件重试追加，" : "重试";
      detail.unshift(retryLabel + "只补本次缺少的 " + gap + " 条普通卡，不改写往期。");
    } else if (job?.action === "append" && gap > 0 && !active()) {
      detail.push("本次还有 " + gap + " 条未追加。");
    }
    const next = retryTime();
    if (next) detail.unshift("自动重试 " + timeLabel(next) + "（北京时间）");
    if (needsClear) detail.push("当前筛选隐藏了新增内容。");
    $("task-info").textContent = [...new Set(detail.filter(Boolean))].join("\n");
    if (!active() && job) {
      const usage = job.usage ?? {};
      const input = usage.input_tokens, output = usage.output_tokens;
      const tokens = [];
      if (Number.isSafeInteger(input) && input >= 0) tokens.push("输入 " + input.toLocaleString("zh-CN"));
      if (Number.isSafeInteger(output) && output >= 0) tokens.push("输出 " + output.toLocaleString("zh-CN"));
      const writes = usage.write_calls;
      if (tokens.length || writes > 0 || usage.calls > 0 || usage.total_tokens > 0) {
        const info = document.createElement("details"), label = document.createElement("summary");
        label.textContent = "模型用量";
        const elapsed = Math.floor((end - Date.parse(job.started_at)) / 1000);
        const attempts = Number.isInteger(job.retries) ? job.retries + 1 : (job.automatic ? 1 : job.attempt);
        const lines = [];
        if (attempts > 1 && elapsed >= 0) {
          lines.push("共 " + attempts + " 次尝试，含等待 " + Math.floor(elapsed / 60) + " 分 " + elapsed % 60 + " 秒。");
        }
        if (Number.isSafeInteger(usage.calls) && usage.calls > 0) {
          lines.push("调用 " + usage.calls + " 次" + (usage.missing_calls ? "，其中 " + usage.missing_calls + " 次用量不完整" : ""));
        }
        if (Number.isSafeInteger(writes) && writes > 0) lines.push("写卡请求 " + writes + " 次（不含筛选）");
        if (tokens.length) lines.push(tokens.join(" · ") + " tokens");
        if (Number.isSafeInteger(usage.total_tokens) && (usage.total_tokens > 0 || usage.select_reported || usage.write_reported)) {
          lines.push("已记录合计 " + usage.total_tokens.toLocaleString("zh-CN") + " Token");
        }
        lines.push("只计已返回的用量，实际消耗以账号为准。");
        info.open = usageOpen;
        info.ontoggle = () => { if (info.isConnected) usageOpen = info.open; };
        info.append(label, lines.join("\n"));
        $("task-info").append(info);
      }
    }
    if (job?.coverage?.length) {
      const list = document.createElement("details");
      const label = document.createElement("summary");
      const channels = new Set(job.coverage.map(item => item.channel || item.source_id));
      label.textContent = "来源进度 · " + channels.size + " 个渠道";
      list.open = expanded;
      list.ontoggle = () => { if (list.isConnected) expanded = list.open; };
      list.append(label, job.coverage.map(coverageLabel).join("\n"));
      $("task-info").append(list);
    }
    $("task-stop").hidden = !active();
    $("task-stop").textContent = waiting() ? "停止等待" : "停止";
    $("task-retry").hidden = !retry;
    $("retry-cost").hidden = !retry || blocked;
    $("task-retry").textContent = waiting() ? "立即重试" : "手动重试";
    $("task-read").hidden = !blocked;
    $("task-view").hidden = job?.draft || !job?.first_new_card_id;
    $("task-view").textContent = needsClear ? "清除筛选并查看" : "查看新增内容 →";
    $("task-close").hidden = active() || busy;
    for (const el of panel.querySelectorAll(".task-actions button")) {
      el.disabled = busy || switching || (locating && el.id === "task-view") ||
        (blocked && !["task-read", "task-close"].includes(el.id));
    }
  }

  let expanded = false, usageOpen = false;
  function disable() {
    expired = true;
    sequence++;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", resume);
    redraw();
  }

  function resume() {
    if (!document.hidden && state && !blocked) read();
  }

  function later() {
    clearTimeout(timer);
    if (expired || blocked) return;
    const now = Date.now();
    const until = Date.parse(retryTime()) - now;
    const check = until > 0 ? Math.min(60000, until + 1000) : 60000;
    const delay = running() ? 2000 : waiting() ? check : document.hidden ? 300000 : 10000;
    // 零点提前回读，日期仍以服务端为准。时钟偏差时沿用常规轮询，避免重复请求。
    const midnight = Date.parse(state.today + "T00:00:00+08:00") + 86400000 - now;
    timer = setTimeout(() => read(running()), midnight > 0 ? Math.min(delay, midnight + 100) : delay);
  }

  function fail(error, action = "read") {
    if (error.code === "stale_library") {
      disable();
      stale(error);
      return;
    }
    blocked = true;
    setDiagnostic("task", {error, action});
    compact = dismissed = false;
    $("task-error").textContent = error.status ? error.message :
      "未收到结果。请确认本机服务仍在运行，重新读取任务状态。";
  }

  function accept(result) {
    if (result?.status === "retry_wait" && !eligibleDay(result)) result = null;
    // 任务对象换了就立即更新小窗，正文同步完成前不让旧按钮操作新任务。
    if (!busy && job && (result?.job_id !== job.job_id || result?.status !== job.status)) switching = true;
    if (result?.job_id !== job?.job_id) {
      expanded = usageOpen = needsClear = dismissed = false;
      compact = !busy && !["running","retry_wait","failed"].includes(result?.status);
    }
    job = result;
    if (dismissed && active()) dismissed = compact = false;
    blocked = false;
    $("task-error").textContent = "";
    if (switching) redraw();
  }

  async function receive(result) {
    if (!result?.job_id || !result.status) throw Error();
    const key = sequence;
    if (result.status === "retry_wait") return refresh(key);
    accept(result);
    if (running()) {
      // 任务进度和入刊是两回事。只在新修订落库后取正文，前夜准备不触发阅读。
      const revision = result.published_revision;
      const daily = displayed();
      const seen = daily?.day === result.day ? daily.revision : state.revision;
      if (!result.draft && result.day === state.today && Number.isInteger(revision) && revision > seen) {
        await sync(result.day, {passive:true, live:true});
        if (!expired && key === sequence) state.revision = revision;
      }
      return;
    }
    const latest = await request("/tasks" + scope);
    if (expired || key !== sequence) return;
    setState(latest);
    if (latest.job) accept(latest.job);
    await sync(result.day, {live:!!result.published_revision});
  }

  async function refresh(key, conflict = false) {
    const result = await request("/tasks" + scope);
    if (expired || key !== sequence) return;
    if (!result.today || !Number.isInteger(result.revision)) throw Error();
    const previous = state;
    setState(result);
    accept(result.job);
    if (state.notice) warn?.(state.notice);
    if (!previous && job?.status === "done") dismissed = true;
    const daily = displayed();
    const behind = daily === null ? state.revision > 0 :
      daily?.day === state.today && daily.revision < state.revision;
    if (conflict || behind || (previous && (previous.today !== state.today ||
        previous.revision !== state.revision || previous.prepared !== state.prepared))) {
      await sync(state.today, {passive:!conflict,
        live:!conflict && !!job?.published_revision && previous?.today === state.today &&
          previous.prepared === state.prepared && behind});
    }
  }

  async function read(poll = false, conflict = false) {
    if (busy || expired) return;
    clearTimeout(timer);
    const key = ++sequence;
    try {
      if (poll) {
        const result = await request(jobPath(job) + scope);
        if (expired || key !== sequence) return;
        if (result.job_id !== job.job_id) throw Error();
        await receive(result);
      } else await refresh(key, conflict);
    } catch (error) {
      if (key !== sequence) return;
      if (poll && [404,409].includes(error.status) && error.code !== "stale_library") return read(false, true);
      fail(error);
    } finally {
      if (key === sequence) { switching = false; redraw(); later(); }
    }
  }

  async function submit(action) {
    if (expired || busy || switching || !state) return;
    const start = action === "append" || action === "generate";
    if (!start && (!job || (action === "retry" && job.retryable === false))) return;
    if (start && (running() || blocked)) return;
    const path = start ? "/tasks" : jobPath(job) + "/" + action;
    const data = {library_epoch:epoch};
    if (start) {
      const daily = displayed();
      data.action = action;
      data.day = state.today;
      data.revision = daily?.day === state.today ? daily.revision : state.revision;
      if (action === "append" && options.open) {
        if (count.value) data.count = Number(count.value);
        if (topic.value.trim()) data.topic = topic.value.trim();
      }
    }
    const signature = JSON.stringify([path, data]);
    if (pending?.signature !== signature) pending = {signature, body:{...data, request_id:crypto.randomUUID()}};
    sequence++;
    clearTimeout(timer);
    busy = true;
    if (start && !waiting()) job = null;
    dismissed = compact = needsClear = false;
    $("task-error").textContent = "";
    redraw();
    try {
      if (!start && waiting()) {
        const selected = job;
        await refresh(sequence);
        if (expired || !waiting() || job.job_id !== selected.job_id || job.attempt !== selected.attempt ||
            (action === "retry" && job.retryable === false)) {
          pending = null;
          return;
        }
      }
      const result = await request(path, "POST", pending.body);
      if (expired) return;
      if (action === "append" && result?.job_id) clearOptions();
      await receive(result);
      pending = null;
    } catch (error) {
      if (expired) return;
      if (error.status) pending = null;
      if (error.status === 409 && error.code !== "stale_library") {
        busy = false;
        await read(false, true);
        if (!expired && !blocked) stale(error);
      } else if (error.status === 422 && action === "append" && data.topic) {
        options.open = true;
        topic.disabled = false;
        topic.setCustomValidity(error.message);
        topic.reportValidity();
      } else fail(error, "submit");
    } finally {
      busy = false;
      redraw();
      later();
    }
  }

  toggle.onclick = () => { compact = !compact; redraw(); };
  recent.onclick = () => {
    dismissed = compact = false;
    redraw();
    toggle.focus({preventScroll:true});
  };
  $("task-close").onclick = () => { dismissed = true; redraw(); };
  $("task-read").onclick = $("task-refresh").onclick = () => read(false, true);
  $("task-stop").onclick = () => submit("cancel");
  $("task-retry").onclick = () => submit("retry");
  $("task-view").onclick = async () => {
    if (busy || switching || locating || expired || !job) return;
    const selected = job;
    locating = true;
    redraw();
    try {
      const visible = await view(selected, needsClear);
      if (selected.job_id !== job?.job_id || expired) return;
      needsClear = !visible;
      compact = visible;
    } catch (error) {
      if (selected.job_id === job?.job_id && !expired) fail(error);
    } finally {
      locating = false;
      redraw();
    }
  };
  update.onclick = () => hasDraft() ? readToday(state.today) : submit("generate");
  create.onclick = () => state.revision || hasDraft() ? readToday(state.today) : submit("generate");
  form.onsubmit = event => {
    event.preventDefault();
    checkTopic();
    if (paused() && (!options.open || !topic.value.trim())) {
      options.open = true;
      topic.setCustomValidity("所有方向已关闭，请填写本次公开技术主题。");
      topic.reportValidity();
      return;
    }
    if (!append.disabled && !append.hidden && form.reportValidity()) submit("append");
  };
  document.addEventListener("visibilitychange", resume);
  read();
  return {redraw, disable};
}
