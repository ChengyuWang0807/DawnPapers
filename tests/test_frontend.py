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
    script = script.replace('import { openReader } from "./reader.js";', reader)
    for name in ("setup.css", "reader.css", "masthead.png", "sunrise.png"):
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
          assert($("reading_time").value === defaultTime, "读取服务默认值");
          assert($("initial_limit").value === "10" && $("append_count").value === "5", "新库默认首批 10、每次追加 5");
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
          assert(create.settings.initial_limit === 10 && create.settings.append_count === 5, "收起高级设置也能使用默认值");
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
          $("advanced").querySelector("summary").click();
          assert($("advanced").open && $("initial_limit").matches(":disabled") &&
                 $("append_count").matches(":disabled"), "可展开查看已有库数量，关联前只读");
          assert(innerWidth <= 540 && document.documentElement.scrollWidth <= innerWidth, "窄屏不溢出");
          await click("save", sample.ready);
          assert(!("settings" in last().data) && last().data.pick_id === sample.existing.pick_id, "原样关联");
          assert(!$("advanced").open && $("initial_limit").matches(":enabled"), "关联后可编辑");
        """, width=520)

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
            input(key, "15");
            assert($(key).checkValidity(), "单次允许 15 条");
          }
          assert(document.documentElement.scrollWidth <= innerWidth, "高级设置在窄屏不溢出");
          input("append_count", "16");
          advanced.open = false;
          const before = calls.length;
          await click("save");
          assert(advanced.open && calls.length === before, "数量非法时展开并阻止提交");
          input("append_count", "8");
          await click("save", {...sample.ready, settings:{...sample.ready.settings, initial_limit:15, append_count:8}});
          const counts = last().data.changes;
          assert(counts.initial_limit === 15 && counts.append_count === 8 &&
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
          await click("theme");
          await click("older", previous);
          assert(order() === "k-p" && $("older").disabled && !$("newer").disabled, "翻期重置筛选");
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

    def test_reader_evidence_and_return(self):
        self.exercise("""
          const story = document.querySelector("article");
          const jump = () => document.querySelector("#proof .primary").getAttribute("href");
          const marks = story.querySelectorAll(".claim");
          assert(marks.length === 2 && story.querySelector(".pdf"), "两处数字与本地 PDF");
          marks[0].click();
          assert(jump() === "/assets/pdf-espa?epoch=e1#page=1", "第 1 页");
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
          $("detail").querySelector(".claim").click();
          assert($("proof").innerText.includes("PST") && !$("proof").querySelector(".pdf"), "网页依据");
        """, query="", startup="""
          pdfFiles.add("/assets/pdf-espa?epoch=e1");
          sample.ready.issue_days = [sample.issue.day];
          responses.splice(0, 1, sample.ready, sample.issue);
        """)

    def test_reader_rejects_ambiguous_claims_and_missing_files(self):
        self.exercise("""
          assert(!document.querySelector("#stories .claim, #stories .pdf"), "缺失 PDF 禁止跳转");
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
          assert($("paper-status").innerText.includes("打开当前库") && !$("stories").childElementCount,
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
