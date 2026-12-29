"""在临时页面验证本期渠道提醒与目录，不采集或启动任务。"""

import unittest

if __package__:
    from . import test_frontend_tasks as tasks
else:
    import test_frontend_tasks as tasks


SAMPLE = """
const time = h => day+"T"+h+":00:00+08:00";
const missed = ["08","11"].map(h => ({channel:"榜单",status:"partial",message:"返回范围不足",
  requested:[time(h),time("15")], gaps:[[time(h),time("12")]]}));
const coverage = [...missed, {channel:"公告",status:"complete",gaps:[[time("13"),time("14")]]},
  {channel:"论文",status:"failed",message:"超时"},
  ...["empty","complete","unchanged","unknown","running"].map(status=>({channel:status,status,count:0}))];
sample.issue.coverage = coverage;
const reminder = () => $("coverage-gaps");
const info = {day,coverage,sources:[{source_id:"归档",status:"complete",count:0,total:0}]};
"""


@unittest.skipUnless(tasks.browser.BROWSER, "无 Chromium 浏览器")
class CoverageTests(unittest.TestCase):
    exercise = tasks.TaskTests.exercise
    run_reader = tasks.TaskTests.run_reader

    def test_directory_and_turn(self):
        self.run_reader("""
          assert(!reminder().hidden && reminder().innerText==="3 个渠道未查完" && calls.length===2, "按渠道计数，不预取");
          responses.push(info);
          reminder().click(); await settle();
          const box = $("catalog"), toggle = find("#catalog .coverage-toggle");
          assert(box.open && last().path==="/sources?epoch=e1&day="+day && !box.innerText.includes("归档") &&
                 box.innerText.includes("08:00") && box.innerText.includes("11:00") &&
                 box.innerText.includes("返回范围不足") && box.innerText.includes("超时") &&
                 box.innerText.includes("公告") && !box.innerText.includes("empty"), "仅看缺口和各段原因");
          toggle.focus(); toggle.click();
          assert(box.innerText.includes("归档") && document.activeElement===toggle, "同窗查看全部并保留焦点");
          toggle.click();
          assert(!box.innerText.includes("归档") && calls.length===3 && taskCalls.length===1, "切换不重查");
          box.close();
          await click("older", {...sample.issue,day:ready.issue_days[1],coverage:coverage.slice(4)});
          assert(reminder().hidden, "零入选或无覆盖时段不算缺口");
          await click("newer", sample.issue);
          assert(!reminder().hidden, "返回本期恢复提醒");
        """, SAMPLE + 'ready.issue_days.push("2026-12-25");')

    def test_widths(self):
        # 桌面 Chrome 的最小窗口可能宽于 360，用独立视口加载同一份页面和样式。
        self.run_reader("""
          const frame = document.createElement("iframe");
          frame.height=800;
          frame.style.border="0";
          frame.srcdoc="<!doctype html><body></body>";
          await new Promise(resolve=>{ frame.onload=resolve; document.body.append(frame); });
          const doc=frame.contentDocument;
          doc.body.innerHTML=$("paper").outerHTML;
          await Promise.all([...document.querySelectorAll("link[rel=stylesheet]")].map(sheet =>
            new Promise((resolve,reject)=>{
              const style=sheet.cloneNode();
              style.onload=resolve; style.onerror=reject; doc.head.append(style);
            })));
          for (const width of [360,900,1024,1360]) {
            frame.width=width;
            doc.documentElement.classList.toggle("night",width<1000);
            const nav=doc.getElementById("filters"), button=doc.getElementById("coverage-gaps");
            assert(frame.contentWindow.innerWidth===width && nav.scrollWidth<=nav.clientWidth &&
                   button.offsetWidth && button.getBoundingClientRect().right<=width &&
                   doc.documentElement.scrollWidth<=width, "信息源提醒不溢出 "+width);
          }
        """, SAMPLE)

    def test_job_replaces_channel_and_ignores_drafts(self):
        self.run_reader("""
          assert(reminder().innerText==="2 个渠道未查完", "同名渠道整组替换，其他渠道保留");
          taskReplies.push({...state,job:{...done,draft:true}});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          assert(reminder().innerText==="3 个渠道未查完", "忽略预备稿");
          taskReplies.push({...state,job:{...done,day:"2026-12-25"}});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          assert(reminder().innerText==="3 个渠道未查完", "忽略异日任务");
        """, SAMPLE + """
          taskReplies.push({...state,job:{...done,coverage:[
            {channel:"榜单",status:"complete"},{channel:"论文",status:"empty"},...missed.map(r=>({...r,channel:"补查"}))]}});
        """)

    def test_empty_failure(self):
        self.run_reader("""
          assert(!reminder().hidden && reminder().innerText==="1 个渠道未查完", "空库失败可看缺口");
          responses.push({...info,coverage:missed});
          reminder().click(); await settle();
          assert($("catalog").open && $("catalog").innerText.includes("榜单") &&
                 last().path==="/sources?epoch=e1", "空库只按需读取当天目录");
          $("catalog").close();
          taskReplies.push({...state,revision:0,job:{...job,day:"2026-12-25",status:"failed"}});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          assert(reminder().hidden, "空库不显示前一天的任务");
        """, SAMPLE + """
          ready.issue_days=[]; responses.pop();
          taskReplies.push({...state,revision:0,job:{...job,action:"generate",status:"failed",coverage:missed}});
        """)

    def test_same_day_scan_replaces_gaps_without_changing_revision(self):
        self.run_reader("""
          const card=find("#stories article");
          assert(reminder().innerText==="3 个渠道未查完", "初始缺口");
          const checked=["论文","榜单","公告"].map(channel=>({channel,status:"empty",covered:null}));
          taskReplies.push({...state,job:{...done,coverage:checked}});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          assert(reminder().hidden && card.isConnected && calls.length===2, "修订号不变也能清掉缺口，无需全量读取");
        """, SAMPLE+"taskReplies.push(state);")
