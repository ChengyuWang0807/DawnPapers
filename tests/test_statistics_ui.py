"""用临时浏览器和统计接口的合成响应验证设置页、筛选、图表和下载。"""

import unittest

if __package__:
    from . import test_frontend as browser
else:
    import test_frontend as browser


START = """
responses[0] = sample.ready;
const today = "2026-12-29";
const task = {day:today, kind:"initial", status:"done", started_at:today+"T07:30:00+08:00",
  seconds:90, saved:2, briefs:1, pdf_count:1, found:300, checked:20, retries:0, automatic:false,
  cli:"Codex CLI", model:null, calls:3, write_calls:2, input_tokens:100, output_tokens:20,
  cached_input_tokens:60, total_tokens:120, usage_state:"full", select_tokens:90, write_tokens:30,
  stage_ms:{collect:1432, verify:721, select:533, write:3250}};
const wait = () => new Promise(resolve=>setTimeout(resolve,25));
const openStats = async rows => {
  responses.push({today,rows}); $("open-statistics").click(); await wait();
  assert($("statistics")?.open && !$("stats-report").hidden,"打开统计页");
};
const choose = (group,key) => $("stats-"+group).querySelector('[value="'+key+'"]').click();
const kpis = () => [...$("stats-overview").querySelectorAll("strong")].map(el=>el.innerText).join("|");
const details = () => $("stats-rows").querySelectorAll("details");
const bars = () => $("stats-trend").querySelector("svg").getAttribute("aria-label");
let download;
URL.createObjectURL = file => {download=file; return "blob:test";};
HTMLAnchorElement.prototype.click = function(){};
const csv = async () => {
  responses.push({today,rows:[]});
  download=undefined;
  $("stats-export").click();
  await wait();
  assert(new Uint8Array(await download.arrayBuffer()).slice(0,3).join()==="239,187,191","UTF-8 BOM");
  return (await download.text()).split("\\r\\n");
};
"""


@unittest.skipUnless(browser.BROWSER, "需要 Chromium、Chrome 或 Edge")
class StatisticsTests(unittest.TestCase):
    exercise = browser.FrontendTests.exercise

    def test_completed_costs_views_and_csv(self):
        self.exercise("""
          const previous = "2026-12-28";
          await openStats([
            {...task,kind:"update",status:"running"}, {...task,status:"retry_wait",kind:"append"},
            {...task,kind:"append",status:"failed",total_tokens:30,seconds:10,saved:0,
              input_tokens:null,output_tokens:null,model:"=秘密",topic:"内部内容"},
            task, {...task,day:previous,status:"cancelled",seconds:80,retries:1},
          ]);
          assert(last().path==="/statistics?epoch=e1" && last().method==="GET","当前库只读查询");
          assert(kpis()==="270|135|3 分 0 秒|33.3%",kpis());
          $("stats-help").click();
          assert(!$("stats-guide").hidden && $("stats-guide").innerText.includes("平均值") &&
            $("stats-help").getAttribute("aria-expanded")==="true","当页说明统计口径");
          $("stats-help").click();
          assert($("stats-guide").hidden, "可折叠说明");
          const note = $("stats-scope").innerText;
          assert(note.includes("1 进行中") && note.includes("1 等待重试") && note.includes("68 Token"),note);
          assert(bars().includes(today+" 150") && bars().includes(previous+" 120") && bars().includes("无记录") &&
            $("stats-trend").querySelectorAll("rect:not(.stats-hit)").length===5,"未拆分合计保留，缓存不重复计入");
          assert(!document.querySelector(".stats-more"), "折叠时不创建明细");
          details()[3].querySelector("summary").click(); await wait();
          const more = details()[3].innerText;
          assert(more.includes("Codex CLI") && more.includes("缓存输入　60") && more.includes("写卡　3,250 毫秒"),more);
          choose("metric","seconds");
          assert(details()[3].open && bars().includes(today+" 100"),"切换指标时保留已展开明细");
          let lines = await csv();
          assert(lines.length===6 && lines[4].includes('"3250"') && !lines.join().includes("秘密") &&
            !lines.join().includes("内部内容"),"逐行原值导出，过滤原文");
          choose("view","days");
          lines = await csv();
          assert(details().length===2 && lines.length===3 && lines[1].includes('"100","150"') &&
            details()[0].innerText.includes("4 个任务"),"按期只合计已结束任务");
          choose("view","first");
          assert(kpis()==="240|120|2 分 50 秒|50%" && (await csv()).length===3 &&
            bars().includes(today+" 90"),"只比首批");
          assert(calls.length===5,"初次打开和三次导出检查库，筛选不重复读取");
        """, startup=START)

    def test_dates_partial_unknown_and_zero(self):
        self.exercise("""
          const missing = {input_tokens:null,output_tokens:null,cached_input_tokens:null,write_calls:null};
          await openStats([
            {...task,kind:"draft",day:"2026-12-30"}, task,
            {...task,kind:"append",total_tokens:150,usage_state:"partial",seconds:null},
            {...task,day:"2026-12-28",kind:"brief",usage_state:"none",total_tokens:0,...missing},
            {...task,day:"2026-12-27",kind:"generate",usage_state:"legacy"},
            {...task,day:"2026-12-26",kind:"generate",usage_state:"unknown",total_tokens:null,...missing},
            {...task,day:"2026-12-01"}, {...task,day:"2026-11-30"},
          ]);
          assert(kpis()==="390|0|6 分 0 秒|100%" && $("stats-overview").innerText.includes("有效 1 期"),kpis());
          assert(bars().includes(today+" 270*") && bars().includes("12-28 0") &&
                 bars().includes("12-26 未记录") && bars().includes("12-27 120*"),bars());
          details()[4].open=true; await wait();
          assert(details()[4].innerText.includes("写卡请求　—"),"旧任务不虚构请求数");
          choose("range","week");
          assert(details().length===3 && $("stats-from").value==="2026-12-28","北京时间周一");
          choose("range","month");
          assert(details().length===6,"本月");
          choose("range","30");
          assert(details().length===7,"近 30 天");
          choose("range","today");
          assert(kpis()==="270|—|1 分 30 秒|100%" && $("stats-scope").innerText.includes("记录不全"),kpis());
          choose("range","custom");
          input("stats-from","2026-12-30");
          assert($("stats-export").disabled && $("stats-report").hidden,"日期倒置不导出旧结果");
          input("stats-to","2026-12-30");
          assert(details().length===1 && (await csv())[1].includes("前夜准备"),"目标日查看备稿");
          choose("view","first");
          assert($("stats-export").disabled && !details().length,"备稿不归首批");
          choose("range","7");
          assert(details().length===1 && kpis()==="120|120|1 分 30 秒|100%","生成不归首批");
        """, startup=START)

    def test_no_tasks_clear_chart_and_restore_selected_metric(self):
        self.exercise("""
          await openStats([task]);
          choose("metric","seconds");
          choose("range","custom");
          input("stats-from","2026-12-22");
          assert(bars().includes("2026-12-22 无记录") && bars().includes(today+" 90"),"保留有间隔的日期");
          input("stats-to","2026-12-22");
          for (const view of ["tasks","days","first"]) {
            choose("view",view);
            window.dispatchEvent(new Event("resize"));
            assert(!$("stats-trend").querySelector("svg") && !$("stats-legend").children.length,
                   "无记录时不画刻度、图例，调整窗口也不重画");
            assert(!$("stats-overview").offsetHeight && !$("stats-scope").offsetHeight &&
                   $("stats-view").offsetHeight && !details().length && $("stats-export").disabled,
                   "无记录只保留筛选和提示，允许切回其他视图");
            assert($("stats-message").innerText==="这一天没有运行记录。","无任务不提示旧记录");
          }
          input("stats-from","2026-12-19");
          assert($("stats-message").innerText==="所选日期没有运行记录。","多日范围使用准确提示");
          choose("range","7");
          assert(!$("stats-message").innerText && bars().includes(today+" 90") && $("stats-overview").offsetHeight &&
                 details().length===1 && !$("stats-export").disabled,"恢复原用时指标、明细和导出");
        """, startup=START)

    def test_first_filter_only_mentions_legacy_generation_in_range(self):
        self.exercise("""
          await openStats([{...task,kind:"draft"},{...task,day:"2026-12-28",kind:"generate"}]);
          choose("view","first");
          assert($("stats-message").innerText.includes("旧版生成记录") && $("stats-message").innerText.includes("按任务"),
                 "选期有无法判断首批的旧版生成记录");
          choose("range","today");
          assert($("stats-message").innerText==="所选日期没有首批任务。" && !$("stats-trend").querySelector("svg"),
                 "只有备稿，不受选期外的旧记录影响");
          choose("view","tasks");
          assert(details().length===1 && bars().includes(today+" 120") && !$("stats-export").disabled,
                 "切换回按任务可看备稿");
        """, startup=START)

    def test_no_finished_tasks_and_failed_only(self):
        self.exercise("""
          await openStats([{...task,status:"retry_wait"},
            {...task,day:"2026-12-28",status:"failed",saved:0,briefs:0}]);
          choose("range","today");
          assert(kpis()==="—|—|—|—" && bars().includes("未结束") && details().length===1,
                 "仅有待重试任务不显示零完成率或已结束开销");
          choose("range","custom");
          input("stats-from","2026-12-28"); input("stats-to","2026-12-28");
          assert(kpis()==="120|120|1 分 30 秒|0%" && $("stats-scope").innerText.includes("无新增"),
                 "失败仍计入开销，没有新增正文不分摊");
        """, startup=START)

    def test_long_stages_and_overlapping_export(self):
        self.exercise("""
          await openStats([{...task,stage_ms:{collect:154380,verify:500,write:10000,select:null}}]);
          const item=details()[0];
          item.open=true; await wait();
          assert(item.innerText.includes("采集　2 分 34.4 秒") && item.innerText.includes("核验　500 毫秒") &&
            item.innerText.includes("写卡　10 秒") && item.innerText.includes("筛选　—"), "长阶段便于阅读");
          item.open=false; await wait(); item.open=true; await wait();
          assert(item.querySelectorAll(".stats-more").length===1,"重新展开不重复创建明细");
          const original=window.fetch;
          let release;
          window.fetch=async (path,options)=>{
            const reply=await original(path,options);
            await new Promise(resolve=>{release=resolve;});
            return reply;
          };
          responses.push({today,rows:[task]});
          $("stats-export").click(); await wait();
          choose("view","days"); release(); await wait();
          assert(!download && !$("stats-export").disabled,"改变筛选后不导出迟到的上一视图");
          window.fetch=original;
          const [header,values]=await csv();
          assert(header.includes("采集（毫秒）") && values.includes('"154380"'),"CSV保留原始毫秒数");
        """, startup=START)

    def test_draft_isolation_empty_and_stale(self):
        self.exercise("""
          input("research_preference","保留草稿");
          await openStats([]);
          assert($("stats-export").disabled && $("stats-message").innerText.includes("还没有运行记录"),"空库");
          assert(!$("stats-trend").querySelector("svg") && !$("stats-overview").offsetHeight,"空库不显示空图");
          $("stats-back").click(); await wait();
          assert($("research_preference").value==="保留草稿" && !$("save").disabled && window.onbeforeunload,"保留修改");
          window.confirm=()=>true;
          await click("pick",sample.existing);
          assert($("open-statistics").hidden,"切换预览隐藏统计");
          await click("cancel");
          responses.push("timeout",{code:"stale_library"});
          $("open-statistics").click(); await wait();
          $("stats-message").querySelector("button").click(); await wait();
          assert($("stats-message").innerText.includes("已切换") && $("stats-export").disabled,"库已切换");
          $("stats-back").click(); await wait();
          assert($("research_preference").value==="保留草稿" && !$("statistics"),"失败不丢失设置");
        """, startup=START)

    def test_no_export_when_other_window_switched_libraries(self):
        self.exercise("""
          await openStats([task]);
          responses.push({code:"stale_library"});
          $("stats-export").click(); await wait();
          assert(!download && $("stats-export").disabled && $("stats-message").innerText.includes("已切换") &&
            $("stats-report").hidden && $("stats-range").hidden, "其他窗口切库后不导出旧库");
        """, startup=START)

    def test_late_response_after_switch(self):
        self.exercise("""
          const original = window.fetch;
          let finish;
          window.fetch = async (path, options) => {
            const reply = await original(path,options);
            if (path==="/statistics?epoch=e1") await new Promise(resolve=>{finish=resolve;});
            return reply;
          };
          responses.push({today,rows:[task]});
          $("open-statistics").click(); await wait();
          assert($("stats-export").disabled && $("stats-report").hidden,"读取中无旧数据");
          $("stats-back").click();
          await click("pick",sample.existing);
          await click("save",{...sample.ready,library_epoch:"e2",display_path:"D:/B"});
          await openStats([]);
          finish(); await wait();
          assert(last().path==="/statistics?epoch=e2" && !details().length && $("stats-export").disabled,
                 "上个库的响应不覆盖当前库");
        """, startup=START)

    def test_night_and_narrow(self):
        self.exercise("""
          localStorage.setItem("dawn-theme","night");
          await openStats([task]);
          assert($("statistics").classList.contains("night"),"跟随夜间主题");
          choose("range","custom");
          details()[0].open=true; await wait();
          const frame=document.createElement("iframe");
          frame.width=360; frame.height=760; frame.style.border="0";
          frame.srcdoc="<!doctype html><body></body>";
          await new Promise(resolve=>{frame.onload=resolve;document.body.append(frame);});
          const doc=frame.contentDocument;
          doc.body.innerHTML=$("statistics").outerHTML;
          await Promise.all([...document.querySelectorAll("link[rel=stylesheet]")].map(sheet =>
            new Promise((resolve,reject)=>{
              const style=sheet.cloneNode();
              style.onload=resolve; style.onerror=reject; doc.head.append(style);
            })));
          const box=doc.getElementById("statistics");
          for (const width of [360,900,1366]) {
            frame.width=width;
            assert(box.clientWidth>0 && box.scrollWidth<=box.clientWidth && doc.documentElement.scrollWidth<=width &&
              doc.getElementById("stats-export").getBoundingClientRect().right<=width,"窗口横溢 "+width);
          }
        """, startup=START)
