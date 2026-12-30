const kinds = {initial:"首批", update:"更新", append:"追加", draft:"前夜准备", brief:"短讯核验", generate:"生成"};
const statuses = {done:"完成", failed:"失败", cancelled:"已停止", running:"进行中", retry_wait:"等待重试"};
const usage = {full:"完整", partial:"部分记录", unknown:"未记录", none:"未调用", legacy:"历史记录，完整性未知"};
const stages = {collect:"采集", select:"筛选", verify:"核验", write:"写卡"};
const fields = {
  saved:"普通正文", briefs:"短讯", pdf_count:"PDF", found:"发现线索", checked:"已核验",
  retries:"重试", calls:"调用", write_calls:"写卡请求", input_tokens:"输入 Token", output_tokens:"输出 Token",
  cached_input_tokens:"其中缓存输入", select_tokens:"筛选 Token", write_tokens:"写卡 Token",
};
const known = value => Number.isSafeInteger(value) && value >= 0;
const num = value => known(value) ? value.toLocaleString("zh-CN") : "—";
const complete = row => ["full","none"].includes(row.usage_state) && known(row.total_tokens);
const ended = row => ["done","failed","cancelled"].includes(row.status);
const duration = value => !known(value) ? "—" :
  (value >= 60 ? Math.floor(value / 60) + " 分 " : "") + value % 60 + " 秒";
function stageTime(ms) {
  if (!known(ms)) return "—";
  if (ms < 10000) return num(ms) + " 毫秒";
  const tenths = Math.round(ms / 100);
  return (tenths>=600 ? Math.floor(tenths/600)+" 分 " : "") + (tenths%600)/10 + " 秒";
}
const shiftDate = (day, offset) => new Date(Date.parse(day) + offset * 86400000).toISOString().slice(0,10);

function statNode(tag, text, cls) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}

function sum(rows, key, allowPartial = false) {
  const values = rows.map(row => row[key]).filter(known);
  if (!values.length || (!allowPartial && values.length !== rows.length)) return null;
  return values.reduce((a, b) => a + b, 0);
}

// 先按归属日汇总已结束任务。完整性按期判定，部分上报只进入已记录总数。
function aggregate(day, rows) {
  const closed = rows.filter(ended);
  const totals = {day, tasks:rows.length, closed:closed.length, stage_ms:{}};
  for (const key of Object.keys(statuses)) totals[key] = rows.filter(row => row.status === key).length;
  totals.statusText = Object.entries(statuses).filter(([key]) => totals[key])
    .map(([key,label]) => label + " " + totals[key]).join(" · ");
  totals.total_tokens = sum(closed, "total_tokens", true);
  totals.seconds = sum(closed, "seconds", true);
  totals.timed = closed.length > 0 && closed.every(row => known(row.seconds));
  totals.usage_state = totals.total_tokens == null ? "unknown" :
    closed.every(r => r.usage_state === "none") ? "none" :
    closed.every(complete) ? "full" : "partial";
  for (const key of Object.keys(fields)) totals[key] = sum(closed, key);
  for (const key of Object.keys(stages)) totals.stage_ms[key] = sum(closed.map(r => r.stage_ms ?? {}), key);
  // 部分调用只返回合计，不把差额并入输出，也不重复计入缓存。
  totals.input = totals.output = 0;
  for (const row of closed) {
    const input = row.input_tokens ?? 0, output = row.output_tokens ?? 0;
    if (known(row.total_tokens) && input + output <= row.total_tokens) {
      totals.input += input;
      totals.output += output;
    }
  }
  return totals;
}

function statsOverview(root, total, days) {
  const tokens = days.filter(complete), timed = days.filter(row => row.timed);
  const mean = (rows, key) => rows.length ? Math.round(sum(rows,key) / rows.length) : null;
  const rate = total.closed ? +(100 * total.done / total.closed).toFixed(1) + "%" : "—";
  const summary = [
    ["已记录 Token", num(total.total_tokens), total.closed + " 个已结束任务" +
      (total.closed && !complete(total) ? " · 记录不全" : "")],
    ["平均每期 Token", num(mean(tokens,"total_tokens")), "有效 " + tokens.length + " 期"],
    [total.closed && !total.timed ? "已记录用时" : "累计用时", duration(total.seconds),
      "期均 " + duration(mean(timed,"seconds")) + " · 有效 " + timed.length + " 期"],
    ["任务完成率", rate, total.done + " 完成 · " + total.failed + " 失败 · " + total.cancelled + " 停止"],
  ];
  root.replaceChildren();
  for (const [label, value, help] of summary) {
    const item = statNode("div");
    item.append(statNode("b",label),statNode("strong",value),statNode("small",help));
    root.append(item);
  }
}

function statsChart(chart, legend, days, from, to, metric) {
  const tokens = metric === "total_tokens";
  const count = 1 + (Date.parse(to) - Date.parse(from)) / 86400000;
  // 超长跨度仅画有任务的日期，避免空库或稀疏历史生成大量空刻度。
  const points = count > 90 ? [...days].reverse() :
    Array.from({length:count}, (_, i) => {
      const day = shiftDate(from,i);
      return days.find(row => row.day === day) ?? {day};
    });
  chart.replaceChildren();
  legend.replaceChildren();
  if (!points.length) return;
  const colors = tokens ? ["输入","输出","未拆分"] : ["用时（秒）"];
  const max = points.reduce((value, row) => Math.max(value, row[metric] ?? 0), 1);
  const step = Math.pow(10, Math.max(0, Math.floor(Math.log10(max)) - 1));
  const top = Math.ceil(max / (step * 4)) * step * 4;
  const compact = count<=7 && chart.clientWidth<610;
  const left = compact ? 0 : Math.max(58, num(top).length * 10 + 15);
  const minimum = compact ? 0 : left + 6 + points.length * Math.max(left,70);
  const width = Math.max(chart.clientWidth, minimum);
  const slot = (width - left - 6) / points.length;
  const bar = Math.min(122, slot * .61), base = 185;
  const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
  function draw(tag, attrs, text) {
    const el = document.createElementNS(svg.namespaceURI, tag);
    for (const [key, value] of Object.entries(attrs)) el.setAttribute(key,value);
    if (text != null) el.textContent = text;
    svg.append(el);
    return el;
  }
  svg.setAttribute("viewBox","0 0 " + width + " 221");
  svg.style.minWidth = minimum + "px";
  if (compact) svg.classList.add("compact");
  svg.setAttribute("role","img");
  const labels = [];
  for (let i=0; i<=4; i++) {
    const y = base - i*40;
    draw("line",{x1:left,x2:width-6,y1:y,y2:y,stroke:i ? "var(--rule)" : "currentColor"});
    if (!compact) draw("text",{x:left-9,y:y+5,"text-anchor":"end"},num(top*i/4));
  }
  points.forEach((row,i) => {
    const x = left + slot * (i+.5), value = row[metric];
    const partial = tokens ? !complete(row) : !row.timed;
    const label = !row.tasks ? "无记录" : !row.closed ? "未结束" : !known(value) ? "未记录" :
      num(value) + (partial ? "*" : "");
    const parts = tokens ? [row.input, row.output, value-row.input-row.output] : [value];
    let y = base;
    if (known(value)) parts.forEach((part,index) => {
      if (!part) return;
      const height = part/top*160;
      y -= height;
      draw("rect",{x:x-bar/2,y,width:bar,height,fill:"var(--series"+index+")"});
    });
    let shown = label;
    if (compact && known(value)) {
      const unit = value >= 1e8 ? 1e8 : 1e4;
      shown = (value < unit ? String(value) : +(value/unit).toFixed(1) + (unit===1e8 ? "亿" : "万")) +
        (partial ? "*" : "");
    }
    draw("text",{x,y:y-7,class:"bar-label"},shown);
    draw("text",{x,y:209},(count>365 ? row.day.slice(2) : row.day.slice(5)).replaceAll("-","."));
    const hit = draw("rect",{x:x-slot/2,y:0,width:slot,height:220,fill:"transparent",class:"stats-hit"});
    const title = document.createElementNS(svg.namespaceURI,"title");
    title.textContent = row.day+"　"+label+(known(value) ? (tokens?" Token":" 秒") : "");
    hit.append(title);
    labels.push(row.day+" "+label);
  });
  svg.setAttribute("aria-label",(tokens ? "Token" : "用时（秒）") + "，" + labels.join("，"));
  chart.append(svg);
  chart.scrollLeft = chart.scrollWidth;
  colors.forEach((name,i) => {
    if (i===2 && !points.some(r=>r.total_tokens>r.input+r.output)) return;
    const key = statNode("span",name);
    key.style.setProperty("--color","var(--series"+i+")");
    legend.append(key);
  });
  if (labels.some(s=>s.endsWith("*"))) legend.append(statNode("small","* 仅已记录部分"));
  if (chart.scrollWidth>chart.clientWidth+1) legend.append(statNode("small","左右滑动查看其他日期"));
  if (count > 90) legend.append(statNode("small","仅列有任务的日期"));
}

function statDetails(row) {
  const detail = statNode("details");
  const line = statNode("summary",null,"stats-row");
  const counts = [known(row.saved) && row.saved + " 条正文", row.briefs && row.briefs + " 条短讯"].filter(Boolean);
  const state = row.statusText || statuses[row.status] || "未记录";
  const type = row.tasks ? row.tasks + " 个任务" : kinds[row.kind] || "未记录";
  const value = num(row.total_tokens);
  const parts = [row.day, type, counts.join(" · ") || "—",
    value + (known(row.total_tokens) && !complete(row) ? "*" : ""),
    duration(row.seconds) + (known(row.seconds) && row.timed===false ? "*" : ""), state];
  for (const part of parts) line.append(statNode("span",part));
  line.lastChild.className = row.status || "";
  detail.append(line);
  // 长日期区间只生成各行标题。展开时才创建明细。
  detail.addEventListener("toggle", () => detail.append(statBody(row)), {once:true});
  return detail;
}

function statBody(row) {
  const body = statNode("div",null,"stats-more");
  const identity = [row.started_at?.replace("T"," ").replace("+08:00"," 北京时间"),
    row.automatic===true ? "自动" : row.automatic===false ? "手动" : "", row.cli, row.model,
    row.usage_state==="none" ? "未调用模型" : "用量记录 · " + usage[row.usage_state],
    row.tasks && "仅汇总已结束任务"].filter(Boolean);
  body.append(statNode("p", identity.join(" · ")));
  for (const [key,label] of Object.entries(fields)) {
    body.append(statNode("span",label + "　" + num(row[key])));
  }
  for (const [key,label] of Object.entries(stages)) {
    const ms = row.stage_ms?.[key];
    const timing = statNode("span",label + "　" + stageTime(ms));
    if (known(ms)) timing.title = num(ms)+" 毫秒";
    body.append(timing);
  }
  body.append(statNode("p","发现与核验按最近一次尝试记录。用时可含重试等待，阶段耗时不含等待和保存。缓存输入已计入输入。"));
  return body;
}

function exportStats(rows, from, to, view) {
  const common = {day:"日报日期",kind:"任务",status:"状态",seconds:"用时（秒）",total_tokens:"已记录 Token",usage_state:"用量完整性"};
  const columns = {...common,...(view==="days" ? {tasks:"任务数",closed:"已结束",...statuses,timed:"用时完整"} :
    {started_at:"开始时间",automatic:"自动",cli:"CLI",model:"模型"}),...fields};
  const quote = v => '"' + String(v ?? "").replaceAll('"','""') + '"';
  const lines = [[...Object.values(columns), ...Object.values(stages).map(k=>k+"（毫秒）")]];
  for (const row of rows) {
    const item = {...row,kind:view==="days" ? "按期合计" : kinds[row.kind],status:row.statusText || statuses[row.status],
      usage_state:usage[row.usage_state],automatic:row.automatic==null ? "" : row.automatic ? "是" : "否",
      timed:row.timed==null ? "" : row.timed ? "是" : "否"};
    lines.push([...Object.keys(columns).map(k=>item[k]),...Object.keys(stages).map(k=>row.stage_ms?.[k])]);
  }
  const csv = lines.map(line=>line.map(quote).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob(["\ufeff",csv],{type:"text/csv;charset=utf-8"}));
  const link = document.createElement("a");
  link.href = url;
  link.download = "朝闻道-运行统计-"+from+"-"+to+"-"+view+".csv";
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

export async function openStatistics(request, epoch) {
  // close 事件可能晚于再次打开，先移除上一份已关闭的统计。
  document.querySelector("#statistics:not([open])")?.remove();
  const box = document.getElementById("statistics-template").content.firstElementChild.cloneNode(true);
  const get = name => box.querySelector("#stats-"+name);
  const message = get("message"), download = get("export");
  const start = get("from"), end = get("to");
  const path = "/statistics?epoch="+encodeURIComponent(epoch);
  let view = "tasks", metric = "total_tokens", today, rows, plot;
  document.body.append(box);
  try { box.classList.toggle("night",localStorage.getItem("dawn-theme")==="night"); } catch {}
  get("back").onclick = () => { box.close(); box.remove(); };
  get("help").onclick = () => {
    get("guide").hidden = !get("guide").hidden;
    get("help").setAttribute("aria-expanded", String(!get("guide").hidden));
  };
  const resize = () => { if (box.open && !get("report").hidden) plot?.(); };
  window.addEventListener("resize",resize);
  box.onclose = () => { window.removeEventListener("resize",resize); box.remove(); };
  box.showModal();

  function group(name, selected, choose) {
    const buttons = get(name).children;
    const press = value => {
      for (const b of buttons) b.setAttribute("aria-pressed",String(b.value===value));
    };
    press(selected);
    for (const b of buttons) b.onclick = () => { press(b.value); choose(b.value); };
  }

  function range(period) {
    get("custom").hidden = period !== "custom";
    if (period !== "custom") {
      const weekday = (new Date(today).getUTCDay()+6)%7;
      start.value = period==="week" ? shiftDate(today,-weekday) : period==="month" ? today.slice(0,8)+"01" :
        shiftDate(today,1-(Number(period)||1));
      end.value = today;
    }
    render();
  }

  function render() {
    const from = start.value, to = end.value;
    download.disabled = true;
    download.onclick = null;
    if (from.length!==10 || to.length!==10 || from>to) {
      message.textContent = "请填写起止日期，结束日期不能早于开始日期。";
      get("report").hidden = true;
      return;
    }
    get("report").hidden = false;
    message.textContent = "";
    const inRange = rows.filter(r=>r.day>=from && r.day<=to);
    const selected = view==="first" ? inRange.filter(r=>r.kind==="initial") : inRange;
    const table = get("rows");
    table.replaceChildren();
    get("summary").hidden = get("list").hidden = !selected.length;
    if (!selected.length) {
      plot = null;
      get("trend").replaceChildren();
      get("legend").replaceChildren();
      if (!rows.length) message.textContent = "当前资料库还没有运行记录。";
      else if (!inRange.length) message.textContent = from===to ? "这一天没有运行记录。" : "所选日期没有运行记录。";
      else if (inRange.some(r=>r.kind==="generate"))
        message.textContent = "无法确认旧版生成记录是否为首批，请切换到「按任务」查看。";
      else message.textContent = "所选日期没有首批任务。";
      return;
    }
    const byDay = new Map();
    for (const row of selected) {
      if (!byDay.has(row.day)) byDay.set(row.day,[]);
      byDay.get(row.day).push(row);
    }
    const days = [...byDay.keys()].sort().reverse().map(day=>aggregate(day,byDay.get(day)));
    const total = aggregate("",selected);
    const visible = view==="days" ? days : selected;
    statsOverview(get("overview"),total,days);
    plot = () => statsChart(get("trend"),get("legend"),days,from,to,metric);
    plot();
    const notes = [from+" 至 "+to+" · 北京时间", total.tasks+" 个任务"];
    if (total.running) notes.push(total.running+" 进行中");
    if (total.retry_wait) notes.push(total.retry_wait+" 等待重试");
    if (total.closed) {
      if (total.saved===0) notes.push("无新增普通正文");
      else if (!complete(total) || !known(total.saved)) notes.push("记录不全，无法按正文分摊");
      else notes.push("每条正文分摊 "+num(Math.round(total.total_tokens/total.saved))+" Token（含短讯及失败开销）");
    }
    if (visible.some(row=>(known(row.total_tokens) && !complete(row)) || (known(row.seconds) && row.timed===false))) {
      notes.push("* 仅含已记录部分");
    }
    get("scope").textContent = notes.join("　·　");
    for (const row of visible) table.append(statDetails(row));
    download.disabled = false;
    download.onclick = async function save() {
      download.disabled = true;
      try {
        // 导出前确认其他窗口未切换资料库，文件始终对应点击时看到的快照。
        await request(path);
        if (box.open && download.onclick===save) exportStats(visible,from,to,view);
      } catch (error) {
        if (box.open && download.onclick===save) readError(error);
      } finally {
        if (download.onclick===save) download.disabled = false;
      }
    };
  }

  function readError(error) {
    download.onclick = null;
    get("range").hidden = get("custom").hidden = get("report").hidden = download.disabled = true;
    if (error.code==="stale_library") {
      message.textContent = "资料库已切换，请返回个人设置，处理未保存的修改后刷新页面。";
    } else {
      message.textContent = "暂时无法读取运行统计。";
      const retry = statNode("button","重新读取");
      retry.onclick = load;
      message.append(retry);
    }
  }

  async function load() {
    get("range").hidden = true;
    message.textContent = "正在读取当前库的运行记录…";
    try {
      const data = await request(path);
      if (!box.open) return;
      today = data.today;
      // 服务端已归一各次调用的合计，保留仅有合计的部分，不用整行输入输出覆盖。
      rows = data.rows.map(row=>({
        ...row,
        cli:row.cli==="Codex CLI" ? row.cli : null,
        model:/^(gpt-[0-9]|o[1-9]|codex)[a-z0-9.-]{0,44}$/i.test(row.model) ? row.model : null,
      }));
      get("range").hidden = false;
      group("range","7",range);
      group("metric",metric, key=>{ metric=key; plot(); });
      group("view",view, key=>{ view=key; render(); });
      start.oninput = end.oninput = render;
      range("7");
    } catch (error) {
      if (box.open) readError(error);
    }
  }
  await load();
}
