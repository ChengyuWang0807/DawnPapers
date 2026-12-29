"""用临时浏览器和模拟的版本响应验证应用内更新，不访问网络和安装目录。"""

import unittest

if __package__:
    from . import test_frontend as browser
else:
    import test_frontend as browser


START = """
const info = {current:"1.0.5", available:"1.0.6", can_install:true, enabled:true, status:"ok", wait:86400,
              notes:"https://example.org/notes", download:"https://example.org/package.zip"};
const step = (stage, message="") => ({...info, install:{stage, message, target:info.available}});
const done = {...step("done"), current:info.available, available:"", download:"", can_install:false};
responses[0] = {...sample.ready, updates:step("idle")};
const installButton = () => $("version-install");
const text = () => $("version-result").innerText;
const wait = (ms=20) => new Promise(resolve=>setTimeout(resolve,ms));
const timer = window.setTimeout;
window.setTimeout = (fn,ms,...args) => timer(fn, ms===1500 ? 5 : ms, ...args);
"""


@unittest.skipUnless(browser.BROWSER, "无 Chromium 浏览器")
class UpdateUITests(unittest.TestCase):
    exercise = browser.FrontendTests.exercise

    def run_page(self, scenario, startup=""):
        self.exercise(scenario, width=360, query="?settings=1#program-updates", startup=START + startup)

    def test_install_guard_and_failure(self):
        self.run_page("""
          assert(!installButton().hidden && $("version-hint").innerText.includes("重启"), "先提示重启");
          input("research_preference","草稿");
          installButton().click();
          assert(installButton().disabled && calls.length===1 && $("research_preference").value==="草稿","未保存");
          $("cancel").click(); await wait();
          $("custom-plan").click();
          assert(installButton().disabled, "高级设置");
          $("cancel").click();
          responses.push(sample.existing);
          $("pick").click();
          assert(installButton().disabled, "忙碌");
          await idle();
          assert(installButton().disabled && $("version-hint").innerText.includes("资料库"), "切换预览");
          $("cancel").click();
          responses.push({code:"busy", message:"正在出刊，请稍后再试。"});
          installButton().click(); await wait();
          assert(text().includes("出刊") && !installButton().disabled, "明确拒绝后允许重试");
          responses.push(step("checking"),step("failed","校验未通过"));
          installButton().click(); installButton().click();
          assert($("setup").inert && $("version-check").disabled && $("automatic-check").disabled, "安装期间锁定");
          await wait();
          const posts = calls.filter(c=>c.data?.action==="install");
          assert(posts.length===2 && posts.every(c=>c.path==="/updates" && c.method==="POST" &&
                 c.token===sessionToken && JSON.stringify(c.data)==='{"action":"install","target":"1.0.6"}'), "只传目标");
          assert(text().includes("校验未通过") && !$("setup").inert && !$("version-download").hidden, "失败可手动下载");
          responses.push({...info,can_install:false,status:"access"});
          $("version-check").click(); await wait();
          assert(installButton().hidden && !text().includes("登录") && text().includes("网络"), "无安装能力与公开访问提示");
          responses.push({...info,status:"limit"});
          $("version-check").click(); await wait();
          assert(text().includes("频率") && !text().includes("登录"), "限流与访问失败分开");
          assert(document.documentElement.scrollWidth<=innerWidth, "窄屏不溢出");
        """)

    def test_reopen_while_downloading(self):
        self.run_page("""
          await wait();
          assert($("setup").inert && text().includes("下载") && installButton().hidden, "重开后显示实际阶段 " + text());
          nextPoll(); await wait();
          assert(!$("setup").inert && calls.every(c=>c.method==="GET") && text().includes("校验未通过"),
                 "只读跟进，不重复提交");
        """, """
          responses[0].updates=step("downloading");
          responses.push(step("downloading"),step("failed","校验未通过"));
          let nextPoll;
          window.setTimeout = (fn,ms,...args) => ms===1500 ? (nextPoll=fn) : timer(fn,ms,...args);
        """)

    def test_program_diagnostics(self):
        self.run_page("""
          const link=$("version-diagnostic"), summary=$("diagnostic-text");
          assert(link.hidden && $("version-check").innerText==="检查程序版本" &&
                 $("version-cost").innerText.includes("不消耗 Codex 额度"), "版本检查和安装分离");
          const failed=step("failed","secret");
          failed.install.failure_stage="verifying";
          responses.push(failed);
          installButton().click(); await wait(); link.click();
          assert(summary.value.includes("校验安装包") && summary.value.includes("1.0.5") &&
                 summary.value.includes("1.0.6") && !summary.value.includes("secret") &&
                 !summary.value.includes("example.org"), "安装阶段及目标版本，不复制日志或下载链接");
          $("diagnostic-close").click();
          responses.push({...info,status:"limit"});
          $("version-check").click(); await wait(); link.click();
          assert(summary.value.includes("访问频率受限") && !summary.value.includes("校验安装包"),"版本检查错误");
          $("diagnostic-close").click();
          responses.push(info);
          $("version-check").click(); await wait();
          assert(link.hidden && calls.filter(c=>c.data?.action==="install").length===1, "恢复后隐藏，不重新安装");
        """)

    def test_rollback_diagnostic_on_reopen(self):
        self.run_page("""
          $("version-diagnostic").click();
          const result=$("diagnostic-text").value;
          assert(result.includes("已回退") && result.includes("切换版本及重启") &&
                 result.includes("目标版本 1.0.6") && !result.includes("secret") &&
                 calls.every(c=>c.method==="GET"),"明确回退并只读显示");
        """, """
          const restored=step("rolled_back","secret");
          restored.install.failure_stage="restarting";
          responses[0].updates=restored;
        """)

    def test_lost_reply_and_version_mismatch(self):
        self.run_page("""
          responses.push("timeout",done,{...sample.ready,updates:{...done,current:"1.0.5"}});
          installButton().click(); await wait();
          assert(!$("version-resume").hidden && text().includes("尚未确认") && last().path==="/bootstrap",
                 "服务响应并不等于已更新");
          responses.push(step("failed","恢复失败"));
          $("version-resume").click(); await wait();
          assert(last().method==="GET" && calls.filter(c=>c.method==="POST").length===1 &&
                 text().includes("恢复失败"), "重连只查状态");
        """)

    def test_reconnect_and_reload(self):
        for stage, snapshot in (("done", "done"), ("rolled_back", 'step("rolled_back")')):
            with self.subTest(stage=stage):
                self.run_page("""
                  if (!sessionStorage.checked) {
                    responses.push(step("downloading"), step("verifying"), step("restarting"), "timeout",
                                   finalState, {...sample.ready,updates:finalState});
                    installButton().click();
                    await wait(500);
                    throw Error("未刷新 " + text());
                  }
                  assert($("program-updates").open && !$("setup").inert && calls.length===1,
                         "回到更新面板且不重复安装");
                  assert(text().includes(finalState===done ? "已更新至 1.0.6" : "已恢复到 1.0.5"), "显示核验结果");
                """, f"const finalState = {snapshot};\n" + """
                  if (sessionStorage.checked) responses[0] = {...sample.ready, updates:finalState};
                  const mock = window.fetch;
                  window.fetch = async (path, options) => {
                    const reply = await mock(path,options);
                    if (path==="/updates" && options.method==="POST") return new Response(reply.body,{status:202});
                    if (path==="/bootstrap" && calls.length>1) sessionStorage.checked="yes";
                    return reply;
                  };
                """)
