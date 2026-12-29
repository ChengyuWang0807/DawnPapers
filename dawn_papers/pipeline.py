"""收集、筛选、核验和出刊共用同一条路径。网页和命令行只负责提交任务。"""

from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from . import ai, artifacts, collect, evidence, publication, reading
from .jobs import Stopped
from .service import SetupError


def _record(task, result, stage):
    if result.get("warning"):
        task.warning(result["warning"])
    # 无 usage 表示未发起请求（如复用正文），空字典表示已请求但用量未知。
    if "usage" not in result:
        return
    raw = result["usage"] if isinstance(result["usage"], dict) else {}
    fields = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens", "total_tokens")
    counts = {k: raw[k] for k in fields if type(raw.get(k)) is int and raw[k] >= 0}
    total = counts.pop("total_tokens", None)
    # 每次先合计再累加，缓存与推理只作明细。实报合计不能小于任一已知项。
    parts = [counts[k] for k in ("input_tokens", "output_tokens") if k in counts]
    if len(parts) == 2:
        total = sum(parts)
    elif total is not None and total < sum(parts):
        total = None
    reported = total is not None or bool(parts)
    tokens = total if total is not None else sum(parts)

    usage = dict(task.job["usage"])
    # 历史行若未记录写卡次数，当前重试不足以确定全部次数。
    if stage == "write" and "write_calls" in usage:
        usage["write_calls"] += 1
    if "calls" in usage:
        usage["calls"] += 1
        usage["missing_calls"] += int(total is None)
        usage[stage + "_tokens"] += tokens
        key = stage + "_reported"
        usage[key] = usage.get(key, 0) + int(reported)
        usage["total_tokens"] += tokens
    elif reported:
        # 旧任务重试只累加已知用量，不反推历史调用次数和阶段。
        previous = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        usage["total_tokens"] = max(previous, usage.get("total_tokens", 0)) + tokens
    for key, value in counts.items():
        usage[key] = usage.get(key, 0) + value
    task.update(usage=usage)


def _shortlist(rows, count):
    """限制同作品反复占位，给论文、工程、模型和产品消息都留下进入精排的机会。"""
    first, rest, excess = [], [], []
    works, pairs = set(), set()
    briefs = 0
    for row in rows:
        if row["work_id"] in works:
            continue
        works.add(row["work_id"])
        if row.get("kind") == "brief":
            briefs += 1
            # 短讯只可刊三条，多留一条做比较。普通素材不足时仍可比较其余公告。
            if briefs > 4:
                excess.append(row)
                continue
        pair = row["material"], row.get("direction")
        (rest if pair in pairs else first).append(row)
        pairs.add(pair)
    return (first + rest + excess)[:count]


def _queries(context):
    if context["topic"]:
        from .lookup import _queries as public_queries
        return public_queries(context["topic"])[0]
    phrases = {
        "模型架构": "large language model architecture",
        "模型训练": "language model self improvement",
        "模型推理": "efficient LLM inference", "AI Infra": "LLM serving",
        "Agent": "agent harness", "上下文工程": "context engineering",
        "多模态": "multimodal reasoning", "具身智能": "vision language action",
        "AI 产品": "AI coding assistant",
    }
    recent = [f["direction"] for f in context["feedback"] if f.get("interest") == "interested"]
    enabled = context["directions"]
    return [phrases[d] for d in dict.fromkeys(recent + enabled) if d in enabled and d in phrases][:3]


def _eligible(item, now, *, pending=False):
    # 榜单时间只用于允许候选进核验。出版时一律用原文的实际版本时间。
    stamp = _time(item)
    if pending and item.get("material") == "paper" and not item.get("version"):
        stamp = item.get("listed_at") or item.get("updated_at") or stamp
    if not stamp:
        return True
    try:
        instant = datetime.fromisoformat(stamp)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=now.tzinfo)
        age = now - instant
        # 限时预告只在发布后的首日推荐。旧原帖仍可回查，不据时间推断是否已兑现。
        if item.get("source_id") == "X" and item.get("phase") in ("预告", "进行中", "兑现及预告"):
            return timedelta(0) <= age <= timedelta(hours=24)
        return timedelta(0) <= age <= timedelta(days=30)
    except (ValueError, TypeError):
        return False


def _older(item, previous_times):
    # 仅按已确认的时间拦截倒序版本。未定版的论文仍需核对实际修订时间。
    if item["material"] == "paper" and not item.get("version"):
        return False
    prior = previous_times.get(item["work_id"])
    stamp = item.get("event_at") or item.get("published_at")
    return bool(stamp and prior and datetime.fromisoformat(stamp) < datetime.fromisoformat(prior))


def _time(item):
    for field in ("event_at", "published_at", "updated_at", "listed_at", "listed_day"):
        if item.get(field):
            return item[field]
    return ""


class Editor:
    def __init__(self, task):
        self.task = task
        self.attempted = set()
        self.seen = set()
        self.touched = False
        self.export_pending = False
        self.failed_checks = Counter()
        self.model_failure = None
        self.empty_reason = ""
        self.delta = 0
        self.queries = []
        self.append = task.job["action"] == "append"
        self.draft = task.job["draft"]
        self.day = task.day
        self.context = {}
        self.pool = []

    def read(self):
        task = self.task
        task.failure_stage = "library"
        with task.transaction() as (db, folder, lib):
            snap = publication.snapshot(db, self.day)
            rows = publication.pool(db, self.day, used=snap["used"])
            self.used = set(snap["used"])
            self.previous_times = snap["previous_times"]
            self.pool = [row for row in rows if _eligible(row, task.clock(), pending=True)
                         and not _older(row, self.previous_times)]
            terms, paper_only = [""], False
            if task.job["topic"]:
                from .lookup import _queries as public_queries, local_phrases
                terms, paper_only = public_queries(task.job["topic"])
                terms = local_phrases(terms)
            self.paper_only = paper_only
            self.reset = collect.reset_scope(terms[0]) if task.job.get("brief_target") else ()
            if self.reset:
                # 先严格核对产品范围，避免英文原帖因中文主题词而掉出候选。
                self.pool = [i for i in self.pool if i["kind"] == "brief" and collect.reset_match(i, self.reset)]
                # 范围已经按产品和重置语义筛过，避免同一英文词形在粗排时再次漏选。
                terms.extend(["reset", "resets", "resetting", "重置", "额度刷新", "配额刷新"])
            if paper_only:
                self.pool = [row for row in self.pool if row["material"] == "paper"]
            self.cursors = snap["cursors"]
            self.original = snap["issue"]
            self.context = dict(day=self.day, directions=lib.settings["directions"],
                                research_preference=lib.settings["research_preference"],
                                feedback=snap["feedback"], topic=terms[0], topic_aliases=terms[1:],
                                target=task.remaining,
                                allow_briefs=bool(self.reset or (not self.append and "AI 产品" in lib.settings["directions"])))
            self.directory = folder
            self.previous = snap["previous"]
            saved = (self.original or {}).get("cards", [])
            if self.draft:
                pending = publication._draft(db, self.day)["entries"]
                saved = saved + [e["card"] for e in pending]
                self.used.update(e for card in saved for e in card["event_ids"])
                self.pool = [c for c in self.pool if c["event_id"] not in self.used]
            self.brief_count = sum(c["kind"] == "brief" for c in saved)
            self.brief_ids = {c["card_id"] for c in saved if c["kind"] == "brief"}
        self.seen.update(i["event_id"] for i in self.pool)

    def _backfill(self, coverage):
        # 只在真实常规频道完成后补查。上次回查的局部缺口不会伪装成连续游标。
        if not any(c["channel"] == "HF Papers 日榜" for c in coverage):
            return [], []
        task = self.task
        with task.transaction() as (db, _, _):
            if db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='publication_scans'").fetchone():
                after = (task.clock().date() - timedelta(days=6)).isoformat()
                if db.execute("SELECT 1 FROM publication_scans WHERE day>=? AND targeted=0 AND "
                              "json_extract(body,'$.channel') LIKE '回查 · %' AND "
                              "json_extract(body,'$.status')<>'failed' LIMIT 1", (after,)).fetchone():
                    return [], []
        task.update(stage="补查近一个月的公开资料", message="")
        with task.measure("collect"):
            return collect.backfill(now=task.clock(), cursors=self.cursors, progress=task.progress,
                                    cancelled=task.cancelled)

    def scan(self, queries):
        task = self.task
        task.failure_stage = "collect"
        task.update(stage="补搜公开来源" if queries else "采集公开来源", message="")
        with task.measure("collect"):
            batch, coverage = collect.fetch(now=task.clock(), cursors=self.cursors,
                                            queries=queries, progress=task.progress, cancelled=task.cancelled,
                                            paper_only=bool(queries and self.paper_only))
        if not queries and not task.cancelled():
            extra, more = self._backfill(coverage)
            batch = collect._merge(batch + extra) if extra else batch
            coverage = coverage + more
        rows, skipped = artifacts.prepare(batch, task.clock())
        if skipped:
            task.warning(f"{skipped} 条候选缺少有效出处或元数据，已跳过。")
        with task.transaction(write=True) as (db, _, _):
            publication.remember(db, self.day, rows, coverage, targeted=bool(queries))
            task.job["coverage"] = publication._coverage(task.job["coverage"], coverage)
        self.read()
        task.update(found=len(self.seen))

    def _already_seen(self, paper):
        return (artifacts.identify(paper)["event_id"] in self.used
                or _older(paper, self.previous_times))

    def verify(self, row):
        task = self.task
        task.failure_stage = "verify"
        if task.cancelled():
            raise Stopped
        if artifacts.reusable(self.directory, row):
            return row
        item = {k: v for k, v in row.items() if k not in ("evidence", "assets", "written")}
        try:
            with TemporaryDirectory(prefix="dawn-evidence-") as root:
                temp = Path(root).resolve()
                with task.measure("verify"):
                    result = evidence.verify(item, temp, cancelled=task.cancelled, already_seen=self._already_seen)
                if result is None:
                    with task.transaction(write=True) as (db, _, _):
                        publication.forget_pending(db, self.day, row["event_id"])
                    return None
                refs, assets = result
                if not refs or not _eligible(item, task.clock()):
                    raise ValueError("未能核实原文或不在本期范围。")
                if item["material"] == "paper" and not assets:
                    raise ValueError("缺少可用的 PDF。")
                with task.transaction(write=True) as (db, directory, _):
                    item, refs, assets = artifacts.verified_ids(item, refs, assets)
                    if row["event_id"] != item["event_id"]:
                        publication.forget_pending(db, self.day, row["event_id"])
                        # 正式版本可能变更事件编号，和候选缓存一起提交新的续写编号。
                        for queued in task.job.get("resume_items", []):
                            if queued[0] == row["event_id"]:
                                queued[0] = item["event_id"]
                        order = task.job.get("resume_order", [])
                        if row["event_id"] in order:
                            order[order.index(row["event_id"])] = item["event_id"]
                    if item["event_id"] in self.used or _older(item, self.previous_times):
                        return None
                    if item["kind"] == "regular":
                        self.attempted.add(item["event_id"])
                    published = artifacts.archive(directory, temp, item, assets)
                    item.update(evidence=refs, assets=published, verification="verified")
                    if not artifacts.reusable(directory, item):
                        raise ValueError("原文或证据格式无效。")
                    publication.remember(db, self.day, [item], [])
            return item
        except (OSError, ValueError, KeyError, TypeError, TimeoutError):
            self.failed_checks["verify"] += 1
            return None
        finally:
            task.update(checked=task.job["checked"] + 1)

    def _brief_available(self, row):
        return self.brief_count < 3 or self.previous.get(row["work_id"]) in self.brief_ids

    def briefs(self):
        if not self.context["allow_briefs"]:
            return
        task = self.task
        pending = [i for i in self.pool if i.get("kind") == "brief" and not i.get("evidence")
                   and self._brief_available(i)]
        pending.sort(key=_time, reverse=True)
        # 同时检查产品权益的原始消息和状态更新，避免大量故障公告挤掉产品消息。
        news = [i for i in pending if not i["source_id"].endswith("Status")]
        status = [i for i in pending if i["source_id"].endswith("Status")]
        originals = [i for i in news if i["source_id"] == "X"]
        official = [i for i in news if i["source_id"] != "X"]
        # 官方发布日志可复用采集刚读取的正文，避免再次联网。
        pending = evidence.post_batch(originals) + official[:8] + status[:3]
        if pending:
            task.update(stage="核对产品公告", message="", total=task.job["total"] + len(pending))
            for item in pending:
                self.verify(item)
            self.read()

    def publish(self, complete):
        task = self.task
        task.failure_stage = "save"
        entries, cached = [], []
        for item, written in complete:
            try:
                entry = artifacts.entry(item, written)
            except (KeyError, ValueError, TypeError):
                self.failed_checks["write"] += 1
                continue
            try:
                publication._validate(entry, self.day)
            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                self.failed_checks["write"] += 1
                continue
            entries.append(entry)
            cached.append(dict(item, written=written))
        with task.transaction(write=True) as (db, directory, _):
            publication.remember(db, self.day, cached, [])
            result = publication.publish(db, directory, self.day, entries, task.job["coverage"],
                                         append=self.append, draft=self.draft, limit=task.remaining,
                                         order=task.job.get("resume_order"))
            if not result["changed"]:
                return
            task.job["saved"] += result["saved"]
            task.job["briefs"] += result["briefs"]
            if not task.job["first_new_card_id"]:
                task.job["first_new_card_id"] = result["first_new_card_id"]
            if self.draft:
                task.job["pdf_count"] += sum(1 for e in entries[:result["saved"]] if e["assets"])
            else:
                task.job["published_revision"] = result["revision"]
                before = {c["card_id"] for c in (self.original or {}).get("cards", [])}
                self.original = reading.read_issue(db, directory, self.day)
                task.job["pdf_count"] += sum(1 for e in entries if e["assets"]
                                               and e["card"]["card_id"] not in before
                                               and any(c["card_id"] == e["card"]["card_id"]
                                                       for c in self.original["cards"]))
            self.brief_count += result["briefs"]
            self.used.update(e for entry in entries for e in entry["card"]["event_ids"])
            self.touched = True
            self.delta += result["saved"] + result["briefs"]
        self.export_pending = not self.draft

    def export(self):
        task = self.task
        try:
            task.update(stage="保存离线日报和单篇总结", message="")
        except Stopped:
            # 显式停止时只导出已提交的正文。export 会重新核对当前资料库身份。
            task.manager.export(task.epoch, self.day)
            return
        try:
            export = task.manager.export(task.epoch, self.day)
            if export["failed"] or export["warnings"]:
                task.warning("正文已保存，部分离线文件需要在资料库中重新导出。")
        except SetupError:
            task.warning("正文已保存，离线副本未完成，请从资料库重新导出。")

    def compose(self, items, *, resume=False):
        task = self.task
        pending = list(items)
        # 一轮精排里，同一原始出处合写一次。来源按首个入选位置处理，组内沿用精排顺序。
        # 单条模式只影响正式刊。未公开的预备稿无需为提前展示多次调用模型。
        by_source = not task.job["write_one_by_one"]
        order = task.job.get("resume_order", [])
        if by_source:
            groups = {}
            for item in pending:
                groups.setdefault(item["source_id"], []).append(item)
            if not resume and (len(groups) > 1 or order):
                # 只留本轮事件编号，补入后续来源时恢复精排交错顺序。重试沿用同一份次序。
                task.update(resume_order=[i["event_id"] for i in pending] if len(groups) > 1 else [])
            pending = [item for group in groups.values() for item in group]

        def remaining_ids(rows):
            return [[i["event_id"], i["direction"]] for i in rows]

        while pending:
            batch = []
            need = task.remaining
            source = pending[0]["source_id"]
            while pending and pending[0]["source_id"] == source and (by_source or not batch):
                item = pending.pop(0)
                if item["kind"] == "brief":
                    updating = self.previous.get(item["work_id"]) in self.brief_ids
                    queued = sum(i["kind"] == "brief" for i in batch)
                    if self.reset and task.job["briefs"] + queued >= task.job["brief_target"]:
                        continue
                    if updating or self.brief_count + queued < 3:
                        batch.append(item)
                elif need:
                    batch.append(item)
                    need -= 1
            if not batch:
                # 某来源的普通卡已满时，后面的来源仍可能有符合条件的产品短讯。
                task.update(resume_items=remaining_ids(pending))
                continue
            checked = []
            new_checks = sum(not artifacts.reusable(self.directory, i) for i in batch)
            task.update(stage="核验原文", message="", resume_items=remaining_ids(batch + pending),
                        total=task.job["total"] + new_checks)
            for item in batch:
                self.attempted.add(item["event_id"])
                verified = self.verify(item)
                if verified:
                    checked.append(verified)
            if not checked:
                task.update(resume_items=remaining_ids(pending))
                continue
            # 只记录待写的编号与方向。正文、偏好和模型输入不复制到进度里。
            task.failure_stage = "write"
            task.update(stage=f"{source} · 根据原文写卡", message="", resume_items=remaining_ids(checked + pending))
            writing = dict(self.context, target=len(checked), retry=task.job["attempt"] > 1)
            with task.measure("write"):
                results = ai.write_cards(checked, writing, progress=task.progress, cancelled=task.cancelled)
            _record(task, results, "write")
            cards = {c["event_ids"][0]: c for c in results["cards"] if c.get("event_ids")}
            interrupted = results.get("outcome") == "fallback"
            if not interrupted and len(checked) > len(cards):
                self.failed_checks["write"] += len(checked) - len(cards)
            if cards:
                task.update(stage="保存卡片", message="")
                self.publish([(i, cards[i["event_id"]]) for i in checked if i["event_id"] in cards])
            if interrupted:
                self.model_failure = "write"
                break
            task.update(resume_items=remaining_ids(pending))

    def candidates(self):
        self.task.failure_stage = "select"
        self.context["target"] = self.task.remaining
        rows = [c for c in self.pool if c["event_id"] not in self.attempted
                and (self.task.remaining or c["kind"] == "brief")]
        return ai.rank([i for i in rows if i["kind"] != "brief" or self._brief_available(i)], self.context)

    def select(self):
        task = self.task
        ranked = self.candidates()
        if not ranked:
            return
        task.update(stage="筛选候选", message="")
        choices = _shortlist(ranked, max(20, task.remaining * 2))
        by_id = {i["event_id"]: i for i in choices}
        with task.measure("select"):
            result = ai.select(choices, self.context, progress=task.progress, cancelled=task.cancelled)
        _record(task, result, "select")
        self.queries = result.get("queries") or self.queries
        if result["outcome"] == "fallback":
            self.model_failure = "select"
        if result.get("reason"):
            self.empty_reason = result["reason"]
        items = []
        for chosen in result["selected"]:
            item = by_id[chosen["event_id"]]
            items.append(dict(item, direction=chosen.get("direction") or item["direction"]))
        self.attempted.update(by_id)
        self.compose(items)
        if task.remaining and not self.model_failure:
            # compose 按剩余缺额依次尝试候补。
            self.compose([by_id[key] for key in result.get("alternates", []) if key in by_id])
        self.read()

    def _fulfilled(self):
        job = self.task.job
        if self.reset:
            return job["briefs"] >= job["brief_target"]
        return not self.task.remaining and bool(job["saved"] or job["briefs"])

    def run(self):
        task = self.task
        self.read()
        if task.job["attempt"] > 1 and self.original and not self.draft:
            # 上次也许在数据库提交后、写入离线副本前退出。补导不再调用模型。
            self.export_pending = True
            if self._fulfilled():
                return "done", "已核对上次保存的内容及离线副本。"
        task.update(found=len(self.seen))
        pending = task.job.get("resume_items")
        if pending:
            # 重试会重新过滤已刊内容、失效附件及不符合当前偏好的条目。
            by_id = {i["event_id"]: i for i in self.candidates()}
            task.update(stage="继续上次已选的内容", message="")
            self.compose([dict(by_id[key], direction=direction) for key, direction in pending if key in by_id],
                         resume=True)
            self.read()
            if not self.model_failure and self._fulfilled():
                return "done", "已继续完成上次选中的内容。"
        if self.reset and not self.model_failure:
            self.scan(_queries(self.context))
            self.briefs()
        elif not self.append and not self.model_failure and not pending:
            covered = task.job["coverage"]
            reuse = (task.job["attempt"] > 1 and task.job["saved"] and covered and
                     not any(c["status"] == "failed" for c in covered) and
                     sum(i["kind"] == "regular" for i in self.candidates()) >= task.remaining)
            if not reuse:
                self.scan([])
                self.briefs()
        if not self.model_failure and (self.append or task.job["attempt"] > 1):
            ready = [i for i in self.candidates() if i.get("written")
                     and artifacts.reusable(self.directory, i)]
            if ready and task.remaining:
                self.compose(ready[:task.remaining])
                self.read()
        if not self.model_failure:
            self.select()
        # 在本期仍有其他未选候选时，先用本地资料补缺；一次操作最多一轮联网定向补搜。
        if task.remaining and not self.model_failure and self.candidates():
            self.select()
        if task.remaining and not self.model_failure:
            if not self.queries and not self.context["topic"]:
                task.failure_stage = "select"
                task.update(stage="拟定补搜词", message="")
                with task.measure("select"):
                    empty = ai.select([], self.context, progress=task.progress, cancelled=task.cancelled)
                _record(task, empty, "select")
                self.queries = empty.get("queries")
                if empty["outcome"] == "fallback":
                    self.model_failure = "select"
            if not self.model_failure:
                terms = _queries(self.context) if self.context["topic"] else self.queries or _queries(self.context)
                if terms:
                    self.scan(terms[:3])
                    self.select()
        if task.job["coverage"] and not self.touched and self.original:
            self.publish([])
        if self.failed_checks:
            task.warning(f"{self.failed_checks.total()} 条原文或正文未通过核验，未刊出。")
        if task.cancelled():
            raise Stopped
        if self.draft and self.touched:
            task.update(first_new_card_id=None)
        coverage = task.job["coverage"]
        outages = [r for r in coverage if r["status"] == "failed"]
        missing = {r["channel"] for r in coverage if r["status"] in ("failed", "partial") or r["gaps"]}
        if missing:
            task.warning(f"本次有 {len(missing)} 个渠道未查完，详情见来源进度。")
        if self.model_failure and (not self._fulfilled() or not self.delta):
            task.failure_stage = self.model_failure
            return "failed", "已保留核实过的资料，重试只补本次缺额。"
        if self.failed_checks and (task.remaining or self.reset):
            task.failure_stage = self.failed_checks.most_common(1)[0][0]
        elif outages:
            task.failure_stage = "collect"
        if task.remaining and (outages or self.failed_checks):
            return "failed", "部分来源或原文暂不可用，可重试补齐本次缺额。"
        if task.remaining:
            return "done", self.empty_reason or "本次没有更多符合要求且可核实的内容。"
        if self.reset:
            if self.delta:
                return "done", "已按原文保存产品短讯，个人额度请在用量页确认。"
            if self.failed_checks:
                return "failed", "部分原文未能核实，可重试核对重置消息。"
            if outages and len(outages) == len(coverage):
                return "failed", "重置消息来源暂不可用，暂时无法核实。个人额度请在用量页确认。"
            if self.brief_count >= 3:
                return "done", "本期已有 3 条产品短讯，可在信息源目录核对其他线索。"
            if missing or not coverage:
                return "done", "本次未查到可新增的重置公告，仍有渠道暂时无法核实。个人额度请在用量页确认。"
            return "done", "已查渠道中未发现可新增的重置公告，原文待核的线索可在信息源目录查看。"
        if not self.delta:
            if outages and len(outages) == len(coverage):
                return "failed", "暂时无法连接公开来源，原日报已保留。"
            return "done", "已检查今日日报，原有正文保留。可通过追加查看其他候选。"
        return "done", "已准备次日日报。" if self.draft else "内容已保存，可以阅读。"


def generate(task):
    editor = Editor(task)
    try:
        result = editor.run()
        # 已经失败时保留原环节，收尾导出不改变诊断。
        if result[0] == "done":
            task.failure_stage = "export" if editor.export_pending else None
        return result
    finally:
        # 网页直接读每次提交的版本。整期 HTML 和单篇总结在本次结束时统一导出。
        if editor.export_pending:
            editor.export()
