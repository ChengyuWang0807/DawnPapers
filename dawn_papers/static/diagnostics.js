// 只生成可预览的本机文本。不复制页面正文、日志、错误消息或整个响应。
const diagnosticEl = id => document.getElementById(id);
const preview = diagnosticEl("diagnostic"), summary = diagnosticEl("diagnostic-text");
const copyButton = diagnosticEl("diagnostic-copy"), copyNote = diagnosticEl("diagnostic-result");
const versionNumber = value => typeof value === "string" && /^\d{1,9}\.\d{1,9}\.\d{1,9}$/.test(value);
let program = "版本未知", showing, sequenceNumber = 0;

export function setDiagnosticVersion(version) {
  program = versionNumber(version) ? version : "版本未知";
}

const stages = {
  read:"读取计划", build:"生成计划", put:"写入计划", remove:"移除计划", verify:"核验原文",
  library:"检查资料库", collect:"采集", select:"筛选", write:"写卡", save:"保存", export:"离线导出",
  interrupted:"任务中断", checking:"检查版本和安装条件", downloading:"下载安装包",
  verifying:"校验安装包", restarting:"切换版本及重启",
};
const known = (table, key) => typeof key === "string" && Object.hasOwn(table, key) ? table[key] : "";
const integer = n => Number.isSafeInteger(n) && n >= 0;

function diagnosticLines(kind, {error, action, plan, reading, job, updates}) {
  const lines = [];
  if (kind === "schedule") {
    const info = error?.diagnostic ?? plan?.diagnostic ?? {};
    lines.push("定时出刊 · " + (known({install:"开启或同步", remove:"停止", check:"检查状态"}, action) || "检查状态"));
    if (typeof reading === "string" && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(reading)) {
      lines.push("已保存的阅读时间 " + reading + "（北京时间）");
    }
    const result = known({restored:"已核对操作前后的状态", conflict:"计划冲突", out_of_sync:"未同步", error:"操作失败"}, info.result);
    if (result) lines.push(result);
    lines.push("本机计划 " + (info.enabled === true ? "已启用" : info.enabled === false ? "未启用" : "状态待确认"));
    const step = info.stage === "verify" ? "回读计划" : known(stages, info.stage);
    if (step) lines.push("阶段 " + step + (info.timeout === true ? "超时" : ""));
    if (typeof info.windows_code === "string" && /^0x[A-F0-9]{8}$/.test(info.windows_code)) {
      lines.push("Windows 错误码 " + info.windows_code);
    }
  } else if (kind === "task") {
    if (error) lines.push("出刊任务 · " + (action === "submit" ? "提交结果待确认" : "读取状态失败"));
    else {
      const label = job.brief_target ? "重置核验" : job.draft ? "准备预备稿" : job.action === "append" ? "追加" : "出刊";
      lines.push(label + (job.status === "retry_wait" ? " · 等待重试" : " · 未完成"));
      if (typeof job.day === "string" && /^\d{4}-\d{2}-\d{2}$/.test(job.day)) lines.push("期次 " + job.day);
      const step = known(stages, job.failure_stage);
      if (step) lines.push("阶段 " + step);
      if (integer(job.attempt) && job.attempt) lines.push("第 " + job.attempt + " 次尝试");
      if (!job.brief_target && integer(job.saved) && integer(job.target)) lines.push("已保存普通卡 " + job.saved + " / " + job.target);
      if (integer(job.briefs)) lines.push("已保存短讯 " + job.briefs + " 条");
    }
  } else {
    const install = updates.install;
    const result = known({access:"无法访问发布页", limit:"访问频率受限", error:"检查未完成"}, updates.status);
    if (action === "install") {
      const label = install?.stage === "rolled_back" ? "已回退" : install?.stage === "failed" ? "更新失败" : "结果待确认";
      lines.push("更新程序 · " + (error ? "提交未完成" : label));
      const target = error ? updates.available : install?.target;
      if (versionNumber(target)) lines.push("目标版本 " + target);
      const step = !error && known(stages, install?.failure_stage);
      if (step) lines.push("阶段 " + step);
    } else if (action === "preference") lines.push("版本检查设置 · 保存结果待确认");
    else lines.push("检查程序版本 · " + (!error && result || "未完成"));
  }
  if (error) {
    const codes = ["forbidden","unavailable","operation_conflict","field_conflict","invalid_input","not_found"];
    const http = integer(error.status) && error.status >= 400 && error.status <= 599;
    lines.push(http ? "HTTP " + error.status + (codes.includes(error.code) ? " · " + error.code : "") :
      error.name === "TimeoutError" ? "请求超时" : "未收到有效响应");
  }
  return lines.join("\n");
}

function clearPreview() {
  sequenceNumber++;
  summary.value = copyNote.textContent = "";
  showing = null;
  copyButton.disabled = false;
}

// 相同任务的定时回读不打断预览。更换任务或状态后不再提供旧摘要。
export function setDiagnostic(kind, data) {
  const button = diagnosticEl(kind + "-diagnostic");
  const content = data ? diagnosticLines(kind, data) : "";
  const key = data?.job?.job_id;
  if (showing?.button === button && (showing.key !== key || showing.content !== content)) {
    preview.close();
    clearPreview();
  }
  button.hidden = !content;
  button.onclick = !content ? null : () => {
    const moment = new Date().toLocaleString("zh-CN", {timeZone:"Asia/Shanghai", hour12:false});
    showing = {button, content, key};
    summary.value = "朝闻道 " + program + "\n摘要生成于 " + moment + "（北京时间）\n" + content;
    preview.showModal();
  };
}

preview.onclose = () => { if (!preview.open) clearPreview(); };
diagnosticEl("diagnostic-close").onclick = () => preview.close();
copyButton.onclick = async () => {
  const current = ++sequenceNumber;
  copyButton.disabled = true;
  try {
    await navigator.clipboard.writeText(summary.value);
    if (current === sequenceNumber) copyNote.textContent = "已复制到剪贴板。";
  } catch {
    if (current !== sequenceNumber) return;
    summary.focus();
    summary.select();
    copyNote.textContent = "浏览器未能复制，已选中全文。请按 Ctrl+C 或长按复制。";
  } finally {
    if (current === sequenceNumber) copyButton.disabled = false;
  }
};
