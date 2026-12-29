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


def page(folder, scenario, *, startup="", query="?settings=1"):
    """用本树 HTML、样式和模块生成一次性页面，保留模块作用域。"""
    sample = json.loads((ROOT / "tests/fixtures/setup.json").read_text(encoding="utf-8"))
    sample["issue"] = json.loads((ROOT / "tests/fixtures/reading.json").read_text(encoding="utf-8"))["issue"]
    data = json.dumps(sample).replace("<", "\\u003c")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "setup.js").read_text(encoding="utf-8")
    reader = (STATIC / "reader.js").read_text(encoding="utf-8")
    reader = reader.replace('"/static/sunrise.png"', '"sunrise.png"')
    library = (STATIC / "library.js").read_text(encoding="utf-8")
    tasks = (STATIC / "tasks.js").read_text(encoding="utf-8")
    library_exports = "openLibrary, feedbackControls, artwork, libSize"
    reader = reader.replace('import { ' + library_exports + ' } from "./library.js";',
                            "const { " + library_exports + " } = (() => {\n" +
                            library.replace("export ", "") +
                            "\nreturn { " + library_exports + " }; })();")
    reader = reader.replace('import { taskPanel, timeLabel, coverageLabel } from "./tasks.js";', tasks)
    script = script.replace('import { timeLabel } from "./tasks.js";', "")
    statistics = (STATIC / "statistics.js").read_text(encoding="utf-8").replace("export ", "")
    script = script.replace('import { openStatistics } from "./statistics.js";',
                            "const openStatistics = (() => {\n" + statistics + "\nreturn openStatistics; })();")
    script = script.replace('import { programUpdates } from "./updates.js";',
                            (STATIC / "updates.js").read_text(encoding="utf-8"))
    script = script.replace('import { scheduleEditor } from "./schedule.js";',
                            (STATIC / "schedule.js").read_text(encoding="utf-8"))
    script = script.replace('import { openReader } from "./reader.js";', reader)
    script = script.replace('import { setDiagnostic } from "./diagnostics.js";', "")
    script = (STATIC / "diagnostics.js").read_text(encoding="utf-8") + "\n" + script.replace(
        'import { setDiagnosticVersion } from "./diagnostics.js";', "")
    for name in ("setup.css", "reader.css", "library.css", "statistics.css", "masthead.png", "sunrise.png"):
        shutil.copyfile(STATIC / name, folder / name)
    harness = f"""<script>
    const sample = {data}, sessionToken = "{secrets.token_hex(16)}";
    {MOCK}
    {startup}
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
    return target.as_uri() + query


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
const scheduleCalls = [];
let scheduleResult = {official:false,enabled:false,synced:false,advanced:null,next_run:null};
const taskCalls = [];
const taskReplies = [];
const responses = [sample.boot];
const pdfFiles = new Set();
const last = () => calls.at(-1);
const defaultTime = "06:42";
sample.boot.defaults.reading_time = defaultTime;
window.fetch = async (path, options) => {
  if (path.startsWith("/assets/")) {
    return pdfFiles.has(path) && options.method === "HEAD" ? new Response(null, {status:200, headers:{"Content-Type":"application/pdf"}})
      : new Response("", {status:404});
  }
  const {method, headers, body} = options;
  if (path.startsWith("/schedule")) {
    scheduleCalls.push({path, method, data:body && JSON.parse(body), token:headers?.["X-Session-Token"]});
    if (scheduleResult === "timeout") throw new DOMException("timeout", "TimeoutError");
    return Response.json(scheduleResult, {status:scheduleResult.code === "unavailable" ? 503 : 200});
  }
  if (path.startsWith("/tasks")) {
    taskCalls.push({path, method, data:body && JSON.parse(body), token:headers?.["X-Session-Token"]});
    const result = await (taskReplies.length ? taskReplies.shift() :
      {today:sample.issue.day, revision:sample.ready.issue_days?.length ? 1 : 0, job:null, prepared:0,
       next_run:null, schedule_status:null});
    if (result === "timeout") throw new DOMException("timeout", "TimeoutError");
    return Response.json(result, {status:result.code==="invalid_input" ? 422 : result.code ? 409 : 200});
  }
  calls.push({path, method, data: body && JSON.parse(body), token: headers?.["X-Session-Token"]});
  const result = responses.shift();
  if (result === undefined) throw Error("未预期的请求");
  if (result === "timeout") throw new DOMException("timeout", "TimeoutError");
  if (result === null) return new Response(null, {status: 204});
  const status = {forbidden:403, not_found:404, invalid_input:422, unavailable:503}[result.code]
    ?? (result.code ? 409 : 200);
  return Response.json(result, {status, headers: {"X-Session-Token":sessionToken}});
};
async function idle() {
  for (let i=0; i<100 && ($("controls").disabled || $("days").disabled); i++) {
    await new Promise(resolve => setTimeout(resolve, 1));
  }
  assert(!$("controls").disabled && !$("days").disabled, "页面一直在等待");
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


UNREAD = """
sample.ready.issue_days = [sample.issue.day];
for (const card of sample.issue.cards) card.unread = true;
pdfFiles.add("/assets/pdf-espa?epoch=e1");
responses.splice(0, 1, sample.ready, sample.issue);
const waitRead = () => new Promise(resolve => setTimeout(resolve, 10));
const reads = () => calls.filter(call => call.path.startsWith("/read/"));
const seen = card_id => ({card_id, unread:false});
const dots = id => $(id).querySelectorAll(".unread-dot").length;
const first = selector => document.querySelector(selector);
document.addEventListener("click", event => { if (event.target.closest("a")) event.preventDefault(); });
"""


@unittest.skipUnless(BROWSER, "本机未安装 Chromium、Chrome 或 Edge")
class FrontendTests(unittest.TestCase):
    def exercise(self, scenario, width=1280, **options):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            url = page(folder, scenario, **options)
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
          assert($("schedule-controls").hidden && $("schedule-intent").innerText.includes("保存后") &&
                 $("how-it-works").hidden, "首次只保存偏好");
          await click("schedule-help");
          assert(!$("how-it-works").hidden && $("how-it-works").innerText.includes("不会主动唤醒") &&
                 $("schedule-help").getAttribute("aria-expanded")==="true","展开问号说明");
          assert($("reading_time").value === defaultTime, "读取服务默认值");
          assert($("initial_limit").value === "10" && $("append_count").value === "5", "新库默认首批 10、每次追加 5");
          assert(document.querySelectorAll("[type=time]:not(:disabled)").length === 1, "唯一时间");
          input("reading_time","09:45");
          document.querySelector("#directions input").click();
          await click("auto_run");
          await click("pick", sample.empty);
          assert(selected()===8 && $("reading_time").value==="09:45" && !$("auto_run").checked, "先填写再选空目录");
          document.querySelector("#directions input").click();
          await click("auto_run");
          assert(!$("personal").hidden, "空目录可直接填写研究偏好");
          input("research_preference", "新库偏好");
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
          assert(create.settings.research_preference === "新库偏好", "新库保存偏好");
          assert(create.settings.initial_limit === 10 && create.settings.append_count === 5, "收起高级设置也能使用默认值");
          assert(!$("back-to-paper").hidden && $("back-to-paper").textContent.includes("前往日报") && !$("personal").hidden &&
                 $("notice").textContent.includes("已保存"), "首存后只有一个前往日报入口");
          assert(!$("schedule-panel").hidden && $("schedule-intent").innerText.includes("仍可手动生成"),
                 "个人设置区分库级开关和系统计划");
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
          window.confirm = () => true;
          input("research_preference","保留输入");
          $("pick").click();
          await idle();
          assert(!$("save").disabled && $("path").textContent === sample.empty.display_path &&
                 $("research_preference").value === "保留输入", "取消重选仍可保存原目标草稿");
          await click("pick", sample.blocked);
          assert(!$("save").disabled && $("hint").textContent === sample.blocked.message &&
                 $("path").textContent === sample.empty.display_path, "拒绝覆盖，原选择仍有效");
          await click("pick", sample.empty);
          await click("cancel");
          assert(noSave() && !$("path").textContent, "取消整页");
          await click("pick", sample.empty);
          await click("save", sample.errors.pick_invalid);
          assert(noSave() && !$("path").textContent, "目录变化");
          await click("pick", {...sample.existing, settings:sample.boot.defaults});
          assert($("schedule-intent").innerText.includes("保存后可查看该库") &&
                 !$("schedule-intent").innerText.includes("准备，"), "关联前不猜已有库的自定义时间");
          await click("pick", sample.existing);
          assert(!$("options").disabled && !selected() && !$("personal").hidden, "可编辑且保留全关");
          $("advanced").querySelector("summary").click();
          assert($("advanced").open && $("initial_limit").matches(":enabled") &&
                 $("append_count").matches(":enabled"), "可直接修改已有库数量");
          assert(innerWidth <= 540 && document.documentElement.scrollWidth <= innerWidth, "窄屏不溢出");
          await click("save", sample.ready);
          assert(!("settings" in last().data) && !("changes" in last().data) &&
                 last().data.pick_id === sample.existing.pick_id, "原样关联");
          assert(!$("advanced").open && $("initial_limit").matches(":enabled"), "关联后可编辑");
        """, width=520)

    def test_switch_cancel_and_open(self):
        self.exercise("""
          const pref = $("research_preference");
          input("research_preference", "原库草稿");
          $("advanced").open = true;
          input("append_count", "7");
          await click("open-folder", null);
          assert(last().path === "/setup/open" && last().method === "POST" && last().token === sessionToken &&
                 JSON.stringify(last().data) === '{"library_epoch":"e1"}', "只传当前库代号");
          window.confirm = () => false;
          await click("pick");
          assert(last().path === "/setup/open", "先保存不触发选择");
          window.confirm = () => true;
          for (const result of [null, {result:"current"}, sample.blocked, {code:"picker_busy"}]) {
            await click("pick", result);
            assert(pref.value === "原库草稿" && $("append_count").value === "7" &&
                   $("path").textContent === sample.ready.display_path, "未更换时保留输入");
          }
          assert($("notice").innerText.includes("已有选择窗口"), "重复打开提示");
          const target = {...sample.existing, display_path:"D:/B"};
          await click("pick", target);
          assert(!pref.value && !$("options").disabled && $("open-folder").disabled &&
                 $("hint").textContent.includes("尚未切换") && $("save").textContent === "保存并切换",
                 "目标设置直接编辑");
          input("research_preference", "B 草稿");
          await click("cancel");
          assert(pref.value === "原库草稿" && $("advanced").open && $("append_count").value === "7" &&
                 !$("open-folder").disabled, "取消恢复原库");
          await click("pick", target);
          input("research_preference", "B 草稿");
          await click("save", sample.errors.pick_invalid);
          assert(pref.value === "原库草稿" && $("path").textContent === sample.ready.display_path,
                 "目标失效不回填到原库");
          await click("pick", {...sample.empty, settings:sample.boot.defaults});
          assert(selected() === 9 && pref.value === "" && $("append_count").value === "5", "空目录仅用目标默认值");
          await click("save", {...sample.ready, library_epoch:"e2", settings:sample.boot.defaults});
          assert(last().data.settings.initial_limit === 10 && last().data.settings.directions.length === 9 &&
                 last().data.settings.research_preference === "", "不携带原库草稿");
          assert(document.documentElement.scrollWidth <= innerWidth, "窄屏换库无溢出");
        """, width=520, startup="responses[0] = sample.ready;")

    def test_switch_retry_and_epoch(self):
        self.exercise("""
          const b = {...sample.existing, display_path:"D:/B",
                     settings:{...sample.existing.settings, research_preference:"B", notify:false}};
          const linked = {...sample.ready, settings:{...b.settings, research_preference:"新偏好"},
                          library_epoch:"e2", display_path:b.display_path, issue_days:[sample.issue.day]};
          window.confirm = () => true;
          input("research_preference", "A 的草稿");
          await click("pick", b);
          const newer = structuredClone(sample.ready);
          newer.settings.research_preference = "A 的另一页";
          newer.field_revisions.research_preference++;
          await click("save", "timeout", newer);
          await click("cancel");
          await click("save", sample.errors.field_conflict, newer);
          assert(calls.at(-2).data.field_revisions.research_preference === 1 &&
                 $("draft").textContent.includes("A 的草稿"), "取消后草稿仍带原修订号");
          await click("discard");
          await click("pick", b);
          input("research_preference", "新偏好");
          await click("save", "timeout", sample.ready);
          const op = calls.at(-2);
          assert(op.path === "/setup/confirm" && op.method === "POST" && op.data.pick_id === b.pick_id &&
                 op.data.library_epoch === "e1" && !("settings" in op.data) &&
                 JSON.stringify(op.data.changes) === '{"research_preference":"新偏好"}', "只交目标差异");
          assert(noSave() && $("path").textContent === b.display_path && !$("restore").hidden, "核对后才能重试");
          await click("restore");
          await click("save", linked);
          assert(last().data.operation_id === op.data.operation_id && $("path").textContent === "D:/B" &&
                 !$("back-to-paper").hidden, "同号重试切换");
          await click("open-folder", null);
          assert(last().data.library_epoch === "e2", "打开新库");
          await click("pick", sample.existing);
          input("research_preference", "不应串库");
          await click("save", "timeout", {...sample.ready, library_epoch:"e3"});
          assert(noSave() && $("restore").hidden && !$("research_preference").value &&
                 last().path === "/bootstrap", "代号变化禁止重放和跨库恢复");
        """, startup="responses[0] = sample.ready;")

    def test_program_updates_are_separate_from_report_and_library(self):
        self.exercise("""
          assert($("program-updates").open && $("automatic-check").checked, "版本通知定位到更新");
          assert($("version-download").hidden && $("save").disabled, "无安装包，不显示下载");
          async function versionClick(id, response) {
            responses.push(response);
            $(id).click();
            for (let i=0; i<80 && $("version-check").disabled; i++) await new Promise(r=>setTimeout(r,1));
            assert(!responses.length && last().path==="/updates" && last().token===sessionToken, "只用程序更新接口");
          }
          const available = {...versions, status:"ok", available:"1.0.10",
            notes:"https://github.com/example/app/releases/tag/v1.0.10",
            download:"https://github.com/example/app/releases/download/v1.0.10/app.zip"};
          await versionClick("version-check", available);
          assert(last().data.action==="check" && !$("version-download").hidden &&
            $("version-download").href===available.download && $("version-notes").href===available.notes,
            "更新说明和安装包可分别打开");
          assert(!$("new-version").hidden && $("save").disabled, "版本检查不改变偏好");
          await versionClick("automatic-check", {...available,enabled:false});
          assert(last().data.enabled===false && !$("automatic-check").checked, "自动检查可独立关闭");
          await versionClick("version-check", {...versions,enabled:false,status:"access"});
          assert($("version-result").textContent.includes("权限") && $("version-download").hidden &&
            !$("version-download").hasAttribute("href") && taskCalls.length===0, "无法访问不误报最新");
        """, width=390, query="?settings=1#program-updates", startup="""
          const versions = {enabled:true,status:"empty",current:"1.0.9",available:"",wait:86400,
                            checked:1800000000,notes:"https://github.com/example/app/releases",download:""};
          responses[0] = {...sample.ready,updates:versions};
        """)

    def test_source_mode_and_optional_single_cards(self):
        self.exercise("""
          $("advanced").open = true;
          assert(!$("write_one_by_one").checked, "按信息源合并为默认设置");
          assert(["信息源", "额度", "流量"].every(t => $("write-hint").innerText.includes(t)), "说明代价");
          $("write_one_by_one").click();
          const next = structuredClone(sample.ready);
          next.settings.write_one_by_one = true;
          next.field_revisions.write_one_by_one++;
          await click("save", next);
          assert(JSON.stringify(last().data.changes) === '{"write_one_by_one":true}', "只保存本次更改");
          assert($("write_one_by_one").checked, "回读逐条模式");
          $("write_one_by_one").click();
          await click("save", sample.ready);
          assert(last().data.changes.write_one_by_one === false, "恢复按来源生成");
        """, width=390, startup="responses[0] = sample.ready;")

    def test_only_batch_counts(self):
        self.exercise("""
          await click("pick", sample.empty);
          await click("save", sample.ready);
          const advanced = $("advanced");
          assert(!advanced.open && !advanced.contains($("research_preference")), "偏好单独展示");
          advanced.querySelector("summary").click();
          for (const key of ["initial_limit", "append_count"]) {
            assert(advanced.contains($(key)) && $(key).getClientRects().length, "数量在高级设置中");
            input(key, "5.00000000000000001");
            assert(!$(key).checkValidity(), "单次设置禁止舍入小数");
            for (const n of [1, 15, 16, 49, 50]) {
              input(key, String(n));
              assert($(key).checkValidity(), "单次允许 " + n + " 条");
            }
            input(key, "51");
            assert(!$(key).checkValidity(), "不得超过 50 条");
            input(key, "50");
          }
          assert(document.documentElement.scrollWidth <= innerWidth, "高级设置在窄屏不溢出");
          input("append_count", "51");
          advanced.open = false;
          const before = calls.length;
          await click("save");
          assert(advanced.open && calls.length === before, "数量非法时展开并阻止提交");
          input("append_count", "8");
          await click("save", {...sample.ready, settings:{...sample.ready.settings, initial_limit:50, append_count:8}});
          const counts = last().data.changes;
          assert(counts.initial_limit === 50 && counts.append_count === 8 &&
                 Object.keys(counts).length === 2, "仅提交两个单次数量");
        """, width=390)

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
          input("append_count", "51");
          assert(!$("setup").checkValidity(), "数量越界");
          input("append_count", "3");
          assert($("setup").checkValidity(), "数量有效");
          await click("notify");
          await click("auto_run");
          await click("save", sample.errors.forbidden);
          assert(last().data.changes.append_count === 3 && !last().data.changes.auto_run && !last().data.changes.notify, "数量与开关");
          assert($("setup").hidden && $("refresh").hidden && calls.length === 5, "403 停止请求");
        """)

    def test_reader_navigation_and_filters(self):
        self.exercise("""
          const all = selector => [...document.querySelectorAll(selector)];
          const order = () => all("#stories article").map(a => a.dataset.cardId).join();
          const topic = name => all("#paper-topics button").find(tab => tab.value === name).click();
          function source(id) {
            $("sources").value = id;
            $("sources").dispatchEvent(new Event("change"));
          }
          assert(last().path === "/issues/2026-12-26?epoch=e1" && order() === "k-p,k-r,k-x", "最近一期按刊序");
          assert($("edition").textContent.includes("普通卡 2 · 短讯 1"), "普通卡和短讯分开统计");
          assert($("newer").disabled && !$("older").disabled, "翻期边界");
          assert(all("#paper-topics button").length === 10, "九方向及全部");
          assert($("stories").innerText.includes("收录于 12.26") && $("stories").innerText.includes("12.20"),
                 "未知日期与北京时间");
          assert(!document.querySelector(".brief img") && $("stories").innerText.includes("预告"), "短讯不配图");
          source("X");
          topic("AI Infra");
          assert(!order() && !$("paper-status").hidden, "交集为空");
          assert($("sources").options.length === 4 && $("sources").selectedOptions[0].text === "X · 1",
                 "来源全期计数");
          document.querySelector("#paper-status button").click();
          assert(order() === "k-p,k-r,k-x", "恢复全部");
          topic("AI Infra");
          source("GitHub Releases");
          assert(order() === "k-r" && calls.length === 2, "本地交集筛选");
          document.querySelector("#stories .expand").click();
          const notes = document.querySelector("#detail .proof-list").textContent;
          assert(notes.includes("2026-12-19 17:00 UTC") && notes.includes("2026/12/20 01:00") &&
                 !notes.includes("发现渠道") && !notes.includes("未独立复现"), "旧卡跨日时区与缺字段");
          $("detail").close();
          await click("theme");
          await click("older", previous);
          assert(order() === "k-p" && $("older").disabled && !$("newer").disabled, "翻期重置筛选");
          assert($("edition").textContent.includes("普通卡 1 · 短讯 0"), "翻期重算");
          assert(document.documentElement.classList.contains("night"), "保持夜间模式");
          assert(document.querySelector(".tools a").getAttribute("href") === "/?settings=1", "设置入口");
          responses.push(sample.issue);
          $("days").value = sample.issue.day;
          $("days").dispatchEvent(new Event("change"));
          await idle();
          assert(order() === "k-p,k-r,k-x" && !$("days").disabled, "选日返回");
          assert(document.documentElement.scrollWidth <= innerWidth, "窄屏不溢出");
        """, width=520, query="", startup="""
          sample.issue.cards[1].event_at = "2026-12-19T17:00:00Z";
          const previous = {...sample.issue, day:"2026-12-19", cards:sample.issue.cards.slice(0, 1)};
          sample.ready.issue_days = [sample.issue.day, previous.day];
          responses.splice(0, 1, sample.ready, sample.issue);
        """)

    def test_unread_only_on_reading(self):
        self.exercise("""
          const dot = first(".unread-dot");
          assert(dots("stories")===3 && dot.getAttribute("aria-label")==="未读" && !dot.textContent, "只显示未读点");
          const color = getComputedStyle(dot).backgroundColor;
          $("theme").click();
          assert(getComputedStyle(dot).backgroundColor!==color && dot.offsetWidth>0, "夜间可见");
          const row = first("#stories article");
          row.tabIndex=-1; row.focus(); row.scrollIntoView();
          responses.push({card_id:"k-p",favorite:true,interest:null,field_revisions:{favorite:1,interest:0}});
          row.querySelector("[value=favorite]").click(); await waitRead();
          $("paper-topics").firstChild.click();
          assert(!reads().length && dots("stories")===3, "定位、滚动、收藏和筛选不标已读");
          const title = first("#stories .title"), height = $("stories").offsetHeight;
          assert(!title.querySelector("button button"),"标题与证据入口独立");
          responses.push(seen("k-p"));
          title.querySelector(".claim").click(); await waitRead();
          assert($("proof").open && !$("detail").open && dots("stories")===2, "证据只消对应点");
          $("proof").close();
          assert(height===$("stories").offsetHeight && !first("#stories .lead .unread-dot"), "消点不改布局");
          title.click(); await waitRead();
          assert($("detail").open && reads().length===1, "点击标题可读，已读不重复写");
          $("detail").close();
          responses.push(seen("k-r"),seen("k-x"));
          first(".regular .title").click(); $("detail").close();
          first(".brief .expand").click(); await waitRead();
          assert(!dots("stories") && reads().map(c=>c.path).join()==="/read/k-p,/read/k-r,/read/k-x" &&
                 reads().every(c=>c.method==="POST" && c.token===sessionToken &&
                   JSON.stringify(c.data)===JSON.stringify({library_epoch:"e1"})), "每张一次，仅传库代号");
        """, width=360, query="", startup=UNREAD + """
          sample.issue.cards[0].title = "24 GB 显存够吗";
          sample.issue.cards[0].claims[0].field = "title";
        """)

    def test_unread_library_and_stale_data(self):
        self.exercise("""
          const list = {items:sample.issue.cards.map(card => ({card,day:sample.issue.day,asset_id:"pdf-espa"})),
                        total:3, page:1, page_size:10, sources:[], pdf_count:1, attachment_bytes:100};
          responses.push(seen("k-x"));
          first(".brief .meta a").click(); await waitRead();
          await click("open-library", list); await waitRead();
          assert(dots("library")===2 && reads().length===1, "日报打开原文后，资料库旧响应不复活未读点");
          responses.push(seen("k-p"));
          first(".lib-doc").click(); await waitRead();
          assert(dots("library")===1 && dots("stories")===1, "资料库 PDF 同步日报");
          const title = first(".lib-row[data-card-id=k-r] .lib-title");
          responses.push(sample.errors.unavailable);
          title.click(); await waitRead();
          assert(!$("detail").open && dots("library")===1 && reads().length===2, "加载详情失败不标已读");
          responses.push(sample.issue,seen("k-r"));
          title.click(); await waitRead();
          assert($("detail").open && !dots("library") && !dots("stories"), "资料库打开详情同步日报");
          $("detail").close();
          await click("back-issue", sample.issue);
          assert(!dots("stories") && reads().length===3, "旧日报回读不复活");
        """, query="", startup=UNREAD)

    def test_unread_failure_and_retry(self):
        self.exercise("""
          responses.push("timeout");
          first("#stories .pdf").click(); await waitRead();
          const retry = first("#reader-notice .retry-read");
          assert(retry && !$("reader-notice").hidden && dots("stories")===3, "保存失败保留红点可重试");
          responses.push(seen("k-p"));
          retry.click(); retry.click();
          $("paper-topics").firstChild.click();
          assert(dots("stories")===3, "落盘前重绘不提前消点");
          await waitRead();
          assert(reads().length===2 && dots("stories")===2 && $("reader-notice").hidden, "重试防双击并同步重绘后的卡");
          responses.push(sample.errors.stale_library);
          first(".brief .open-story").click(); await waitRead();
          assert($("daily-view").hidden && !$("detail").open && $("reader-notice").innerText.includes("打开当前库"),
                 "旧库不能重试");
        """, query="", startup=UNREAD)

    def test_reader_evidence_and_return(self):
        self.exercise("""
          const story = document.querySelector("article");
          const jump = () => document.querySelector("#proof .primary").getAttribute("href");
          const marks = story.querySelectorAll(".claim");
          assert(!$("stories").querySelector(".unread-dot"), "旧刊没有未读标记");
          assert(marks.length === 2 && story.querySelector(".pdf"), "两处数字与本地 PDF");
          marks[0].click();
          assert(jump() === "/assets/pdf-espa?epoch=e1#page=1" && $("proof").innerText.includes("24 GB 显存"), "原数字和第 1 页");
          $("proof").close();
          await click("theme");
          const expand = story.querySelector(".expand");
          expand.scrollIntoView();
          const position = scrollY;
          expand.click();
          assert($("detail").open && $("detail").innerText.includes(sample.issue.cards[0].original_title),
                 "保留原题");
          $("detail").querySelectorAll(".claim")[1].click();
          assert(jump() === "/assets/pdf-espa?epoch=e1#page=12", "第 12 页");
          const img = $("proof").querySelector("img");
          assert(img.getAttribute("src") === "/assets/img-12?epoch=e1", "证据图");
          img.dispatchEvent(new Event("error"));
          assert($("proof").innerText.includes("预览不可用") && $("proof").querySelector("a[href^=https]"),
                 "预览失败保留出处");
          $("proof").querySelector(".close").click();
          assert($("detail").open && document.documentElement.classList.contains("night"), "嵌套返回");
          $("detail").querySelector(".close").click();
          assert(!$("detail").open && scrollY === position, "恢复原位置");
          document.querySelector(".brief .expand").click();
          assert($("detail").innerText.includes("请核对原文时区"),"跨日预告提示核对原时区");
          $("detail").querySelector(".claim").click();
          assert($("proof").innerText.includes("PST") && !$("proof").querySelector(".pdf"), "网页依据");
        """, query="", startup="""
          pdfFiles.add("/assets/pdf-espa?epoch=e1");
          sample.issue.cards[2].summary += "发帖次日兑现仍待核对。";
          sample.ready.issue_days = [sample.issue.day];
          responses.splice(0, 1, sample.ready, sample.issue);
        """)

    def test_reader_rejects_ambiguous_claims_and_missing_files(self):
        self.exercise("""
          assert(!document.querySelector("#stories .claim, #stories .pdf"), "缺失 PDF 禁止跳转");
          assert($("stories").innerText.includes("本地 PDF 暂不可用"),"缺失原因直接可见");
          assert(document.querySelector("#stories .meta a[href^=https]"), "保留原文");
          pdfFiles.add("/assets/pdf-espa?epoch=e1");
          await click("older", previous);
          assert(!document.querySelector("#stories .claim"), "重复片段和无效页码均不生成入口");
          assert($("stories").textContent.includes("<img") && !document.querySelector(".summary img"),
                 "纯文本渲染");
          assert(!document.querySelector("#stories a[href^=javascript]"), "拒绝无效外链");
          sample.issue.evidence[1].version = "v2";
          await click("newer", sample.issue);
          assert(document.querySelectorAll("#stories .claim").length === 1, "同一 PDF 版本不符时隐藏对应入口");
          await click("older", sample.errors.unavailable);
          assert($("paper-status").innerText.includes("资料库不可用") && !$("stories").childElementCount,
                 "失联后不显示错误期次");
          await click("newer", sample.errors.stale_library);
          assert($("reader-notice").innerText.includes("打开当前库") && $("daily-view").hidden &&
                 !$("stories").childElementCount && !$("reader-notice").querySelector("button").disabled,
                 "旧页面遇到切库后不再重试旧代号");
        """, query="", startup="""
          const previous = structuredClone(sample.issue);
          previous.day = "2026-12-19";
          previous.cards[0].summary += "24 GB 显存 <img src=x>";
          previous.evidence[0].url = "javascript:alert(1)";
          previous.evidence[1].page = 0;
          sample.ready.issue_days = [sample.issue.day, previous.day];
          responses.splice(0, 1, sample.ready, sample.issue);
        """)

    def test_daily_feedback_and_restore(self):
        self.exercise("""
          const order = () => [...$("stories").children].map(x => x.dataset.cardId).join();
          const control = key => $("stories").querySelector('[data-card-id="k-p"] button[value="' + key + '"]');
          const state = {card_id:"k-p", favorite:true, interest:null,
                         field_revisions:{favorite:1, interest:0}};
          async function save(key, reply) {
            responses.push(structuredClone(reply));
            const btn = key==="undo" ? $("reader-notice").querySelector(".undo-dismiss") : control(key);
            btn.click(); btn.click();
            await new Promise(resolve => setTimeout(resolve, 10));
            assert(!responses.length && last().method === "PATCH" && last().path === "/feedback/k-p",
                   "保存到原卡");
            assert(last().data.library_epoch === "e1" && last().token === sessionToken, "当前库校验");
          }
          await save("favorite", state);
          assert(last().data.favorite && last().data.field_revisions.favorite === 0 &&
                 !("interest" in last().data) && calls.length===3, "独立收藏且防双击");
          state.interest = "dismissed"; state.field_revisions.interest++;
          await save("dismissed", state);
          assert(order()==="k-r,k-x,k-p" && control("favorite").getAttribute("aria-pressed")==="true",
                 "不感兴趣移到全期末尾，保留收藏");
          assert(control("dismissed").getAttribute("aria-pressed")==="true", "已标为不感兴趣");
          state.interest = null; state.field_revisions.interest++;
          await save("dismissed", state);
          assert(order()==="k-p,k-r,k-x" && last().data.interest===null &&
                 last().data.field_revisions.interest===1, "撤销还原刊序");
          for (const previous of [null, "interested"]) {
            if (previous) {
              state.interest = previous; state.field_revisions.interest++;
              await save("interested", state);
            }
            state.interest = "dismissed"; state.field_revisions.interest++;
            await save("dismissed", state);
            assert(!$("reader-notice").hidden && $("reader-notice").innerText.includes("本期末尾"),
                   "沉底后立即提示");
            state.interest = previous; state.field_revisions.interest++;
            await save("undo", state);
            assert(last().data.interest===previous && !("favorite" in last().data) &&
                   last().data.field_revisions.interest===state.field_revisions.interest-1 &&
                   control("favorite").getAttribute("aria-pressed")==="true" &&
                   order()==="k-p,k-r,k-x" && $("reader-notice").hidden, "撤销恢复原兴趣和刊序，保留收藏");
          }
          await save("favorite", {code:"unavailable", message:"保存失败"});
          assert(!$("reader-notice").hidden && control("favorite").getAttribute("aria-pressed")==="true",
                 "失败不能误报取消收藏");
          state.interest = "dismissed"; state.field_revisions.interest++;
          await save("dismissed", state);
          $("sources").value = "X";
          $("sources").dispatchEvent(new Event("change"));
          assert($("reader-notice").hidden && !$("reader-notice").querySelector(".undo-dismiss"),
                 "筛选重绘后没有旧卡撤销入口");
        """, query="", startup="""
          sample.ready.issue_days = [sample.issue.day];
          responses.splice(0, 1, sample.ready, sample.issue);
        """)

    def test_reader_empty_and_settings(self):
        self.exercise("""
          assert(!$("paper").hidden && $("paper-status").innerText.includes("还没有日报"), "空库");
          assert($("paper-status").querySelector("a").getAttribute("href") === "/?settings=1", "空库进入设置");
          assert(calls.length === 1 && $("filters").hidden, "空库不取正文");
        """, query="", startup="responses[0] = sample.ready;")
        self.exercise("""
          assert($("paper").hidden && !$("personal").hidden, "设置页可直接打开");
          assert(!$("back-to-paper").hidden && $("back-to-paper").getAttribute("href") === "/", "返回日报");
          assert(calls.length === 1 && $("append_count").value === "5", "不预取正文");
        """, startup="responses[0] = {...sample.ready, issue_days:[sample.issue.day]};")
