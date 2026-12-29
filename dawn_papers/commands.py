"""对话工具使用的本地命令。查询不做追加，修改只使用显式参数。"""

from pathlib import Path
import os
import sys
from uuid import uuid4

from . import jobs, reading, service, store


def _number(text):
    import argparse
    try:
        number = int(text)
        if 1 <= number <= store.MAX_BATCH_COUNT:
            return number
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(f"请填写 1 到 {store.MAX_BATCH_COUNT} 的整数。")


def register(commands):
    for name, description in [
        ("open", "无控制台启动或复用当前服务并打开网页"), ("stop", "安全停止桌面服务"),
        ("status", "查看当前资料库、日期和最近任务"), ("generate", "生成或检查今日日报"),
        ("export", "保存当前库的离线日报和单篇总结"), ("scheduled", "已启用计划的内部到期检查"),
    ]:
        commands.add_parser(name, help=description)
    for operation in ("retry", "cancel"):
        p = commands.add_parser(operation, help="重试原任务" if operation == "retry" else "停止指定任务")
        p.add_argument("job_id")
    latest = commands.add_parser("read", help="阅读一期已刊内容或定位一张卡片")
    latest.add_argument("--day", help="日期 YYYY-MM-DD，默认最近一期")
    latest.add_argument("--card", help="已刊卡片编号。可省略日期")
    local = commands.add_parser("search", help="仅搜索当前库的已刊内容")
    local.add_argument("text", nargs="?", default="")
    local.add_argument("--day")
    local.add_argument("--direction", choices=store.DEFAULTS["directions"])
    local.add_argument("--view", choices=("all", "favorite", "interested", "dismissed"), default="all")
    local.add_argument("--pdf", action="store_true")
    local.add_argument("--page", type=int, default=1)
    for name, description in [("lookup", "按主题公开检索，不写库"), ("append", "只给今天追加内容")]:
        p = commands.add_parser(name, help=description, allow_abbrev=False)
        if name == "lookup":
            p.add_argument("topic")
        else:
            p.add_argument("--topic", help="本次临时主题，可以跨方向")
        p.add_argument("--count", type=_number, default=5 if name == "lookup" else None,
                       help=f"本次目标条数，1～{store.MAX_BATCH_COUNT}")
    recovery = commands.add_parser("verify-copy", allow_abbrev=False,
                                   help="仅诊断当前正式库的异常退出，校验独立副本，原库无改动")
    recovery.add_argument("output_parent", type=Path, help="已存在的库外输出目录")
    legacy = commands.add_parser("import-feedback", allow_abbrev=False,
                                 help="预览旧试刊标记，仅 --apply 写入同编号未标记字段")
    legacy.add_argument("file", type=Path)
    legacy.add_argument("--apply", action="store_true")
    preference = commands.add_parser("preference", allow_abbrev=False,
                                     help="查看、设置或清空本库长期研究偏好")
    changes = preference.add_mutually_exclusive_group()
    changes.add_argument("--set", metavar="TEXT", help="明确替换本库长期偏好，- 从标准输入读取")
    changes.add_argument("--clear", action="store_true")


def _card_info(db, directory, day, issue, card):
    from .offline import _note_path
    refs = {ref["evidence_id"]: ref for ref in issue["evidence"]}
    evidence = []
    for key in card["evidence_ids"]:
        ref = refs[key].copy()
        for field in ("asset_id", "preview_id"):
            if ref.get(field):
                opened = reading.read_asset(db, directory, ref[field])
                if opened:
                    with opened[0] as stream:
                        ref["pdf" if field == "asset_id" else "preview"] = str(stream.name)
        evidence.append(ref)
    path = directory / _note_path(card["card_id"])
    return dict(day=day, card=card, evidence=evidence,
                summary_path=str(path) if path.is_file() and path.resolve().is_relative_to(directory) else None)


def _read(manager, epoch, day, key):
    if day is not None and not reading._valid_day(day) or key is not None and not reading._valid_id(key):
        raise service.SetupError("invalid_input")
    if day is None or day == manager.today():
        manager.release(epoch)
    with manager.library(epoch) as (db, directory, lib):
        for date in lib.issue_days:
            if day and day != date:
                continue
            issue = reading.read_issue(db, directory, date)
            if key:
                for card in issue["cards"]:
                    if card["card_id"] == key:
                        return _card_info(db, directory, date, issue, card)
                continue
            refs = {r["evidence_id"]: r["url"] for r in issue["evidence"]}
            fields = ("card_id", "title", "summary", "original_title", "kind", "source_id", "direction",
                      "event_at", "phase", "date_precision", "tags")
            cards = [dict({k: c[k] for k in fields if k in c}, url=refs[c["evidence_ids"][0]])
                     for c in issue["cards"]]
            return dict(day=date, revision=issue["revision"], cards=cards)
    raise service.SetupError("not_found")


def execute(args):
    cmd = args.command
    config = getattr(args, "config", None)
    if config is None:
        from .upgrader import is_switching
        if is_switching(Path(os.environ["LOCALAPPDATA"]) / "DawnPapers"):
            raise service.SetupError("operation_conflict", "程序正在更新，请稍后再试。")
    if cmd == "open":
        from .desktop import launch
        return {"url": launch(config_dir=config)}
    if cmd == "stop":
        from .desktop import stop
        return {"stopped": bool(stop(config_dir=config))}
    if cmd == "lookup":
        from .lookup import search
        try:
            return search(args.topic, now=jobs.now(), count=args.count)
        except ValueError as exc:
            raise service.SetupError("invalid_input", "请用简短的公开主题词进行检索。") from exc
    svc = service.SetupService(config or Path(os.environ["LOCALAPPDATA"]) / "DawnPapers",
                               None, official=config is None)
    manager = jobs.Jobs(svc)
    if cmd == "scheduled":
        from .scheduled import check_due
        return {"ran": len(check_due(manager))}
    if cmd == "verify-copy":
        if not svc.official:
            raise service.SetupError("forbidden", "体验配置不执行正式库诊断。")
        location = svc._location()
        if not location:
            raise service.SetupError("unavailable")
        target = svc.verify_recovery(location["library_epoch"], args.output_parent.absolute())
        return dict(verified=str(target), message="已校验异常中止的数据库副本。未替换原件或更改关联。")
    state = manager.bootstrap()
    if state["state"] != "ready":
        if cmd == "status":
            return {"state": state["state"], "message": state.get("message") or "请先打开朝闻道选择资料库。"}
        raise service.SetupError("unavailable", state.get("message") or "请先打开朝闻道选择资料库。")
    epoch = state["library_epoch"]
    if cmd == "status":
        return dict(state="ready", days=state["issue_days"], **manager.status(epoch))
    if cmd == "import-feedback":
        from .legacy import import_feedback
        return import_feedback(manager, epoch, args.file, apply=args.apply)
    if cmd == "preference":
        if args.clear or args.set is not None:
            value = "" if args.clear else (sys.stdin.read().strip() if args.set == "-" else args.set.strip())
            if not args.clear and not value:
                raise service.SetupError("invalid_input", "清空长期偏好请使用 --clear。")
            field = "research_preference"
            state = svc.write("settings", dict(library_epoch=epoch, operation_id=uuid4().hex,
                                              changes={field: value},
                                              field_revisions={field: state["field_revisions"][field]}))
        return dict(research_preference=state["settings"]["research_preference"],
                    directions=state["settings"]["directions"])
    if cmd == "read":
        return _read(manager, epoch, args.day, args.card)
    if cmd == "search":
        if args.page < 1 or args.day is not None and not reading._valid_day(args.day):
            raise service.SetupError("invalid_input")
        if not args.day or args.day == manager.today():
            manager.release(epoch)
        result = svc.search(dict(q=args.text, day=args.day, direction=args.direction, view=args.view,
                                 pdf=args.pdf, page=args.page), epoch)
        for item in result["items"]:
            card = item.pop("card")
            item.update({k: card[k] for k in
                         ("card_id", "title", "direction", "source_id", "original_title", "tags") if k in card})
            if args.view == "all":
                item.pop("feedback")
        return result
    if cmd == "export":
        return svc.export_reports({"library_epoch": epoch})
    request = dict(library_epoch=epoch, request_id=uuid4().hex)
    if cmd in ("cancel", "retry"):
        return manager.control(args.job_id, cmd, request, wait=True)
    if cmd in ("generate", "append"):
        topic = getattr(args, "topic", None)
        if topic is not None:
            # 无效追加不能触发已有草稿的正式发布。
            from .lookup import _queries
            try:
                _queries(topic)
            except ValueError as exc:
                raise service.SetupError("invalid_input", "请用简短的公开主题词进行追加。") from exc
        manager.release(epoch)
        status = manager.status(epoch)
        request.update(action=cmd, day=status["today"], revision=status["revision"])
        return manager.submit(request, topic=topic or "",
                              batch=getattr(args, "count", None), wait=True)
    raise service.SetupError("invalid_input")
