"""北京时间的到期阶段。运行记录、重试领取和当前库检查由调度入口处理。"""

from datetime import datetime, time, timedelta, timezone
import re


BEIJING = timezone(timedelta(hours=8))
_DAY = timedelta(days=1)


def _clock(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        raise ValueError("计划时间应为北京时间 HH:mm。")
    return time.fromisoformat(value)


def _stages(day, settings, advanced):
    target = datetime.combine(day, _clock(settings["reading_time"]), BEIJING)
    if not advanced:
        return target - timedelta(hours=11), target - timedelta(hours=1)
    evening = datetime.combine(day - _DAY, _clock(advanced["evening"]), BEIJING)
    morning = datetime.combine(day, _clock(advanced["morning"]), BEIJING)
    return evening, morning


def _enabled(now, settings):
    if now.utcoffset() is None:
        raise ValueError("当前时间必须带时区。")
    return settings.get("auto_run") is True and settings.get("directions") != []


def plan(now, settings, *, advanced=None):
    """同一目标日晨更取代备稿，晚间可能同时需要补今天和准备明天。"""
    result = []
    if not _enabled(now, settings):
        return result
    today = now.astimezone(BEIJING).date()
    for day in (today, today + _DAY):
        evening, morning = _stages(day, settings, advanced)
        if now >= evening:
            stage, at = ("morning", morning) if now >= morning else ("evening", evening)
            result.append(dict(day=day.isoformat(), stage=stage, at=at.isoformat()))
    return result


def _next_times(now, settings, advanced):
    today = now.astimezone(BEIJING).date()
    for stage in _stages(today, settings, advanced):
        at = datetime.combine(today, stage.time(), BEIJING)
        yield at if at > now else at + _DAY


def next_run(now, settings, *, advanced=None):
    """严格晚于当前时刻的下一次常规触发。实际补跑与失败重试另计。"""
    if _enabled(now, settings):
        return min(_next_times(now, settings, advanced))
    return None
