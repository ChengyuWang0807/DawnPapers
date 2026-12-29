import { openLibrary, feedbackControls, artwork, libSize } from "./library.js";
import { taskPanel, timeLabel, coverageLabel } from "./tasks.js";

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

function locationLabel(item) {
  return [item.source_id, item.version, item.pdf && "第 " + item.page + " 页", item.section].filter(Boolean).join(" · ");
}

function showProof(item, claim) {
  const box = dialog("proof", "原文依据");
  box.append(node("h2", "", locationLabel(item)));
  if (claim) box.append(node("strong", "claim-label", "正在核对「" + claim + "」"));
  box.append(node("p", "", item.excerpt));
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

// 数字跳转与展开核对共用同一套事件、版本和页码约束。
function proofItem(card, evidence, id) {
  const item = evidence.get(id);
  if (!item || !card.evidence_ids.includes(id) || !card.event_ids.includes(item.event_id)) return;
  if (item.asset_id || item.page != null || item.preview_id) {
    const primary = evidence.get(card.evidence_ids[0]);
    if (!item.pdf || !Number.isSafeInteger(item.page) || item.page < 1 ||
        (primary?.version && primary.asset_id === item.asset_id && item.version !== primary.version)) {
      return {...item, pdf:null, preview:null, warning:"本地原页不可核实，请查阅原文。"};
    }
  }
  return item;
}

function proofNotes(card) {
  const notes = [];
  const channels = new Set();
  if (Array.isArray(card.discovered_via)) {
    for (const name of card.discovered_via) {
      if (typeof name === "string" && name.trim() && name.trim() !== card.source_id) channels.add(name.trim());
    }
  }
  if (channels.size) notes.push("发现渠道　" + [...channels].join("、"));
  const stamp = card.event_at;
  if (card.date_precision !== "day" && typeof stamp === "string" &&
      /T.*(Z|[+-]\d\d:\d\d)$/.test(stamp) && Number.isFinite(Date.parse(stamp))) {
    const zone = stamp.endsWith("Z") ? "UTC" : "UTC" + stamp.slice(-6);
    notes.push("原始时间　" + stamp.slice(0, 16).replace("T", " ") + " " + zone,
      "北京时间　" + eventClock.format(new Date(stamp)));
  }
  if (card.material === "paper" || (!card.material && card.source_id === "arXiv")) {
    notes.push("仅核对论文原文页面，未独立复现实验结果。");
  }
  return notes.join("\n");
}

function proofList(card, evidence) {
  const list = node("details", "credits proof-list");
  list.append(node("summary", "", "核对原文"));
  const notes = proofNotes(card);
  if (notes) list.append(node("p", "muted", notes));
  for (const id of new Set(card.evidence_ids)) {
    const item = proofItem(card, evidence, id);
    if (!item) continue;
    const row = node("div", "proof-row");
    row.append(node("strong", "", locationLabel(item)));
    if (item.warning) row.append(node("p", "muted", item.warning));
    row.append(node("p", "", item.excerpt));
    if (item.pdf) {
      row.append(link("PDF 第 " + item.page + " 页 ↗", item.pdf + "#page=" + item.page));
      if (item.preview) row.append(button("查看证据图", "", () => showProof(item)));
    }
    if (original(item)) row.append(link("原文 ↗", original(item)));
    list.append(row);
  }
  if (!list.querySelector(".proof-row")) list.append(node("p", "muted", "暂无可核对的原文片段。"));
  return list;
}

// 只绑定指定字段中唯一、互不重叠、能追溯到本卡事件的数字。
function annotated(tag, card, field, evidence) {
  const el = node(tag, field);
  const text = card[field] ?? "";
  const matches = [];
  for (const claim of card.claims ?? []) {
    if (claim.field !== field || !/\d/.test(claim.text)) continue;
    const start = text.indexOf(claim.text);
    const item = proofItem(card, evidence, claim.evidence_id);
    if (start < 0 || start !== text.lastIndexOf(claim.text) || !item || item.warning) continue;
    if (!item.pdf && (!original(item) || !item.excerpt)) continue;
    matches.push({ start, end: start + claim.text.length, item });
  }
  let offset = 0;
  for (const match of matches.sort((a, b) => a.start - b.start)) {
    const { start, end, item } = match;
    if (matches.some(other => other !== match && other.start < end && other.end > start)) continue;
    const mark = button(text.slice(start, end), "claim", () => {
      mark.focus({ preventScroll: true });
      showProof(item, mark.textContent);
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
const eventClock = new Intl.DateTimeFormat("zh-CN", {
  timeZone:"Asia/Shanghai", year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit",
});

function editionLabel(day, cards) {
  const weekday = "日一二三四五六"[new Date(day).getUTCDay()];
  const briefs = cards.filter(card => card.kind === "brief").length;
  return "星期" + weekday + " · 普通卡 " + (cards.length - briefs) + " · 短讯 " + briefs;
}

function queryCutoff(data) {
  let latest = -Infinity;
  const times = [...(data.coverage ?? []).map(item => item.requested?.[1]),
    ...data.sources.map(item => item.checked_at)];
  for (const time of times) {
    const end = Date.parse(time);
    if (end > latest) latest = end;
  }
  return Number.isFinite(latest) ? eventClock.format(latest) : "";
}

function hasGap(item) {
  return item.channel && (item.status === "failed" || item.status === "partial" ||
    item.gaps?.some(span => Array.isArray(span) && span.length === 2));
}

function coverageRow(item, showRange) {
  const lines = [coverageLabel(hasGap(item) && item.status !== "failed" ? {...item, status:"partial"} : item)];
  const wholeGap = item.gaps?.some(gap => Array.isArray(gap) && gap[0] === item.requested?.[0] && gap[1] === item.requested?.[1]);
  if (showRange && item.requested && !wholeGap) lines.push("查询时段 " + item.requested.map(timeLabel).join(" 至 "));
  if (item.covered) lines.push("已覆盖 " + item.covered.map(timeLabel).join(" 至 "));
  for (const gap of item.gaps ?? []) {
    if (Array.isArray(gap)) lines.push("缺口 " + gap.map(timeLabel).join(" 至 "));
  }
  return node("p", "muted", lines.join("\n"));
}

function dateLabel(card, day) {
  const date = card.event_at && new Date(card.event_at);
  if (!date || !Number.isFinite(date.getTime())) return "收录于 " + day.slice(5).replace("-", ".");
  if (card.date_precision === "day") return card.event_at.slice(5, 10).replace("-", ".") + " 公告";
  if (card.kind === "brief") return "发布于 " + timeLabel(card.event_at).replace("/", ".") + " 北京时间";
  return beijing.format(date).replace("/", ".");
}

function cardInfo(card, day, evidence, previous) {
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
  if (card.follow_up_to) meta.append(node("strong", "follow-up", "后续进展"));
  if (previous) meta.append(button("查看原卡", "see-original", previous));

  function references() {
    const refs = node("div", "references");
    if (source?.pdf) refs.append(link("PDF", source.pdf, "pdf"));
    else if (card.material === "paper" || card.source_id === "arXiv") {
      refs.append(node("span", "muted", "本地 PDF 暂不可用"));
    }
    if (url && !source?.pdf) refs.append(link(card.source_id === "GitHub Releases" ? "发布记录 ↗" : "原文 ↗", url));
    return refs;
  }
  function expand(event, prior = false) {
    event?.currentTarget.focus({ preventScroll: true });
    const box = prior ? dialog("previous", "原卡 · " + day) : dialog("detail", "深入总结");
    const info = meta.cloneNode(true);
    if (previous) info.querySelector(".see-original").onclick = previous;
    box.append(info, node("h2", "", card.original_title || name),
      annotated("h3", card, "title", evidence), annotated("p", card, "summary", evidence),
      annotated("p", card, "detail", evidence));
    if (brief && [card.title, card.summary, card.detail].some(t => t?.includes("次日"))) {
      box.append(node("p", "muted", "「次日」指原帖所说的下一天。发帖地与北京可能跨日，请核对原文时区。"));
    }
    if (card.tags?.length) box.append(node("p", "muted", card.tags.join("　·　")));
    const refs = references();
    if (source?.pdf && url) refs.append(link("原文 ↗", url));
    box.append(refs, proofList(card, evidence));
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

function story(card, day, evidence, lead, feedback, change, previous, bindRead) {
  const brief = card.kind === "brief";
  const article = node("article", brief ? "brief" : lead ? "lead" : "regular");
  article.dataset.cardId = card.card_id;
  const text = node("div", "copy");
  const { name, meta, references, expand } = cardInfo(card, day, evidence, previous);
  const work = node("div", name.length > 26 ? "work long" : "work");
  const open = button(name, "open-story", expand);
  open.setAttribute("aria-label", "查看深入总结 · " + name + " · " + card.title);
  work.append(open);
  const title = annotated("h2", card, "title", evidence);
  // 中文标题与作品名共用一个键盘入口，数字证据仍单独打开原页。
  title.onclick = event => { if (event.target === title) open.click(); };
  text.append(meta, work, title, annotated("p", card, "summary", evidence));
  const actions = node("div", "actions");
  actions.append(button("深入总结 →", "expand", expand), references(),
    feedbackControls(card.card_id, feedback, change));
  text.append(actions);
  article.append(text);
  bindRead(card, article);
  const src = artwork(card) || (lead && !brief && "/static/sunrise.png");
  if (src) {
    const art = node("img", "art");
    if (!artwork(card)) art.classList.add("landscape");
    art.alt = "";
    art.onerror = () => art.remove();
    art.src = src;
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

export async function openReader(days, topics, request, epoch, settings, preparedDay, displayPath) {
  days = [...days];
  if (preparedDay && !days.includes(preparedDay)) days.unshift(preparedDay);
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
  const directory = get("directory");
  const gaps = button("", "", () => showDirectory(true));
  gaps.id = "coverage-gaps";
  gaps.hidden = true;
  gaps.setAttribute("aria-haspopup", "dialog");
  directory.after(gaps);
  directory.onclick = () => showDirectory(false);
  let library, origin, tasks, generation = 0, expired = false;
  let issue, evidence, direction = "";

  function reportCoverage(daily, job, today) {
    const day = daily === null ? today : daily?.day;
    const recent = day && job?.day === day && !job.draft ? job.coverage ?? [] : [];
    // 同名渠道按整组替换。一次扫描可能同时有补查和近期两个区间。
    const replaced = new Set(recent.map(row => row.channel));
    const rows = (daily?.coverage ?? []).filter(row => !replaced.has(row.channel)).concat(recent);
    const count = new Set(rows.filter(hasGap).map(row => row.channel)).size;
    gaps.hidden = !count;
    gaps.textContent = count ? count + " 个渠道未查完" : "";
  }

  // 两个视图可能收到早于写入的响应。只记本页确认过的已读，不改动刊序或反馈。
  const read = new Set(), reading = new Set();
  async function markRead(card) {
    const id = card.card_id;
    if (expired || card.unread !== true || read.has(id) || reading.has(id)) return;
    reading.add(id);
    try {
      const result = await request("/read/" + encodeURIComponent(id), "POST", {library_epoch:epoch});
      if (result?.card_id !== id || result.unread !== false) throw Error();
      read.add(id);
      const visible = issue?.cards.find(item => item.card_id === id);
      if (visible) delete visible.unread;
      for (const dot of paper.querySelectorAll(".unread-dot")) {
        if (dot.closest("article").dataset.cardId === id) dot.remove();
      }
      if (notice.querySelector(".retry-read")?.dataset.cardId === id) notice.hidden = true;
    } catch (error) {
      if (expired) return;
      if (error.code === "stale_library") return report(error);
      const retry = button("重试", "retry-read", () => markRead(card));
      retry.dataset.cardId = id;
      notice.replaceChildren("已读状态未能保存。", retry, button("关闭", "", () => { notice.hidden = true; }));
      notice.hidden = false;
    } finally { reading.delete(id); }
  }

  function bindRead(card, article) {
    if (card.unread !== true || read.has(card.card_id)) return;
    const dot = node("span", "unread-dot");
    dot.setAttribute("role", "img");
    dot.setAttribute("aria-label", "未读");
    article.querySelector(".copy, .lib-copy").prepend(dot);
    article.onclick = event => {
      if (event.target.closest("a, .claim, .expand, .open-story")) markRead(card);
    };
    article.onauxclick = event => {
      if (event.button === 1 && event.target.closest("a")) markRead(card);
    };
  }

  function feedbackFor(id) {
    return Object.hasOwn(issue.feedback ?? {}, id) ? issue.feedback[id] : undefined;
  }

  // 追加回读和反馈保存可能乱序返回，收藏与兴趣按各自的修订号合并。
  function mergeFeedback(id, saved) {
    const current = feedbackFor(id);
    const merged = {...saved, field_revisions:{...saved.field_revisions}};
    for (const field of ["favorite", "interest"]) {
      if (current?.field_revisions?.[field] > (merged.field_revisions[field] ?? 0)) {
        merged[field] = current[field];
        merged.field_revisions[field] = current.field_revisions[field];
      }
    }
    (issue.feedback ??= {})[id] = merged;
    return merged;
  }

  let warning = "";
  function warn(text) {
    if (!text || text === warning || expired) return;
    warning = text;
    notice.hidden = false;
    notice.replaceChildren(document.createTextNode(text), button("关闭", "", () => { notice.hidden = true; }));
  }

  function report(error) {
    if (expired) return;
    const stale = error.code === "stale_library";
    if (stale) {
      expired = true;
      tasks?.disable();
      generation++;
      library?.hide();
      get("daily-view").hidden = root.hidden = get("calendar").hidden = get("back-issue").hidden = true;
      enter.disabled = true;
      issue = evidence = null;
      stories.replaceChildren();
      root.replaceChildren();
      document.title = "朝闻道日报";
      for (const box of paper.querySelectorAll("dialog[open]")) box.close();
    }
    const message = stale ? "资料库已切换，请重新打开当前库。" :
      error.status === 409 ? error.message || "内容已发生变化，请核对最新状态。" :
      error.status ? error.message : "未收到操作结果，请重新读取并确认。";
    notice.hidden = false;
    notice.replaceChildren(document.createTextNode(message), button(stale ? "打开当前库" : "重新读取",
      "", () => location.reload()));
    if (!stale) notice.append(button("关闭", "", () => { notice.hidden = true; }));
  }

  function position() {
    const current = {day: dates.value, direction, source: sources.value, y: window.scrollY};
    if (current.y && root.hidden) {
      const anchor = [...stories.children].find(row => row.getBoundingClientRect().bottom > 0);
      if (anchor) {
        current.card = anchor.dataset.cardId;
        current.offset = anchor.getBoundingClientRect().top;
      }
    }
    return current;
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

  function clearUndo() {
    if (!notice.querySelector(".undo-dismiss")) return;
    notice.hidden = true;
    notice.replaceChildren();
  }

  function offerUndo(id, previous) {
    const row = [...stories.children].find(card => card.dataset.cardId === id);
    // 复用重排后原卡上的按钮，恢复先前兴趣，收藏由独立字段管理。
    const key = previous === "interested" ? "interested" : "dismissed";
    const control = row?.querySelector('.feedback-controls button[value="' + key + '"]');
    if (!control) return;
    notice.replaceChildren("已移至本期末尾。", button("撤销", "undo-dismiss", () => control.click()),
      button("关闭", "", clearUndo));
    notice.hidden = false;
  }

  async function updateDaily(id, before, changes) {
    const displayed = issue;
    try {
      const saved = await saveFeedback(id, before, changes);
      if (issue?.day === displayed.day && root.hidden) {
        const merged = mergeFeedback(id, saved);
        if (issue !== displayed || (before.interest === "dismissed") !== (merged.interest === "dismissed")) filter();
        if (changes.interest === "dismissed" && merged.interest === "dismissed") offerUndo(id, before.interest);
        return merged;
      }
      return saved;
    } catch (error) {
      if (issue?.day === displayed.day && root.hidden && error.status === 409 && error.code !== "stale_library") {
        const current = position();
        await turn(days.indexOf(current.day), current);
      }
      throw error;
    }
  }

  async function loadIssue(day, checked) {
    const data = await request("/issues/" + day + scope);
    if (data.day !== day || !Array.isArray(data.cards)) throw Error();
    const refs = new Map(data.evidence.map(item => [item.evidence_id, item]));
    const pdfs = new Map();
    // 同一期连续入刊时，仅检查新附件。手动翻期或重载仍重新核实文件。
    if (checked) for (const item of checked.values()) {
      if (item.pdf) pdfs.set(item.pdf, true);
    }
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

  function originalCard(card, day) {
    const {follow_up_day: date, follow_up_to: id} = card;
    if (!id || id === card.card_id || !days.includes(date) || date > day) return;
    return async event => {
      const link = event.currentTarget;
      const key = generation;
      link.disabled = true;
      try {
        const [data, refs] = issue?.day === date && root.hidden ? [issue, evidence] : await loadIssue(date);
        if (expired || generation !== key || !link.isConnected || !link.getClientRects().length) return;
        const old = data.cards.find(c => c.card_id === id);
        if (!old) {
          link.replaceWith(node("span", "muted", "原卡已不可用"));
          return;
        }
        link.disabled = false;
        link.focus({preventScroll:true});
        cardInfo(old, date, refs).expand(null, true);
        markRead(old);
      } catch (error) {
        if (error.code === "stale_library") report(error);
        else link.textContent = "重试读取原卡";
      } finally { link.disabled = false; }
    };
  }

  async function openDetail(item) {
    const key = ++generation;
    try {
      const [data, refs] = await loadIssue(item.day);
      if (generation !== key || root.hidden) return;
      const card = data.cards.find(c => c.card_id === item.card.card_id);
      if (!card) throw Error();
      cardInfo(card, data.day, refs, originalCard(card, data.day)).expand();
      markRead(item.card);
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

  function showLibrary(sourceId) {
    if (!root.hidden) return;
    origin ??= position();
    switchView(true);
    library ??= openLibrary({ root, request, epoch, topics, days, displayPath, bindRead,
      onDetail: openDetail, onLocate: locate, onChange: saveFeedback, onError: report, onStorage: showStorage });
    library.show(sourceId);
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
    if (days.length) await turn(Math.max(0, days.indexOf(previous.day)), previous);
    else window.scrollTo(0, 0);
  };
  enter.onclick = get("back-library").onclick = () => showLibrary();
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

  function empty() {
    get("calendar").hidden = true;
    issue = null;
    const settings = node("a", "empty-settings", "个人设置 →");
    settings.href = "/?settings=1";
    message("还没有日报", settings);
  }
  if (!days.length) empty();

  function filter(previous) {
    if (!previous) clearUndo();
    for (const tab of tabs.children) tab.setAttribute("aria-pressed", String(tab.value === direction));
    const cards = issue.cards.filter(card => (!direction || card.direction === direction) &&
      (!sources.value || card.source_id === sources.value));
    const dismissed = card => feedbackFor(card.card_id)?.interest === "dismissed";
    cards.sort((a, b) => dismissed(a) - dismissed(b));
    const lead = cards.find(card => card.kind === "regular" && !dismissed(card));
    // 同一张卡继续使用原来的节点，键盘焦点、弹窗返回位置和撤销按钮保持有效。
    const existing = new Map();
    if (previous) {
      const old = new Map(previous.cards.map(card => [card.card_id, card]));
      for (const row of stories.children) {
        const id = row.dataset.cardId;
        if (JSON.stringify(previous.feedback?.[id]) === JSON.stringify(feedbackFor(id))) {
          existing.set(id, {row, card:old.get(id)});
        }
      }
    }
    const rows = cards.map(card => {
      const prior = existing.get(card.card_id);
      if (prior && JSON.stringify(prior.card) === JSON.stringify(card) &&
          prior.row.classList.contains("lead") === (card === lead)) {
        prior.row.classList.remove("left", "right", "single");
        return prior.row;
      }
      return story(card, issue.day, evidence, card === lead,
        feedbackFor(card.card_id), updateDaily, originalCard(card, issue.day), bindRead);
    });
    // 短讯独占一行，前后的普通卡各自配对。
    for (let i = 0; i < rows.length; i++) {
      if (!rows[i].classList.contains("regular")) continue;
      if (rows[i + 1]?.classList.contains("regular")) {
        rows[i].classList.add("left");
        rows[++i].classList.add("right");
      } else rows[i].classList.add("single");
    }
    if (previous) {
      const keep = new Set(rows);
      for (const row of [...stories.children]) if (!keep.has(row)) row.remove();
      rows.forEach((row, i) => {
        if (stories.children[i] !== row) stories.insertBefore(row, stories.children[i] ?? null);
      });
    } else stories.replaceChildren(...rows);
    status.hidden = true;
    if (!cards.length) message("没有符合条件的内容", button("重置筛选", "primary", () => {
      direction = sources.value = "";
      filter();
      tabs.firstChild.focus();
    }));
  }

  async function turn(index, restore, background = false, live = false) {
    const key = ++generation;
    const day = days[index];
    if (!background) {
      clearUndo();
      issue = evidence = null;
      enter.disabled = get("back-library").disabled = true;
      dates.value = day;
      dates.disabled = get("older").disabled = get("newer").disabled = true;
      tasks?.redraw();
      get("date").textContent = day.replaceAll("-", ".");
      get("edition").textContent = "正在读取…";
      get("filters").hidden = status.hidden = true;
      stories.replaceChildren();
    }
    try {
      const loaded = await loadIssue(day, live && background ? evidence : null);
      if (key !== generation) return;
      // 追加过程中仍可滚动、筛选和翻期，替换前才记录实际在读的卡片。
      if (background) restore = position();
      const previous = issue?.day === day ? issue : null;
      [issue, evidence] = loaded;
      for (const card of issue.cards) if (read.has(card.card_id)) delete card.unread;
      for (const [id, saved] of Object.entries(previous?.feedback ?? {})) mergeFeedback(id, saved);
      warn(issue.notice);
      if (day === preparedDay) preparedDay = null;
      const counts = new Map();
      for (const card of issue.cards) counts.set(card.source_id, (counts.get(card.source_id) ?? 0) + 1);
      sources.replaceChildren(new Option("全部来源", ""));
      for (const [id, count] of counts) sources.add(new Option(id + " · " + count, id));
      direction = restore?.direction || "";
      if (restore?.source) sources.value = restore.source;
      if (sources.selectedIndex < 0) sources.selectedIndex = 0;
      get("filters").hidden = false;
      if (directory.parentNode !== get("filters")) get("filters").append(directory, gaps);
      reportCoverage(issue);
      get("edition").textContent = editionLabel(day, issue.cards);
      document.title = day + " · 朝闻道日报";
      filter(live ? previous : null);
      if (restore) {
        const anchor = restore.card && [...stories.children].find(row => row.dataset.cardId === restore.card);
        if (anchor) window.scrollBy(0, anchor.getBoundingClientRect().top - restore.offset);
        else window.scrollTo(0, restore.y);
      }
    } catch (error) {
      if (key !== generation) return;
      if (background) throw error;
      if (day === preparedDay && error.status === 404) {
        // 预备稿正式发布时可能全部排重，或缺少附件。继续阅读最近一期，不补搜。
        if (error.message?.includes("预备稿")) warn(error.message);
        preparedDay = null;
        days.splice(index, 1);
        dates.remove(index);
        if (days.length) return turn(0);
        empty();
        return;
      }
      if (error.code === "stale_library") return report(error);
      get("edition").textContent = "读取失败";
      const lost = error.status === 503;
      const reason = lost ? "资料库不可用，请恢复原目录后重新读取。" : "无法读取本期日报";
      message(reason, button("重新读取", "primary", () => lost ? location.reload() : turn(index)));
    } finally {
      if (key === generation || expired) {
        enter.disabled = get("back-library").disabled = expired;
        dates.disabled = false;
        get("older").disabled = dates.selectedIndex === days.length - 1;
        get("newer").disabled = dates.selectedIndex === 0;
        tasks?.redraw();
      }
    }
  }

  // 按日期恢复而非按下拉框序号，新增一期不改变当前正在读的那一期。
  async function sync(day, {passive = false, live = false} = {}) {
    if (live && passive && days.includes(day)) {
      if (root.hidden && !dates.disabled && dates.value === day) await turn(dates.selectedIndex, null, true, true);
      return;
    }
    const result = await request("/bootstrap");
    if (expired || result.library_epoch !== epoch) throw Object.assign(Error(), {code:"stale_library"});
    if (result.state !== "ready") throw Error();
    settings.append_count = result.settings.append_count;
    settings.directions = result.settings.directions;
    const current = position();
    days.splice(0, days.length, ...(result.issue_days ?? []));
    preparedDay = result.prepared_day;
    // 隔夜页面可以翻到预备稿，轮询不能代替读者取正文。
    if (preparedDay && !days.includes(preparedDay) && (current.day || !passive)) days.unshift(preparedDay);
    dates.replaceChildren(...days.map(d => new Option(d.replaceAll("-", "."), d)));
    if (days.includes(current.day)) dates.value = current.day;
    get("calendar").hidden = !root.hidden || !days.length;
    if (!root.hidden || !days.length || dates.disabled) return;
    get("older").disabled = dates.selectedIndex === days.length - 1;
    get("newer").disabled = dates.selectedIndex === 0;
    if (!current.day || current.day === day) {
      await turn(dates.selectedIndex, current, !!current.day && issue?.day === day, live);
    }
  }

  async function view(job, clear) {
    if (!days.includes(job.day)) await sync(job.day);
    if (expired) return false;
    const index = days.indexOf(job.day);
    if (index < 0) throw Error();
    if (!root.hidden) {
      library.hide();
      switchView(false);
      get("back-library").hidden = false;
    }
    const loaded = () => dates.value === job.day && issue?.day === job.day &&
      issue.cards.some(c => c.card_id === job.first_new_card_id);
    if (!loaded()) await turn(index, position());
    if (expired || !loaded()) throw Error();
    if (clear) {
      direction = sources.value = "";
      filter();
    }
    const card = [...stories.children].find(row => row.dataset.cardId === job.first_new_card_id);
    if (!card) return false;
    stories.querySelector(".fresh")?.classList.remove("fresh");
    card.classList.add("fresh");
    card.tabIndex = -1;
    card.focus({preventScroll:true});
    card.scrollIntoView({block:"start"});
    return true;
  }

  let query = 0;
  async function inspect(id, heading, path, render) {
    const key = ++query;
    const box = dialog(id, heading);
    const content = node("div", "inspection", "正在读取…");
    box.append(content);
    if (!box.open) box.showModal();
    try {
      const result = await request(path);
      if (expired || !box.open || key !== query) return;
      content.replaceChildren();
      render(content, result, box);
    } catch (error) {
      if (key !== query || !box.open) return;
      if (error.code === "stale_library") return report(error);
      content.replaceChildren(node("p", "", error.status ? error.message : "读取失败，请确认本机服务仍在运行。"),
        button("重试", "primary", () => inspect(id, heading, path, render)));
    }
  }

  function showStorage() {
    inspect("space", "空间统计", "/storage" + scope, (content, data) => {
      content.append(node("p", "muted", data.path));
      for (const [key, label] of [["files", "原文、证据与总结"], ["reports", "离线日报"],
        ["database", "数据库"], ["work", "工作文件"], ["free", "磁盘可用空间"]]) {
        const line = node("div", "space-row", label);
        line.append(node("strong", "", libSize(data[key + "_bytes"])));
        content.append(line);
      }
    });
  }

  function showDirectory(onlyGaps) {
    const day = dates.value;
    const path = "/sources" + scope + (day ? "&day=" + encodeURIComponent(day) : "");
    inspect("catalog", "信息源目录", path, (container, data, box) => {
      const content = node("div");
      if (onlyGaps) {
        const missing = node("div", "coverage-missing");
        const rows = (data.coverage ?? []).filter(hasGap);
        missing.append(node("p", "", (data.day || "本期") + (rows.length ? " · 未查完的渠道（北京时间）" : " · 暂无已知缺口。")));
        for (const row of rows) missing.append(coverageRow(row, true));
        const toggle = button("查看全部", "coverage-toggle", () => {
          onlyGaps = !onlyGaps;
          toggle.textContent = onlyGaps ? "查看全部" : "只看缺口";
          container.lastChild.replaceWith(onlyGaps ? missing : content);
        });
        container.append(toggle, missing);
      } else container.append(content);
      content.append(node("p", "muted", (data.day || "暂无日报") + " · 按主出处统计，发现渠道不重复计入。这里显示渠道检查情况，单篇依据见「深入总结」。"));
      const cutoff = data.day && queryCutoff(data);
      if (cutoff) content.append(node("p", "muted",
        "本期最近一次查询截止 " + cutoff + "（北京时间）" +
        (data.coverage?.length ? "\n各渠道的实际覆盖范围和缺口见下方。" : "")));
      for (const item of data.sources) {
        const row = node("div", "source-row");
        const actions = node("div", "source-links");
        const name = item.source_id;
        const title = node("strong", "", name);
        const local = button("本期 " + item.count, "", () => {
          box.close();
          direction = "";
          sources.value = name;
          filter();
          tabs.scrollIntoView({block:"start"});
        });
        local.disabled = !item.count || !issue || day !== issue.day || ![...sources.options].some(o => o.value === name);
        const history = button("历期 " + item.total + " →", "", () => { box.close(); showLibrary(name); });
        history.disabled = !item.total;
        actions.append(title, local, history);
        if (original(item)) actions.append(link("原站 ↗", original(item)));
        const coverage = item.status === "unknown" && item.count ? "未单独扫描此来源" :
          coverageLabel({status:item.status, message:item.message});
        const info = [coverage, timeLabel(item.checked_at),
          item.publishers?.length && "发布者 " + item.publishers.join("、"),
          item.channels?.length && "发现渠道 " + item.channels.join("、")].filter(Boolean);
        row.append(actions, node("div", "muted", info.join(" · ")));
        content.append(row);
      }
      if (!data.sources.length) content.append(node("p", "", "暂无来源记录。"));
      if (data.coverage?.length) {
        const list = node("details", "credits");
        list.append(node("summary", "", "各渠道覆盖与缺口 · 北京时间"));
        const intervals = new Map();
        for (const {channel} of data.coverage) intervals.set(channel, (intervals.get(channel) || 0) + 1);
        for (const item of data.coverage) {
          list.append(coverageRow(item, intervals.get(item.channel) > 1));
        }
        content.append(list);
      }
      if (data.leads?.length) {
        const leads = node("details", "catalog-leads");
        leads.append(node("summary", "", "未核实线索 · 未入刊 " + data.leads.length + " 条"),
          node("p", "muted", "仅列最近的候选。日期和标题来自索引或公告，不能据此判断账号额度。"));
        for (const item of data.leads) {
          const meta = [item.listed_day || "日期待核", item.product, item.source_id, item.phase];
          const line = node("p", "source-row");
          line.append(node("span", "muted", meta.filter(Boolean).join(" · ")), node("br"),
            original(item) ? link(item.title + " ↗", original(item)) : item.title);
          leads.append(line);
        }
        content.append(leads);
      }
    });
  }

  for (const topic of ["", ...topics]) {
    const tab = button(topic || "全部方向", "", () => { direction = topic; filter(); });
    tab.value = topic;
    tabs.append(tab);
  }
  sources.onchange = () => filter();
  for (const day of days) dates.add(new Option(day.replaceAll("-", "."), day));
  dates.onchange = () => turn(dates.selectedIndex);
  get("older").onclick = () => turn(dates.selectedIndex + 1);
  get("newer").onclick = () => turn(dates.selectedIndex - 1);
  tasks = taskPanel({request, settings, epoch, stale:report, sync, view, warn, reportCoverage,
    prepared: () => preparedDay,
    readToday: day => days.includes(day) ? turn(days.indexOf(day)) : sync(day).catch(report),
    displayed: () => !days.length ? null : !dates.disabled && issue?.day === dates.value ? issue : undefined});
  if (location.hash === "#library") showLibrary();
  else if (days.length) await turn(0);
}
