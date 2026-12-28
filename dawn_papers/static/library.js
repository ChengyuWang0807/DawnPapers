function libNode(tag, cls, text) {
  const el = document.createElement(tag);
  el.className = cls;
  if (text != null) el.textContent = text;
  return el;
}

function libButton(label, cls, action) {
  const el = libNode("button", cls, label);
  el.type = "button";
  el.onclick = action;
  return el;
}

const libPaths = {
  favorite: "M5 3h14v18l-7-5-7 5z",
  interested: "M7 10v11H3V10h4l5-7q3-2 3 2l-1 4h5q3 0 2 4l-2 7-2 1H7",
  dismissed: "M7 14V3H3v11h4l5 7q3 2 3-2l-1-4h5q3 0 2-4l-2-7-2-1H7",
  all: "M12 6Q7 2 2 5v14q5-3 10 1 5-4 10-1V5q-5-3-10 1v14",
  download: "M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6",
};

function libIcon(key) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", libPaths[key]);
  svg.append(path);
  return svg;
}

export function feedbackControls(cardId, feedback, onChange) {
  const group = libNode("div", "feedback-controls");
  let current = feedback ?? { card_id: cardId, favorite: false, interest: null,
    field_revisions: { favorite: 0, interest: 0 } };
  function paint() {
    for (const btn of group.children) {
      const active = btn.value === "favorite" ? current.favorite : current.interest === btn.value;
      btn.setAttribute("aria-pressed", String(active));
      btn.title = (active ? "取消" : "") + btn.getAttribute("aria-label");
    }
  }
  for (const [key, label] of [["favorite", "收藏"], ["interested", "感兴趣"], ["dismissed", "不感兴趣"]]) {
    const btn = libButton("", "", async () => {
      const changes = key === "favorite" ? { favorite: !current.favorite }
        : { interest: current.interest === key ? null : key };
      for (const el of group.children) el.disabled = true;
      try {
        current = await onChange(cardId, current, changes);
        paint();
      } catch {
        // 调用方提示错误并按需回读，失败时保留原状态。
      } finally {
        for (const el of group.children) el.disabled = false;
      }
    });
    btn.value = key;
    btn.setAttribute("aria-label", label);
    btn.append(libIcon(key));
    group.append(btn);
  }
  paint();
  return group;
}

export function libSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "未知";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let i = 0;
  while (bytes >= 1024 && i < units.length - 1) { bytes /= 1024; i++; }
  return Number(bytes.toFixed(1)) + " " + units[i];
}

// 仅使用随程序发布的插图，不按外部卡号探测地址。
const illustrations = new Set(["aasist4", "arc", "claude", "espa", "llama", "recurva", "scenecompiler"]);
export function artwork(card) {
  if (card.kind !== "brief" && illustrations.has(card.card_id)) return "/static/art/" + card.card_id + ".png";
}

export function openLibrary({root, request, epoch, topics, days, displayPath, bindRead, onDetail, onLocate, onChange, onError, onStorage}) {
  let view = "all", direction = "", page = 1, position = 0;
  let active = false, sequence = 0, timer;
  const sidebar = libNode("aside", "lib-side");
  const body = libNode("div", "lib-body");
  const slots = libNode("div", "lib-items");
  const stats = libNode("div", "lib-stats");
  const pager = libNode("div", "lib-pages");
  const bottom = libNode("div", "lib-bottom");
  bottom.append(stats, pager);
  const notice = libNode("div", "lib-notice");
  notice.setAttribute("role", "status");
  const heading = libNode("h2", "", "资料库");
  heading.append(libNode("small", "", "LIBRARY"));
  sidebar.append(heading);
  const name = displayPath?.split(/[\\/]/).filter(Boolean).at(-1);
  if (name) {
    const current = libNode("div", "lib-name", name);
    current.title = displayPath;
    sidebar.append(current);
  }
  const views = libNode("div", "lib-views");
  const directions = libNode("div", "lib-directions");
  const labels = { all: "全部资料", favorite: "我的收藏", interested: "感兴趣", dismissed: "不感兴趣" };
  for (const [id, label] of Object.entries(labels)) {
    const btn = libButton(label, "", () => { view = id; clearFilters(); });
    btn.prepend(libIcon(id));
    btn.value = id;
    views.append(btn);
  }
  for (const name of topics) {
    const btn = libButton(name, "", () => { direction = direction === name ? "" : name; refresh(1); });
    btn.value = name;
    directions.append(btn);
  }
  sidebar.append(views, libNode("h3", "", "研究方向"), directions);

  if (onStorage) sidebar.append(libButton("空间统计", "lib-space", onStorage));
  const tools = libNode("div", "lib-offline");
  {
    const message = libNode("div", "lib-saved");
    message.setAttribute("role", "status");
    const open = libButton("打开资料库目录 ↗", "", async () => {
      open.disabled = true;
      try { await request("/setup/open", "POST", {library_epoch: epoch}); }
      catch (error) { if (active) onError(error); }
      finally { open.disabled = false; }
    });
    open.hidden = true;
    const save = libButton("保存离线版", "", async () => {
      save.disabled = true;
      open.hidden = true;
      message.textContent = "正在保存全部已刊日报…";
      try {
        const data = await request("/exports", "POST", {library_epoch: epoch});
        const parts = [];
        if (data.issues) {
          parts.push((data.updated ? "已保存 " : "已是最新，共 ") + data.issues + " 期日报、" + data.notes +
            " 篇总结。双击 reports 里的日报即可阅读。");
        }
        if (data.warnings.length) parts.push(data.warnings.join("、") + " 的部分证据不可用。");
        if (data.failed.length) parts.push(data.failed.join("、") +
          " 未能保存。请检查磁盘空间、权限或同名文件，保留手改稿后重试。");
        message.textContent = parts.join(" ") || "当前还没有日报。";
        open.hidden = false;
      } catch (error) {
        message.textContent = "未能确认保存结果，可重新保存。";
        if (active) onError(error);
      } finally { save.disabled = false; }
    });
    save.title = "保存当前库的全部已刊日报和单篇总结";
    save.prepend(libIcon("download"));
    tools.append(save, message, open);
    sidebar.append(tools);
  }

  const form = libNode("form", "lib-search");
  const search = libNode("input", "");
  search.type = "search";
  search.placeholder = "搜索标题、作者、机构或关键词";
  search.setAttribute("aria-label", "搜索资料库");
  form.append(libIcon("search"), search);
  form.onsubmit = event => { event.preventDefault(); refresh(1); };
  search.oninput = () => {
    clearTimeout(timer);
    sequence++;
    timer = setTimeout(() => refresh(1), 250);
  };
  const filters = libNode("div", "lib-filters");
  const source = libNode("select", "");
  source.setAttribute("aria-label", "主来源");
  source.add(new Option("全部来源", ""));
  const day = libNode("select", "");
  day.setAttribute("aria-label", "收录日");
  day.add(new Option("全部日期", ""));
  const pdf = libNode("input", "");
  pdf.type = "checkbox";
  const label = libNode("label", "");
  label.append(pdf, "仅看本地 PDF");
  // 分类入口始终打开完整列表。分类内仍可叠加条件，返回原卡时保留现场。
  function clearFilters() {
    direction = source.value = day.value = search.value = "";
    pdf.checked = false;
    refresh(1);
  }
  const reset = libButton("重置筛选", "lib-reset", clearFilters);
  const scope = libNode("div", "lib-scope");
  scope.setAttribute("role", "status");
  filters.append(source, day, label, reset);
  filters.onchange = () => refresh(1);
  body.append(form, filters, scope, notice, slots);
  root.replaceChildren(sidebar, body, bottom);

  // 连续标记时先更新各行按钮，等操作停下再合并回读，旧响应不能替换新按钮。
  let saving = 0, edits = 0, recheck = false, conflict = "";
  async function saveFeedback(id, previous, changes) {
    const started = sequence;
    saving++;
    edits++;
    try {
      const saved = await onChange(id, previous, changes);
      const matches = view === "all" || (view === "favorite" ? saved.favorite : saved.interest === view);
      if (active && (started !== sequence || !matches)) recheck = true;
      return saved;
    } catch (error) {
      if (active && error.status === 409 && error.code !== "stale_library") {
        recheck = true;
        conflict = "反馈已变更，请核对最新状态后重选。";
      }
      throw error;
    } finally {
      saving--;
      if (!saving && recheck && !slots.inert) refresh(page, null, true);
    }
  }

  function row(item) {
    const { card, asset_id, url } = item;
    const entry = libNode("article", "lib-row");
    entry.dataset.cardId = card.card_id;
    if (artwork(card)) {
      const img = libNode("img", "lib-art");
      img.alt = "";
      img.onerror = () => img.remove();
      img.src = artwork(card);
      entry.append(img);
    }
    const copy = libNode("div", "lib-copy");
    const title = libButton("", "lib-title", () => onDetail(item));
    const name = card.display_name || card.product || card.original_title?.split(": ")[0];
    if (name) title.append(libNode("strong", "", name));
    title.append(libNode("span", "", card.title));
    const meta = libNode("div", "lib-meta");
    const locate = libButton(item.day.replaceAll("-", ".") + " ↗", "lib-locate", () => onLocate(item));
    locate.title = "打开所在期";
    locate.setAttribute("aria-label", "打开所在期 " + item.day);
    meta.append([card.direction, card.source_id].join(" · ") + " · ", locate);
    copy.append(title, meta);
    entry.append(copy);
    const actions = libNode("div", "lib-actions");
    const doc = libNode("a", "lib-doc");
    if (asset_id && !/[\\/]/.test(asset_id) && ![".", ".."].includes(asset_id)) {
      doc.href = "/assets/" + encodeURIComponent(asset_id) + "?epoch=" + encodeURIComponent(epoch);
      doc.textContent = "PDF";
    } else if (/^https?:\/\//i.test(url)) {
      doc.href = url;
      doc.textContent = "原文 ↗";
    }
    if (doc.href) {
      doc.target = "_blank";
      doc.rel = "noopener noreferrer";
      actions.append(doc);
    }
    actions.append(feedbackControls(card.card_id, item.feedback, saveFeedback));
    entry.append(actions);
    bindRead?.(card, entry);
    return entry;
  }

  function navigate(target) {
    refresh(target, Math.max(0, window.scrollY + body.getBoundingClientRect().top - 10));
  }

  function display(result, conditions) {
    page = result.page;
    const selectedFilters = [conditions.direction, conditions.source_id, conditions.day,
      conditions.pdf && "仅本地 PDF", conditions.q && "「" + conditions.q + "」"].filter(Boolean);
    scope.hidden = !selectedFilters.length && view === "all";
    scope.textContent = [labels[view], ...selectedFilters, "共 " + result.total + " 条"].join(" · ");
    const selected = source.value;
    source.replaceChildren(new Option("全部来源", ""), ...result.sources.map(id => new Option(id, id)));
    if (selected && !result.sources.includes(selected)) source.add(new Option(selected, selected));
    source.value = selected;
    slots.replaceChildren(...result.items.map(row));
    if (!result.total) {
      const empty = {
        all: "资料库为空，生成日报后可在这里查找。",
        favorite: "还没有收藏。点击卡片上的收藏按钮即可保存。",
        interested: "还没有标记为感兴趣的资料。",
        dismissed: "还没有标记为不感兴趣的资料。",
      };
      slots.append(libNode("p", "lib-empty", selectedFilters.length
        ? "没有匹配的资料，请调整或重置筛选。" : empty[view]));
    }
    stats.textContent = "匹配 " + result.total + " 条 · " + result.pdf_count +
      " 份 PDF · 附件 " + libSize(result.attachment_bytes);
    stats.append(libNode("small", "", "按全部匹配结果统计，PDF 和证据图按文件去重。"));
    const pages = Math.max(1, Math.ceil(result.total / result.page_size));
    pager.replaceChildren();
    if (pages <= 1) return;
    const previous = libButton("‹", "", () => navigate(page - 1));
    previous.disabled = page === 1;
    previous.setAttribute("aria-label", "上一页");
    pager.append(previous);
    const start = Math.max(1, Math.min(page - 2, pages - 4));
    for (let n = start; n <= Math.min(start + 4, pages); n++) {
      const btn = libButton(n, "", () => navigate(n));
      if (n === page) btn.setAttribute("aria-current", "page");
      pager.append(btn);
    }
    const next = libButton("›", "", () => navigate(page + 1));
    next.disabled = page === pages;
    next.setAttribute("aria-label", "下一页");
    pager.append(next);
  }

  async function refresh(target, scroll = null, quiet = false) {
    if (!active) return;
    const stamp = edits;
    const version = ++sequence;
    const outdated = () => version !== sequence || (quiet && stamp !== edits);
    if (quiet && slots.childElementCount > 1) {
      await new Promise(resolve => setTimeout(resolve, 550));
      if (outdated()) return;
    }
    for (const btn of views.children) btn.setAttribute("aria-pressed", String(btn.value === view));
    for (const btn of directions.children) btn.setAttribute("aria-pressed", String(btn.value === direction));
    const params = new URLSearchParams({ epoch, page: target, view });
    const cond = { q: search.value.trim(), direction, source_id: source.value, day: day.value, pdf: pdf.checked ? "1" : "" };
    for (const [key, value] of Object.entries(cond)) if (value) params.set(key, value);
    if (!quiet) {
      clearTimeout(timer);
      recheck = false;
      conflict = "";
      scope.hidden = true;
      notice.textContent = "正在检索…";
      slots.inert = pager.inert = true;
    }
    try {
      const data = await request("/library?" + params);
      // 按下后到松开前仍需保持原行位置，避免指针落在另一张卡片上。
      while (quiet && !outdated() && slots.matches(":active")) {
        await new Promise(resolve => setTimeout(resolve, 80));
      }
      if (outdated()) return;
      if (quiet) recheck = false;
      display(data, cond);
      notice.textContent = conflict;
      conflict = "";
      if (scroll !== null) window.scrollTo(0, scroll);
    } catch (error) {
      if (outdated()) return;
      if (quiet) return onError(error);
      slots.replaceChildren(libNode("p", "lib-empty", "无法读取资料库。"),
        libButton("重新读取", "lib-retry", () => refresh(target)));
      stats.replaceChildren();
      pager.replaceChildren();
      notice.textContent = "";
      onError(error);
    } finally {
      if (!quiet && version === sequence) {
        slots.inert = pager.inert = false;
        if (!saving && recheck) refresh(page, null, true);
      }
    }
  }

  return {
    show(sourceId) {
      active = true;
      tools.hidden = !days.length;
      const selectedDay = day.value;
      day.replaceChildren(new Option("全部日期", ""), ...days.map(d => new Option(d, d)));
      day.value = selectedDay;
      if (sourceId) {
        view = "all";
        direction = search.value = day.value = "";
        pdf.checked = false;
        source.replaceChildren(new Option(sourceId, sourceId));
        position = 0;
        page = 1;
      }
      const y = position;
      if (!y) window.scrollTo(0, 0);
      return refresh(page, y);
    },
    hide() { position = window.scrollY; active = false; sequence++; clearTimeout(timer); },
  };
}
