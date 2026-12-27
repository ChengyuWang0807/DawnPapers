"""自动任务资格判断。调用方负责读取当前库和设置。"""

from .store import valid_settings


def automatic_directions(
    current: dict | None,
    settings: dict | None,
    expected: dict | None,
    *,
    official: bool,
) -> tuple[str, ...]:
    """返回当前允许的方向，空元组表示停止本次自动操作。

    current 来自已核验的当前位置，未关联或失联时传 None。
    expected 保留排队时的库编号和切换代号。每阶段重新取当前值，写回前在锁内调用。
    """
    if official is not True or not isinstance(settings, dict) or settings.get("auto_run") is not True:
        return ()
    if not isinstance(current, dict) or not isinstance(expected, dict):
        return ()
    for key in ("library_id", "library_epoch"):
        value = current.get(key)
        if not isinstance(value, str) or not value.strip() or value != expected.get(key):
            return ()
    directions = settings.get("directions")
    if not valid_settings({"directions": directions}, partial=True):
        return ()
    return tuple(directions)
