"""在临时浏览器配置中运行页面。模拟响应仅注入测试副本，不启动服务。"""

import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "dawn_papers" / "static"
BROWSER = (
    shutil.which("chromium") or shutil.which("google-chrome")
    or next((str(path) for path in [
        Path(os.getenv("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.getenv("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
    ] if path.is_file()), None)
)


def page(folder, scenario):
    """用本树 HTML、样式和模块生成一次性页面，保留模块作用域。"""
    sample = json.loads((ROOT / "tests/fixtures/setup.json").read_text(encoding="utf-8"))
    data = json.dumps(sample).replace("<", "\\u003c")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "setup.js").read_text(encoding="utf-8")
    for name in ("setup.css", "masthead.png", "sunrise.png"):
        shutil.copyfile(STATIC / name, folder / name)
    harness = f"""<script>
    const sample = {data}, sessionToken = "{secrets.token_hex(16)}";
    {MOCK}
    </script>
    <script type="module">{script}</script>
    <script type="module">
    try {{
      await idle();
      {scenario}
      document.body.dataset.result = "passed";
    }} catch (error) {{
      document.body.dataset.result = "failed";
      document.body.innerText = String(error) + "\\n" + error.stack;
    }}
    </script>"""
    html = html.replace('<script type="module" src="/static/setup.js"></script>', harness)
    target = folder / "test.html"
    target.write_text(html.replace('="/static/', '="'), encoding="utf-8")
    return target.as_uri()


def browser_args(folder):
    return [
        BROWSER, "--headless", "--no-first-run", "--no-default-browser-check",
        "--disable-background-networking", "--disable-sync", "--disable-extensions",
        "--host-resolver-rules=MAP * ~NOTFOUND", "--disable-component-update",
        f"--user-data-dir={folder / 'profile'}", "--virtual-time-budget=5000",
    ]


MOCK = r"""
const $ = id => document.getElementById(id);
const assert = (ok, name) => { if (!ok) throw Error(name); };
const calls = [];
const responses = [sample.boot];
const last = () => calls.at(-1);
const defaultTime = "06:42";
sample.boot.defaults.reading_time = defaultTime;
window.fetch = async (path, options) => {
  const {method, headers, body} = options;
  calls.push({path, method, data: body && JSON.parse(body), token: headers?.["X-Session-Token"]});
  const result = responses.shift();
  if (result === undefined) throw Error("未预期的请求");
  if (result === "timeout") throw new DOMException("timeout", "TimeoutError");
  if (result === null) return new Response(null, {status: 204});
  const status = {forbidden:403, invalid_input:422, unavailable:503}[result.code]
    ?? (result.code ? 409 : 200);
  return Response.json(result, {status, headers: {"X-Session-Token":sessionToken}});
};
async function idle() {
  for (let i=0; i<100 && $("controls").disabled; i++) {
    await new Promise(resolve => setTimeout(resolve, 1));
  }
  assert(!$("controls").disabled, "页面一直在等待");
}
async function click(id, ...results) {
  responses.push(...results);
  $(id).click();
  await idle();
  assert(!responses.length, "未消费模拟响应 " + id);
}
function input(id, value) {
  $(id).value = value;
  $(id).dispatchEvent(new Event("input", {bubbles:true}));
}
const selected = () => document.querySelectorAll("#directions :checked").length;
const noSave = () => $("save").disabled && !$("notice").innerText.includes("已保存");
"""


@unittest.skipUnless(BROWSER, "本机未安装 Chromium、Chrome 或 Edge")
class FrontendTests(unittest.TestCase):
    def exercise(self, scenario, width=1280):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            url = page(folder, scenario)
            result = subprocess.run(
                [*browser_args(folder), f"--window-size={width},900", "--dump-dom", url],
                cwd=folder, capture_output=True, encoding="utf-8", errors="replace", timeout=40,
            )
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            self.assertTrue('data-result="passed"' in result.stdout, result.stdout[-700:])

    def test_create_and_update(self):
        self.exercise("""
          assert(last().path === "/bootstrap" && last().method === "GET", "首次读取");
          assert(selected() === 9 && noSave(), "初始状态");
          assert(!$("advanced").open && $("personal").hidden, "首次设置范围");
          assert($("reading_time").value === defaultTime, "读取服务默认值");
          assert(document.querySelectorAll("[type=time]").length === 1, "唯一时间");
          await click("pick", sample.empty);
          assert(last().path === "/setup/pick" && last().method === "POST", "选择目录");
          assert(JSON.stringify(last().data) === JSON.stringify(sample.pick_request), "仅传代号");
          document.querySelector("#directions input").click();
          assert(selected() === 8, "方向可单独关闭");
          await click("toggle");
          assert(selected() === 9, "重新全选");
          await click("toggle");
          assert(!selected() && !$("paused").hidden && $("auto_run").checked, "暂停并保留意向");
          input("reading_time", sample.ready.settings.reading_time);
          responses.push(sample.ready);
          $("save").click();
          $("save").click();
          await idle();
          assert(calls.length === 3 && last().path === "/setup/confirm", "双击只确认一次");
          const create = last().data;
          assert(create.pick_id === sample.empty.pick_id && create.operation_id, "选择凭据和操作编号");
          assert(!create.settings.directions.length && !create.display_path, "全关且不传路径");
          assert(!("issue_limit" in create.settings), "首次设置不指定每期上限");
          assert(!$("personal").hidden && $("notice").textContent.includes("已保存"), "进入个人设置");
          input("research_preference", "关注推理效率");
          const next = structuredClone(sample.ready);
          next.settings.research_preference = "关注推理效率";
          next.field_revisions.research_preference++;
          await click("save", next);
          assert(last().path === "/settings" && last().method === "PATCH", "局部保存");
          assert(JSON.stringify(last().data.changes) === JSON.stringify(sample.edit.changes), "只改偏好");
          input("research_preference", "");
          await click("save", sample.ready);
          assert(last().data.changes.research_preference === "", "清空偏好");
          assert(last().data.field_revisions.research_preference === 2, "修订号");
          assert(calls.slice(1).every(call => call.token === sessionToken), "写入令牌");
        """)

    def test_pick_cancel_block_attach_mobile(self):
        self.exercise("""
          await click("pick", sample.empty);
          responses.push(null);
          $("pick").click();
          assert(!$("path").textContent && $("save").disabled, "重选立即清除");
          await idle();
          assert(noSave(), "选择器取消");
          await click("pick", sample.blocked);
          assert(noSave() && $("hint").textContent === sample.blocked.message, "拒绝覆盖");
          await click("pick", sample.empty);
          await click("cancel");
          assert(noSave() && !$("path").textContent, "取消整页");
          await click("pick", sample.empty);
          await click("save", sample.errors.pick_invalid);
          assert(noSave() && !$("path").textContent, "目录变化");
          await click("pick", sample.existing);
          assert($("options").disabled && !selected(), "原库只读");
          assert(innerWidth <= 540 && document.documentElement.scrollWidth <= innerWidth, "窄屏不溢出");
          await click("save", sample.ready);
          assert(!("settings" in last().data) && last().data.pick_id === sample.existing.pick_id, "原样关联");
        """, width=520)

    def test_issue_limit(self):
        self.exercise("""
          const limit = $("issue_limit");
          assert(!limit.getClientRects().length, "首次设置不显示每期上限");
          const ready = structuredClone(sample.ready);
          ready.settings.issue_limit = null;
          ready.field_revisions.issue_limit = 1;
          await click("pick", sample.empty);
          await click("save", ready);
          assert(limit.getClientRects().length && limit.value === "" && $("save").disabled, "默认不限");
          const before = calls.length;
          for (const key of ["initial_limit", "append_count"]) {
            input(key, "5.00000000000000001");
            assert(!$(key).checkValidity(), "单次设置禁止舍入小数");
            input(key, "5");
          }
          for (const text of ["0", "-1", "1e2", "1.5", "1.00000000000000001",
                              "9007199254740990.9", "9007199254740992", "99999999999999999999"]) {
            input("issue_limit", text);
            assert(!limit.checkValidity(), "非法上限 " + text);
            $("save").click();
          }
          assert(calls.length === before, "非法值未提交");
          await click("cancel");
          assert(limit.checkValidity() && limit.value === "", "取消后清除校验错误");
          for (const value of [1, Number.MAX_SAFE_INTEGER]) {
            input("issue_limit", String(value));
            const revision = ready.field_revisions.issue_limit++;
            ready.settings.issue_limit = value;
            await click("save", ready);
            const {changes, field_revisions} = last().data;
            assert(Object.keys(changes).length === 1 && changes.issue_limit === value, "只更新总量");
            assert(field_revisions.issue_limit === revision && limit.value === String(value), "精确回显");
            assert(limit.scrollWidth <= limit.clientWidth && document.documentElement.scrollWidth <= innerWidth,
                   "窄屏上限完整可见");
          }
          input("issue_limit", "");
          ready.settings.issue_limit = 20;
          ready.field_revisions.issue_limit++;
          await click("save", sample.errors.field_conflict, ready);
          assert(limit.value === "20" && $("draft").textContent.includes("不限"), "清空草稿与最新值");
          await click("restore");
          assert(limit.value === "", "恢复不限");
          ready.settings.issue_limit = null;
          ready.field_revisions.issue_limit++;
          await click("save", ready);
          assert(last().data.changes.issue_limit === null && last().data.field_revisions.issue_limit === 4,
                 "清空按最新版本提交 null");
          await click("refresh", ready);
          assert(last().path === "/bootstrap" && !limit.value && $("save").disabled, "重读仍为不限");
        """, width=520)

    def test_issue_limit_preview_and_legacy_settings(self):
        self.exercise("""
          const preview = structuredClone(sample.existing);
          preview.settings.issue_limit = 25;
          await click("pick", preview);
          assert(!$("issue_limit").getClientRects().length && $("personal").innerText.includes("25 条"),
                 "原库仅预览每期上限");
          await click("cancel");
          assert($("personal").hidden, "取消预览");
          const legacy = structuredClone(sample.ready);
          delete legacy.settings.issue_limit;
          delete legacy.field_revisions.issue_limit;
          await click("pick", sample.empty);
          await click("save", legacy);
          assert(!$("issue_limit").value && $("save").disabled, "旧设置无残留或虚假改动");
          input("append_count", "3");
          await click("save", {...legacy, settings:{...legacy.settings, append_count:3}});
          assert(!("issue_limit" in last().data.changes) && last().data.changes.append_count === 3,
                 "旧服务仍可保存单次设置");
        """, width=520)

    def test_conflict_and_timeout(self):
        self.exercise("""
          await click("pick", sample.empty);
          await click("toggle");
          await click("save", "timeout", sample.boot);
          const first = calls.at(-2).data;
          assert(noSave() && !$("review").hidden, "重试前核对草稿");
          await click("restore");
          await click("save", "timeout", sample.ready);
          assert(calls.at(-2).data.operation_id === first.operation_id, "新建超时沿用操作编号");
          await click("discard");
          assert(last().path === "/bootstrap" && noSave(), "响应丢失先回读，不报成功");
          const latest = structuredClone(sample.ready);
          latest.settings.notify = false;
          latest.settings.research_preference = "关注推理效率";
          latest.field_revisions.research_preference = latest.field_revisions.notify = 2;
          input("research_preference", "不同意见");
          await click("save", sample.errors.field_conflict, latest);
          assert(last().method === "GET" && !$("notify").checked, "冲突回读其他字段");
          assert($("draft").textContent.includes("不同意见") && noSave(), "保留未提交内容");
          await click("restore");
          assert($("research_preference").value === "不同意见", "手动恢复");
          await click("save", "timeout", latest);
          const op = calls.at(-2).data.operation_id;
          await click("restore");
          await click("save", sample.errors.invalid_input);
          assert(last().data.operation_id === op, "相同请求重试沿用操作编号");
          assert($("research_preference").value === "不同意见", "422 保留输入");
          await click("save", sample.errors.stale_library, {...latest, library_epoch:"e2"});
          assert($("restore").hidden && !$("review").hidden, "切库后禁止填回");
        """)

    def test_unavailable_and_forbidden(self):
        self.exercise("""
          await click("pick", sample.errors.unavailable);
          assert($("setup").hidden && !$("refresh").hidden, "503 禁止误建");
          await click("refresh", sample.offline);
          assert($("setup").hidden && $("notice").textContent.includes(sample.offline.message), "失联");
          await click("refresh", sample.ready);
          input("append_count", "16");
          assert(!$("setup").checkValidity(), "数量越界");
          input("append_count", "3");
          assert($("setup").checkValidity(), "数量有效");
          await click("notify");
          await click("auto_run");
          await click("save", sample.errors.forbidden);
          assert(last().data.changes.append_count === 3 && !last().data.changes.auto_run && !last().data.changes.notify, "数量与开关");
          assert($("setup").hidden && $("refresh").hidden && calls.length === 5, "403 停止请求");
        """)
