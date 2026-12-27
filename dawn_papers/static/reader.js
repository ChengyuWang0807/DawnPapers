import { openLibrary, feedbackControls } from "./library.js";

const get = id => document.getElementById(id);

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text != null) el.textContent = text;
  return el;
}

function button(text, className, action) {
  const el = node("button", className, text);
  el.onclick = action;
  return el;
}

function link(text, href, className) {
  const el = node("a", className, text);
  el.href = href;
  el.target = "_blank";
  el.rel = "noopener noreferrer";
  return el;
}

function original(item) {
  try {
    const url = new URL(item?.url);
    if (["http:", "https:"].includes(url.protocol)) return url.href;
  } catch { /* 无有效出处时只显示来源名称。 */ }
}

function asset(id, scope) {
  if (typeof id === "string" && id && !/[\\\/]/.test(id) && id !== "." && id !== "..") {
    return "/assets/" + encodeURIComponent(id) + scope;
  }
}

// 只检查登记的 PDF 是否可读，不在前端自行猜测版本和物理页码。
async function checkPDF(url) {
  try {
    const response = await fetch(url, {
      method: "HEAD", mode: "same-origin", redirect: "error",
      cache: "no-store", signal: AbortSignal.timeout(5000),
    });
    return response.ok && response.headers.get("Content-Type")?.split(";")[0] === "application/pdf";
  } catch { return false; }
}

function dialog(id, heading) {
  const box = get(id);
  const close = button("×", "close", () => box.close());
  close.setAttribute("aria-label", "关闭" + heading);
  box.replaceChildren(close, node("div", "rubric", heading));
  box.scrollTop = 0;
  return box;
}

function showProof(item) {
  const box = dialog("proof", "原文依据");
  const location = [item.source_id, item.version, item.pdf && "第 " + item.page + " 页", item.section];
  box.append(node("h2", "", location.filter(Boolean).join(" · ")), node("p", "", item.excerpt));
  const actions = node("div", "actions");
  box.append(actions);
  if (item.pdf) {
    actions.append(link("打开 PDF 第 " + item.page + " 页 ↗", item.pdf + "#page=" + item.page, "primary"));
    const preview = item.preview;
    if (preview) {
      const open = link("", preview, "preview");
      const img = node("img");
      img.alt = "查看第 " + item.page + " 页证据图";
      img.onerror = () => open.replaceWith(node("p", "muted", "预览不可用，请打开 PDF 核对原页。"));
      img.src = preview;
      open.append(img);
      box.append(open);
    }
  }
  if (original(item)) actions.append(link("原文 ↗", original(item)));
  box.showModal();
}

// 只绑定指定字段中唯一、互不重叠、能追溯到本卡事件的数字。
function annotated(tag, card, field, evidence) {
  const el = node(tag, field);
  const text = card[field] ?? "";
  const matches = [];
  for (const claim of card.claims ?? []) {
    if (claim.field !== field || !/\d/.test(claim.text)) continue;
    const start = text.indexOf(claim.text);
    const item = evidence.get(claim.evidence_id);
    if (start < 0 || start !== text.lastIndexOf(claim.text) || !item) continue;
    if (!card.evidence_ids.includes(item.evidence_id) || !card.event_ids.includes(item.event_id)) continue;
    if (item.asset_id || item.page != null || item.preview_id) {
      if (!item.pdf || !Number.isSafeInteger(item.page) || item.page < 1) continue;
      const primary = evidence.get(card.evidence_ids[0]);
      if (primary?.asset_id === item.asset_id && primary.version && item.version !== primary.version) continue;
    } else if (!original(item) || !item.excerpt) continue;
    matches.push({ start, end: start + claim.text.length, item });
  }
  let offset = 0;
  for (const match of matches.sort((a, b) => a.start - b.start)) {
    const { start, end, item } = match;
    if (matches.some(other => other !== match && other.start < end && other.end > start)) continue;
    const mark = button(text.slice(start, end), "claim", () => {
      mark.focus({ preventScroll: true });
      showProof(item);
    });
    mark.title = "查看原文依据";
    el.append(text.slice(offset, start), mark);
    offset = end;
  }
  el.append(text.slice(offset));
  return el;
}

const beijing = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit",
});
function dateLabel(card, day) {
  const date = card.event_at && new Date(card.event_at);
  if (!date || !Number.isFinite(date.getTime())) return "收录于 " + day.slice(5).replace("-", ".");
  return beijing.format(date).replace("/", ".");
}

function cardInfo(card, day, evidence) {
  const brief = card.kind === "brief";
  const source = evidence.get(card.evidence_ids[0]);
  const url = original(source);
  const release = card.source_id === "GitHub Releases";
  const work = card.display_name || card.product || card.original_title?.split(": ")[0] || card.source_id;
  const name = release && source?.version && !work.includes(source.version) ? work + " " + source.version : work;
  const meta = node("div", "meta");
  meta.append(node("strong", "", card.direction), url ? link((release ? "GitHub" : card.source_id) + " ↗", url)
    : node("span", "", card.source_id), node("span", "", dateLabel(card, day)));
  if (brief) meta.append(node("span", "", [card.publisher, card.phase].filter(Boolean).join(" · ")));
  if (card.follow_up_to) meta.append(node("strong", "", "后续进展"));


  function references() {
    const refs = node("div", "references");
    if (source?.pdf) refs.append(link("PDF", source.pdf, "pdf"));
    if (url && !source?.pdf) refs.append(link(card.source_id === "GitHub Releases" ? "发布记录 ↗" : "原文 ↗", url));
    return refs;
  }
  function expand(event) {
    event?.currentTarget.focus({ preventScroll: true });
    const box = dialog("detail", "深入总结");
    box.append(meta.cloneNode(true), node("h2", "", card.original_title || name),
      annotated("h3", card, "title", evidence), annotated("p", card, "summary", evidence),
      annotated("p", card, "detail", evidence));
    if (card.tags?.length) box.append(node("p", "muted", card.tags.join("　·　")));
    const refs = references();
    if (source?.pdf && url) refs.append(link("原文 ↗", url));
    box.append(refs);
    if (card.authors?.length || card.institutions?.length) {
      const credits = node("details", "credits");
      credits.append(node("summary", "", card.authors?.length ? "作者与机构" : "发布机构"));
      for (const group of [card.authors, card.institutions]) {
        if (group?.length) credits.append(node("p", "muted", group.join(" · ")));
      }
      box.append(credits);
    }
    box.showModal();
  }
  return { name, meta, references, expand };
}

function story(card, day, evidence, lead, feedback, change) {
  const brief = card.kind === "brief";
  const article = node("article", brief ? "brief" : lead ? "lead" : "regular");
  article.dataset.cardId = card.card_id;
  const text = node("div", "copy");
  const { name, meta, references, expand } = cardInfo(card, day, evidence);
  text.append(meta, node("div", name.length > 26 ? "work long" : "work", name),
    annotated("h2", card, "title", evidence), annotated("p", card, "summary", evidence));
  const actions = node("div", "actions");
  actions.append(button("深入总结 →", "expand", expand), references(),
    feedbackControls(card.card_id, feedback, change));
  text.append(actions);
  article.append(text);
  if (!brief && /^[a-zA-Z0-9_-]+$/.test(card.card_id)) {
    const art = node("img", "art");
    art.alt = "";
    art.onerror = () => art.remove();
    art.src = "/static/art/" + card.card_id + ".png";
    article.append(art);
  }
  return article;
}

function theme(dark) {
  document.documentElement.classList.toggle("night", dark);
  get("theme").setAttribute("aria-pressed", String(dark));
  get("theme").title = dark ? "切换日间模式" : "切换夜间模式";
  get("theme").setAttribute("aria-label", get("theme").title);
}

export async function openReader(days, topics, request, epoch) {
  const scope = "?epoch=" + encodeURIComponent(epoch);
  const paper = get("paper");
  const stories = get("stories");
  const status = get("paper-status");
  const sources = get("sources");
  const dates = get("days");
  const tabs = get("paper-topics");
  const root = get("library");
  const enter = get("open-library");
  const notice = get("reader-notice");
  let library, origin, generation = 0;
  let issue, evidence, direction = "";

  function feedbackFor(id) {
    return Object.hasOwn(issue.feedback ?? {}, id) ? issue.feedback[id] : undefined;
  }

  function report(error) {
    const stale = error.code === "stale_library";
    const message = stale ? "资料库已切换，请重新打开当前库。" :
      error.status === 409 ? "这条反馈已发生变化，请核对最新状态。" :
      error.status ? error.message : "未收到操作结果，请重新读取并确认。";
    notice.hidden = false;
    notice.replaceChildren(document.createTextNode(message), button(stale ? "打开当前库" : "重新读取",
      "", () => location.reload()), button("关闭", "", () => { notice.hidden = true; }));
  }

  function position() {
    return {index: dates.selectedIndex, direction, source: sources.value, y: window.scrollY};
  }

  async function saveFeedback(id, before, changes) {
    notice.hidden = true;
    const field = Object.keys(changes)[0];
    try {
      const result = await request("/feedback/" + encodeURIComponent(id), "PATCH", {
        library_epoch: epoch, operation_id: crypto.randomUUID(),
        field_revisions: {[field]: before.field_revisions[field]}, ...changes,
      });
      if (result?.card_id !== id || !result.field_revisions) throw Error();
      return result;
    } catch (error) {
      report(error);
      throw error;
    }
  }

  async function updateDaily(id, before, changes) {
    const displayed = issue;
    try {
      const saved = await saveFeedback(id, before, changes);
      if (issue === displayed && root.hidden) {
        (issue.feedback ??= {})[id] = saved;
        if ((before.interest === "dismissed") !== (saved.interest === "dismissed")) filter();
      }
      return saved;
    } catch (error) {
      if (issue === displayed && root.hidden && error.status === 409 && error.code !== "stale_library") {
        const current = position();
        await turn(current.index, current);
      }
      throw error;
    }
  }

  async function loadIssue(day) {
    const data = await request("/issues/" + day + scope);
    if (data.day !== day || !Array.isArray(data.cards)) throw Error();
    const refs = new Map(data.evidence.map(item => [item.evidence_id, item]));
    const pdfs = new Map();
    for (const item of refs.values()) {
      const url = asset(item.asset_id, scope);
      if (url && !pdfs.has(url)) pdfs.set(url, checkPDF(url));
    }
    await Promise.all([...refs.values()].map(async item => {
      const url = asset(item.asset_id, scope);
      item.pdf = await pdfs.get(url) ? url : null;
      item.preview = asset(item.preview_id, scope);
    }));
    return [data, refs];
  }

  async function openDetail(item) {
    const key = ++generation;
    try {
      const [data, refs] = await loadIssue(item.day);
      if (generation !== key || root.hidden) return;
      const card = data.cards.find(c => c.card_id === item.card.card_id);
      if (!card) throw Error();
      cardInfo(card, data.day, refs).expand();
    } catch (error) {
      if (generation === key) report(error);
    }
  }

  function switchView(inLibrary) {
    generation++;
    notice.hidden = true;
    root.hidden = get("back-issue").hidden = !inLibrary;
    if (location.protocol === "http:") history.replaceState(null, "", inLibrary ? "/#library" : "/");
    get("calendar").hidden = inLibrary || !days.length;
    get("daily-view").hidden = inLibrary;
    enter.setAttribute("aria-pressed", String(inLibrary));
    document.title = (inLibrary ? "资料库 · " : "") + "朝闻道日报";
  }

  function showLibrary() {
    if (!root.hidden) return;
    origin ??= position();
    switchView(true);
    library ??= openLibrary({ root, request, epoch, topics, days,
      onDetail: openDetail, onLocate: locate, onChange: saveFeedback, onError: report });
    library.show();
  }

  async function locate(item) {
    const index = days.indexOf(item.day);
    if (index < 0) return report({status:404, message:"期次已变化，请重新读取。"});
    library.hide();
    switchView(false);
    get("back-library").hidden = false;
    await turn(index);
    if (!root.hidden) return;
    const card = [...stories.children].find(row => row.dataset.cardId === item.card.card_id);
    if (card) {
      card.tabIndex = -1;
      card.focus({preventScroll:true});
      card.scrollIntoView({block:"start"});
    }
  }

  get("back-issue").onclick = async () => {
    library.hide();
    switchView(false);
    get("back-library").hidden = true;
    const previous = origin;
    origin = null;
    if (days.length) await turn(Math.max(0, previous.index), previous);
    else window.scrollTo(0, 0);
  };
  enter.onclick = get("back-library").onclick = showLibrary;
  document.title = "朝闻道日报";
  paper.hidden = false;
  try { theme(localStorage.getItem("dawn-theme") === "night"); } catch { theme(false); }
  get("theme").onclick = () => {
    const dark = !document.documentElement.classList.contains("night");
    theme(dark);
    try { localStorage.setItem("dawn-theme", dark ? "night" : "day"); } catch { /* 仍可在本页切换 */ }
  };

  function message(text, control) {
    status.replaceChildren(node("h2", "", text), control);
    status.hidden = false;
  }

  if (!days.length) {
    get("calendar").hidden = true;
    const settings = node("a", "primary", "个人设置");
    settings.href = "/?settings=1";
    message("还没有日报", settings);
    if (location.hash === "#library") showLibrary();
    return;
  }

  function filter() {
    for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.value === direction));
    const cards = issue.cards.filter(card => (!direction || card.direction === direction) &&
      (!sources.value || card.source_id === sources.value));
    const dismissed = card => feedbackFor(card.card_id)?.interest === "dismissed";
    cards.sort((a, b) => dismissed(a) - dismissed(b));
    stories.replaceChildren(...cards.map((card, i) => story(card, issue.day, evidence, i === 0,
      feedbackFor(card.card_id), updateDaily)));
    status.hidden = true;
    if (!cards.length) message("没有符合条件的内容", button("重置筛选", "primary", () => {
      direction = sources.value = "";
      filter();
      tabs.firstChild.focus();
    }));
  }

  async function turn(index, restore) {
    const key = ++generation;
    enter.disabled = get("back-library").disabled = true;
    const day = days[index];
    dates.value = day;
    dates.disabled = get("older").disabled = get("newer").disabled = true;
    get("date").textContent = day.replaceAll("-", ".");
    get("edition").textContent = "正在读取…";
    get("filters").hidden = status.hidden = true;
    stories.replaceChildren();
    try {
      const loaded = await loadIssue(day);
      if (key !== generation) return;
      [issue, evidence] = loaded;
      const counts = new Map();
      for (const card of issue.cards) counts.set(card.source_id, (counts.get(card.source_id) ?? 0) + 1);
      sources.replaceChildren(new Option("全部来源", ""));
      for (const [id, count] of counts) sources.add(new Option(id + " · " + count, id));
      direction = restore?.direction || "";
      if (restore?.source) sources.value = restore.source;
      get("filters").hidden = false;
      const weekday = "日一二三四五六"[new Date(day).getUTCDay()];
      get("edition").textContent = "星期" + weekday + " · 样刊 · " + issue.cards.length + " 条内容";
      document.title = day + " · 朝闻道日报";
      filter();
      if (restore) window.scrollTo(0, restore.y);
    } catch (error) {
      get("edition").textContent = "读取失败";
      const switched = error.code === "stale_library";
      const lost = error.status === 503;
      const reason = switched ? "资料库已切换，请重新打开当前库。" :
        lost ? "资料库不可用，请恢复原目录后重新读取。" : "无法读取本期日报";
      message(reason, button(switched ? "打开当前库" : "重新读取", "primary",
        () => switched || lost ? location.reload() : turn(index)));
    } finally {
      enter.disabled = get("back-library").disabled = dates.disabled = false;
      get("older").disabled = index === days.length - 1;
      get("newer").disabled = index === 0;
    }
  }

  for (const topic of ["", ...topics]) {
    const tab = button(topic || "全部方向", "", () => { direction = topic; filter(); });
    tab.value = topic;
    tabs.append(tab);
  }
  sources.onchange = filter;
  for (const day of days) dates.add(new Option(day.replaceAll("-", "."), day));
  dates.onchange = () => turn(dates.selectedIndex);
  get("older").onclick = () => turn(dates.selectedIndex + 1);
  get("newer").onclick = () => turn(dates.selectedIndex - 1);
  if (location.hash === "#library") showLibrary();
  else await turn(0);
}
