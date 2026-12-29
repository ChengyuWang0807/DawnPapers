"""模拟任务、来源与空间接口。临时浏览器不连接服务，不创建真实任务。"""

import unittest

if __package__:
    from . import test_frontend as browser
else:
    import test_frontend as browser


START = """
const day = sample.issue.day;
const ready = {...sample.ready, issue_days:[day]};
ready.settings.append_count = 7;
ready.settings.directions = ["AI Infra"];
const job = {job_id:"job-1", day, action:"append", status:"running", stage:"正在核对原文",
  saved:0, target:7, briefs:0, pdf_count:0, reason:null, first_new_card_id:null,
  coverage:[{channel:"样本源",status:"partial",count:2}], warnings:[], found:2,
  started_at:new Date().toISOString()};
const state = {today:day, revision:1, job:null, prepared:0, next_run:null, schedule_status:null};
const done = {...job,status:"done",saved:1,pdf_count:1,stage:"已保存",first_new_card_id:"new"};
const updated = {...sample.issue,revision:2,cards:[...sample.issue.cards,
  {...sample.issue.cards[0],card_id:"new",title:"新卡标题"}]};
const settle = (delay=15) => new Promise(resolve => setTimeout(resolve,delay));
const lastTask = () => taskCalls.at(-1);
const find = s => document.querySelector(s);
responses.splice(0,1,ready,sample.issue);
"""

WAITING = """
const wait = {...job,action:"generate",automatic:true,status:"retry_wait",stage:"等待重试",
  checked:1,total:4,next_retry_at:day+"T09:15:00+08:00"};
const scheduled = {...state,job:wait,next_run:day+"T21:30:00+08:00"};
Date.now=()=>Date.parse(day+"T09:14:40+08:00");
let check, delay;
const timer=window.setTimeout;
window.setTimeout=(fn,ms,...args)=>ms>=2000 ? (check=fn,delay=ms,0) : timer(fn,ms,...args);
taskReplies.push(scheduled);
"""


@unittest.skipUnless(browser.BROWSER, "无 Chromium 浏览器")
class TaskTests(unittest.TestCase):
    exercise = browser.FrontendTests.exercise

    def run_reader(self, scenario, setup="", width=1280):
        self.exercise("await settle();\n" + scenario, query="", startup=START + setup, width=width)

    def test_empty_create_poll_and_stop_polling(self):
        self.run_reader("""
          assert(taskCalls.length===1 && lastTask().path==="/tasks?epoch=e1" && !document.querySelector("article"),
                 "进入空库只读状态");
          assert(!$("generate").hidden && $("append").hidden && !$("generate-hint").hidden &&
                 $("generate-hint").innerText.includes("Codex"),"仅可生成，提示用量");
          const run = {...job,action:"generate",target:10};
          const result = {...done,action:"generate",first_new_card_id:"k-p"};
          taskReplies.push(run,result,{...state,job:result});
          responses.push(ready,sample.issue);
          $("generate").click(); $("generate").click();
          await settle();
          assert(taskCalls.length===2 && lastTask().method==="POST" && lastTask().token===sessionToken,"防双击");
          const body = lastTask().data;
          assert(body.request_id && body.action==="generate" && body.revision===0 && body.day===day &&
                 body.library_epoch==="e1" && Object.keys(body).length===5,"首次请求");
          assert(!$("task").hidden && !$("task-meter").hidden && $("task-meter").value===0 &&
                 $("task-meter").max===10 && $("task").innerText.includes("正在核对"),"从已保存零条起算");
          await settle(2150);
          assert(taskCalls[2].path==="/tasks/job-1?epoch=e1" && $("days").value===day && $("stories").children.length===3,
                 "首次出刊后打开日报");
          assert($("generate").hidden && !$("append").hidden && $("append").innerText.includes("7"),"新设置生效");
          const count = taskCalls.length;
          await settle(2100);
          assert(taskCalls.length===count && !responses.length && !taskReplies.length,"终态停止轮询");
        """, """
          responses.splice(0,2,{...ready,issue_days:[]});
          taskReplies.push({...state,revision:0});
        """)

    def test_running_publications_appear_without_interrupting_reading(self):
        self.run_reader("""
          const first = {...job,action:"generate",saved:1,published_revision:1,first_new_card_id:"k-p"};
          const next = {...first,saved:2,published_revision:2};
          const one = {...sample.issue,cards:sample.issue.cards.slice(0,1)};
          const two = {...sample.issue,revision:2,cards:sample.issue.cards.slice(0,2)};
          const end = {...next,status:"done"};
          taskReplies.push({...first,saved:0,published_revision:undefined,first_new_card_id:null},
                           first,first,next,end,{...state,revision:2,job:end});
          $("generate").click(); await settle();
          assert(!$("stories").children.length && $("task-view").hidden, "只有线索时不提前展示内容");
          responses.push(ready,one);
          await tick();
          const article=find("#stories .lead"), button=article.querySelector(".expand");
          assert($("stories").children.length===1 && !$("task-view").hidden && !$("task-stop").hidden &&
                 $("task-meter").value===1 && pdfChecks===1,"任务未结束就能看第一条");
          button.click();
          const requestCount=calls.length;
          await tick();
          assert(calls.length===requestCount && $("detail").open,"相同版本不重复取正文");
          responses.push(two);
          await tick();
          assert($("stories").children.length===2 && $("detail").open && button.isConnected &&
                 pdfChecks===1 && $("task-meter").value===2,"新卡不打断详情或重查旧 PDF");
          $("detail").close(); await settle();
          assert(button===document.activeElement,"关闭详情回到原来的按钮");
          responses.push(ready,two);
          await tick();
          assert($("stories").children.length===2 && $("task-stop").hidden && button===document.activeElement &&
                 pdfChecks===1 && !taskReplies.length && !responses.length,"收尾不丢焦点、不重复追加");
        """, """
          let tick,pdfChecks=0;
          const timer=window.setTimeout, fetchMock=window.fetch;
          window.setTimeout=(fn,ms,...args)=>ms>=2000 ? (tick=fn,0) : timer(fn,ms,...args);
          window.fetch=(path,options)=>{
            if(options.method==="HEAD") pdfChecks++;
            return fetchMock(path,options);
          };
          pdfFiles.add("/assets/pdf-espa?epoch=e1");
          responses.splice(0,2,{...ready,issue_days:[]});
          taskReplies.push({...state,revision:0});
        """)

    def test_resume_while_reading_receives_new_cards_without_displacing_the_opener(self):
        self.run_reader("""
          const opener = find("#stories .lead .open-story");
          opener.click();
          const other = {...job,published_revision:2,saved:1,first_new_card_id:"new"};
          taskReplies.push({...state,job:other,revision:2});
          responses.push(updated);
          Object.defineProperty(document,"hidden",{value:false,configurable:true});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          assert($("stories").childElementCount===4 && opener.isConnected && $("detail").open &&
                 !responses.length && !$("task-view").hidden, "切回页面时可接收新增但不打断阅读");
          $("detail").close(); await settle();
          assert(document.activeElement===opener && taskCalls.every(c=>c.method==="GET"), "只恢复位置，不自动生成");
        ""","taskReplies.push({...state,job});")

    def test_external_task_respects_filter_and_preparation(self):
        self.run_reader("""
          $("sources").value="X"; $("sources").dispatchEvent(new Event("change"));
          const original=find("#stories article");
          const draft={...job,day:"2026-12-27",draft:true,published_revision:2,first_new_card_id:"other"};
          taskReplies.push({...state,job:draft},draft);
          const start=calls.length;
          await tick(); await tick();
          assert(calls.length===start && $("task-view").hidden,"前夜预备稿不触发读稿");
          Object.defineProperty(document,"hidden",{value:false,configurable:true});
          taskReplies.push({...state,job},{...job,saved:1,published_revision:2,first_new_card_id:"new"});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          responses.push(updated);
          await tick();
          assert(original.isConnected && $("sources").value==="X" && $("stories").children.length===1 &&
                 !$("task-view").hidden && !responses.length,"其他窗口开始追加仍保留当前筛选");
          $("task-view").click(); await settle();
          assert($("task-view").textContent.includes("清除筛选") && $("sources").value==="X","等待用户决定是否清除");
          $("task-view").click(); await settle();
          assert(find(".fresh").dataset.cardId==="new" && taskCalls.every(c=>c.method==="GET"),
                 "进行中允许主动定位，不重复提交任务");
        """, """
          let tick;
          const timer=window.setTimeout;
          window.setTimeout=(fn,ms,...args)=>ms>=2000 ? (tick=fn,0) : timer(fn,ms,...args);
          taskReplies.push(state);
        """)

    def test_empty_single_long_title_briefs_and_reading_position(self):
        self.run_reader("""
          assert(!$("generate").hidden && !$("paper-status").hidden && !$("stories").children.length,
                 "空库可生成");
          const title = "UnbrokenOriginalTitle".repeat(6);
          const first = {...sample.issue.cards[0],display_name:null,original_title:title,
            summary:"合成样本中只改变一项参数，核对延迟和吞吐量。".repeat(12)};
          const one = {...sample.issue,cards:[first]};
          const generated = {...done,action:"generate",first_new_card_id:first.card_id};
          taskReplies.push(generated,{...state,job:generated});
          responses.push(ready,one);
          $("generate").click(); await settle();
          $("task-close").click();
          const lead=find("#stories .lead");
          assert($("stories").children.length===1 && lead.querySelector(".landscape") &&
                 lead.querySelector(".work").innerText===title && lead.scrollWidth<=lead.clientWidth,
                 "仅一条，无配图，长原题完整换行");
          lead.querySelector(".expand").click();
          assert($("detail").scrollWidth<=$("detail").clientWidth && $("detail").innerText.includes(title),
                 "详情原题可读");
          $("detail").close(); $("theme").click();
          const briefs = [1,2,3].map(n=>({...sample.issue.cards[2],card_id:"b-"+n,product:"工具 "+n}));
          const more = {...one,revision:2,cards:[first,updated.cards.at(-1),...briefs]};
          const append = {...done,briefs:3};
          let release;
          const fetchMock = window.fetch;
          window.fetch = async (path,options) => {
            if (path.startsWith("/issues/")) await new Promise(resolve=>release=resolve);
            return fetchMock(path,options);
          };
          taskReplies.push(append,{...state,revision:2,job:append});
          responses.push(ready,more);
          $("append").click(); await settle();
          assert(lead.isConnected && !$("filters").hidden,"后台读取不清空原文");
          window.scrollTo(0,100);
          const previous=scrollY;
          release(); await settle();
          window.fetch=fetchMock;
          assert(scrollY===previous && document.documentElement.classList.contains("night"),"替换时保持阅读位置与主题");
          assert(document.querySelectorAll("#stories .brief").length===3 && !find(".brief img") &&
                 find(".brief").innerText.includes("北京时间") && !find(".fresh"),"三个无图短讯，未主动跳走");
          $("task-view").click(); await settle();
          const target=find("#stories .fresh");
          assert(target.dataset.cardId==="new" && target===document.activeElement,"定位并高亮新增");
          target.querySelector(".expand").click(); $("detail").close();
          assert(target.matches(".fresh") && document.documentElement.scrollWidth<=innerWidth,
                 "查看详情后保留标记，整页无横向溢出");
          taskReplies.push(append,{...state,revision:3,job:append});
          responses.push(ready,"timeout");
          $("append").click(); await settle();
          assert(target.isConnected && !$("task-read").hidden,"刷新失败仍能阅读原刊并重查");
        """, """
          responses.splice(0,2,{...ready,issue_days:[]});
          taskReplies.push({...state,revision:0});
        """, width=390)

    def test_append_filter_and_view(self):
        self.run_reader("""
          $("theme").click();
          $("sources").value="X"; $("sources").dispatchEvent(new Event("change"));
          assert(taskCalls.length===1 && !find(".brief img"),"浏览不启动任务");
          taskReplies.push(done,{...state,revision:2,job:done});
          responses.push(ready,updated);
          $("append").click(); $("append").click();
          await settle();
          const post = taskCalls.filter(x=>x.method==="POST");
          assert(post.length===1 && post[0].path==="/tasks" && post[0].data.action==="append" &&
                 post[0].data.revision===1 && !("target" in post[0].data),"使用本期修订号和库中目标");
          assert($("sources").value==="X" && document.documentElement.classList.contains("night") &&
                 $("stories").children.length===1, "保持筛选与主题");
          assert($("task-count").textContent.includes("PDF 1") && $("task-info").textContent.includes("6 条未追加"),
                 "如实显示不足与 PDF 数");
          $("task-view").click(); await settle();
          assert($("task-view").innerText.includes("清除筛选") && $("sources").value==="X","不擅自清除");
          $("task-view").click(); await settle();
          assert(!$("sources").value && document.activeElement.dataset.cardId==="new","明确清除并定位");
          assert($("task-body").hidden && !find('[data-card-id="new"] img'),"收起小窗，无图不发请求");
          assert(document.documentElement.scrollWidth<=innerWidth,"小屏无横向溢出");
        """, "taskReplies.push(state);", width=520)

    def test_switch_job_while_syncing_and_old_retry(self):
        self.run_reader("""
          const next={...job,job_id:"next",stage:"另一项任务"};
          const fetchMock=window.fetch;
          let release;
          window.fetch=async (path,options)=>{
            if(path==="/bootstrap") await new Promise(resolve=>release=resolve);
            return fetchMock(path,options);
          };
          Object.defineProperty(document,"hidden",{value:false,configurable:true});
          taskReplies.push({...state,revision:2,job:next});
          responses.push(ready,updated);
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          assert($("task-stop").disabled && $("task-stage").innerText.includes(next.stage),"换任务先锁住旧操作");
          $("task-stop").click(); release(); await settle();
          assert(!$("task-stop").disabled && taskCalls.every(c=>c.method==="GET"),"未误停新任务");
          taskReplies.push({...state,revision:2,job:{...next,status:"cancelled",retryable:false}});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          $("task-retry").click();
          assert($("task-retry").hidden && $("task-info").textContent.includes("旧任务无法重试") &&
                 taskCalls.every(c=>c.method==="GET"),"旧库任务不可重试");
        ""","taskReplies.push({...state,job});")

    def test_slow_append_merges_feedback_in_both_orders(self):
        self.run_reader("""
          const mark=(id,key)=>find('[data-card-id="'+id+'"] button[value="'+key+'"]');
          const fetchMock=window.fetch;
          let finishPDF,finishPatch;
          window.fetch=async (path,options)=>{
            const result=await fetchMock(path,options);
            if(path.startsWith("/assets/pdf-espa?")) await new Promise(resolve=>finishPDF=resolve);
            if(path==="/feedback/k-r") await new Promise(resolve=>finishPatch=resolve);
            return result;
          };
          const saved={card_id:"k-p",favorite:true,interest:null,field_revisions:{favorite:1,interest:0}};
          updated.feedback={"k-p":{card_id:"k-p",favorite:false,interest:"interested",
                                   field_revisions:{favorite:0,interest:2}}};
          taskReplies.push(done,{...state,revision:2,job:done});
          responses.push(ready,updated,saved,{...saved,card_id:"k-r"});
          $("append").click(); await settle();
          mark("k-p","favorite").click(); await settle();
          mark("k-r","favorite").click(); await settle();
          finishPDF(); await settle(); finishPatch(); await settle();
          for(const [id,key] of [["k-p","favorite"],["k-p","interested"],["k-r","favorite"]])
            assert(mark(id,key).getAttribute("aria-pressed")==="true","刷新合并已保存的 "+id+" "+key);
          responses.push({...updated.feedback["k-p"],field_revisions:{favorite:2,interest:2}});
          mark("k-p","favorite").click(); await settle();
          assert(!last().data.favorite && last().data.field_revisions.favorite===1,"再次操作沿用最新字段修订");
        ""","taskReplies.push(state);")

    def test_view_new_after_failed_turn_reloads_the_target_day(self):
        self.run_reader("""
          $("task-recent").click();
          $("sources").value="X"; $("sources").dispatchEvent(new Event("change"));
          await click("older","timeout");
          assert($("days").value===past && !$("stories").childElementCount &&
                 $("paper-status").innerText.includes("无法读取"),"往期读取失败不保留旧正文");
          const fetchMock=window.fetch;
          let release,reads=0;
          window.fetch=async (path,options)=>{
            if(path.startsWith("/issues/")) { reads++; await new Promise(resolve=>release=resolve); }
            return fetchMock(path,options);
          };
          responses.push(updated);
          $("task-view").click(); $("task-view").click(); await settle();
          assert(reads===1 && $("task-view").disabled,"定位未完成时不重复读取");
          release(); await settle();
          assert(last().path==="/issues/"+day+"?epoch=e1" && $("days").value===day &&
                 !$("append").disabled && $("date").textContent===day.replaceAll("-",".") && $("sources").value==="X" &&
                 $("task-view").innerText.includes("清除筛选"),"先取回新增所在期，保留筛选");
          $("task-view").click(); await settle();
          assert($("days").value===day && document.activeElement.dataset.cardId==="new" &&
                 find(".fresh")===document.activeElement && taskCalls.length===1,"只在正确日期清筛选和定位");
        ""","""
          const past="2026-12-24";
          ready.issue_days.push(past);
          responses[1]=updated;
          taskReplies.push({...state,revision:2,job:done});
        """,width=375)

    def test_brief_first_and_original_card_without_numeric_claims(self):
        self.run_reader("""
          const rows = [...$("stories").children];
          assert(rows[0].classList.contains("brief") && !rows[0].querySelector("img") &&
            rows[0].innerText.includes("12.26 公告") && !rows[0].innerText.includes("北京时间"),"短讯保持刊序和日期精度");
          assert(rows[1].querySelector(".landscape") && !rows[2].classList.contains("lead"),"首张正常普通卡主图");
          assert(rows[2].querySelector(".follow-up") && !rows[2].querySelector(".see-original"),"无法定位只标记进展");
          rows[1].querySelector(".expand").click();
          const list=find("#detail .proof-list");
          assert(!list.open && !find("#detail .claim") && list.querySelectorAll(".proof-row").length===2,
                 "没有数字也能核对两份依据");
          list.open=true;
          const notes=list.querySelector("p").textContent;
          assert(notes.includes("发现渠道　榜单、推荐") && !notes.includes("arXiv") && notes.includes("未独立复现"),
                 "发现渠道去重，说明论文核验边界");
          assert(list.querySelector('[href$="#page=12"]') && list.innerText.includes("参考机器"),"原页和原文片段");
          list.querySelector("button").click();
          assert($("proof").open && $("proof").querySelector('[href$="#page=1"]'),"复用证据图");
          $("proof").close();
          const y=scrollY, scroll=$("detail").scrollTop;
          responses.push(previous);
          find("#detail .see-original").click(); await settle();
          assert($("previous").open && $("previous").innerText.includes("旧卡标题") &&
            last().path==="/issues/"+previous.day+"?epoch=e1","定位到原卡");
          $("previous").close();
          assert($("detail").open && $("days").value===day && scrollY===y &&
            $("detail").scrollTop===scroll && list.open,"关闭回到进展，不翻期或改筛选");
          $("detail").close();
          rows[0].querySelector(".expand").click();
          assert(!find("#detail .proof-list").textContent.includes("原始时间"),"只有公告日期时不补时分");
          $("detail").close();
          $("sources").value="GitHub Releases"; $("sources").dispatchEvent(new Event("change"));
          assert(!find("#stories .lead"),"仅剩不感兴趣的卡片时不提升为首张");
        """, """
          const [paper,release,brief]=sample.issue.cards;
          const previous={...sample.issue,day:"2026-12-22",cards:[{...paper,card_id:"old",title:"旧卡标题"}]};
          ready.issue_days.push(previous.day);
          sample.issue.cards=[{...brief,date_precision:"day"},
            {...paper,claims:[],discovered_via:["arXiv","榜单","榜单","推荐"],follow_up_to:"old",follow_up_day:previous.day},
            {...release,follow_up_to:"unavailable"}];
          sample.issue.feedback={"k-r":{favorite:false,interest:"dismissed"}};
          pdfFiles.add("/assets/pdf-espa?epoch=e1");
          taskReplies.push(state);
        """,width=520)

    def test_topic_guard_and_interrupted_retry(self):
        self.run_reader("""
          assert(!$("task-body").hidden && !$("task-retry").hidden && $("task-body").innerText.includes("任务中断"),
                 "重开页面可见手动重试");
          assert($("task-info").innerText.includes("按原条件") && $("task-info").innerText.includes("缺少的 5 条普通卡") &&
                 $("task-info").innerText.includes("不改写往期"), "只补原任务的缺额");
          taskReplies.push(job);
          $("task-retry").click(); $("task-retry").click(); await settle();
          assert(taskCalls.length===2 && lastTask().path==="/tasks/job-1/retry" && lastTask().data.request_id,
                 "只重试原任务一次");
          const stopped={...job,status:"cancelled",stage:"已停止"};
          taskReplies.push(stopped,{...state,job:stopped}); responses.push(ready,sample.issue);
          $("task-stop").click(); await settle();
          const count=taskCalls.length;
          $("append-options").open=true;
          for (const value of ["长".repeat(81),"https://example.org","我的账号"]) {
            input("once-topic",value); $("append").click();
            assert(!$("once-topic").checkValidity() && taskCalls.length===count,"不提交明显不合规主题");
          }
          taskReplies.push({code:"invalid_input",message:"请输入公开技术关键词"});
          input("once-topic","测试主题"); $("append").click(); await settle();
          assert(!$("append").disabled && $("once-topic").validationMessage.includes("公开技术关键词"),
                 "拒绝后可直接修正");
          taskReplies.push(job);
          input("once-topic","推理".repeat(40)); $("append").click(); await settle();
          assert(lastTask().data.topic.length===80 && taskCalls.length===count+2,"边界值只提交一次");
        """, """
          taskReplies.push({...state,job:{...job,status:"failed",stage:"任务中断",saved:2,reason:"重试补齐未完成的部分"}});
        """)

    def test_empty_failure_retry_has_details(self):
        self.run_reader("""
          assert(!$("generate").hidden && !$("task-body").hidden && !$("task-retry").hidden &&
                 $("task-info").innerText.includes("模型未完成") && $("task-info").innerText.includes("缺少的 3 条"),
                 "空库重开可见失败原因、缺额和重试");
          $("task-close").click(); $("task-recent").click();
          assert($("task-info").textContent.includes("样本源") && taskCalls.length===1,"仍可查失败来源");
          taskReplies.push(failed,{...state,revision:0,job:failed});
          responses.push(empty);
          $("task-retry").click(); await settle();
          const post=taskCalls[1];
          assert(post.path==="/tasks/job-1/retry" && post.data.library_epoch==="e1" && post.data.request_id &&
                 Object.keys(post.data).length===2 && !$("task").hidden && !$("task-retry").hidden,
                 "仅续原任务，再次失败仍显示详情");
        ""","""
          const empty={...ready,issue_days:[]};
          responses.splice(0,2,empty);
          const failed={...job,action:"generate",status:"failed",target:3,stage:"未全部完成",reason:"模型未完成"};
          taskReplies.push({...state,revision:0,job:failed});
        """,width=375)

    def test_retry_preserves_history_and_clears_switched_library(self):
        self.run_reader("""
          await click("older",past);
          const old=find("#stories article");
          const finished={...done,saved:job.target};
          taskReplies.push(finished,{...state,job:finished,revision:2}); responses.push(ready);
          $("task-retry").click(); await settle();
          assert(old && old.isConnected && $("days").value===past.day && last().path==="/bootstrap" &&
                 taskCalls[1].path==="/tasks/job-1/retry","重试不切走往期或重读往期正文");
          await click("open-library",{page:1,page_size:10,total:0,sources:[],items:[],attachment_bytes:0,pdf_count:0});
          taskReplies.push({code:"stale_library",message:"切库"});
          Object.defineProperty(document,"hidden",{value:false,configurable:true});
          document.dispatchEvent(new Event("visibilitychange")); await settle();
          assert($("daily-view").hidden && $("library").hidden && !$("stories").childElementCount &&
                 !$("library").childElementCount && $("reader-notice").innerText.includes("打开当前库"),
                 "回到旧标签页后清空日报、资料库和任务");
        ""","""
          const past={...sample.issue,day:"2026-12-24"};
          ready.issue_days.push(past.day);
          taskReplies.push({...state,job:{...job,status:"failed",saved:2}});
        """)

    def test_retry_wait_time_and_resume(self):
        self.run_reader("""
          assert(!$("task-body").hidden && $("task-info").innerText.includes("09:15") &&
                 !$("task-info").innerText.includes("21:30"),"显示自动重试时间，不混用常规计划");
          assert(!$("append").disabled && $("task-meter").hidden && delay===21000 &&
                 $("task-retry").innerText==="立即重试" && $("task-stop").innerText==="停止等待",
                 "等待期间允许追加，到点只读状态");
          taskReplies.push({...scheduled,job:{...wait,next_retry_at:null}});
          await check();
          assert(lastTask().path==="/tasks?epoch=e1" && delay===60000 && calls.length===2 &&
                 !/09:15|21:30/.test($("task-info").innerText),"无重试时间不猜测，不刷新日报");
          taskReplies.push(scheduled,{...wait,status:"running"});
          $("task-retry").click(); $("task-retry").click(); await settle();
          assert(taskCalls.filter(c=>c.method==="POST").length===1 && lastTask().path==="/tasks/job-1/retry" &&
                 $("append").disabled && !$("task-meter").hidden && delay===2000,"确认原任务后立即重试一次");
          taskReplies.push(wait,scheduled);
          await check();
          assert(!$("append").disabled && delay===21000 && calls.length===2,"重新等待解除锁定");
          const stopped={...wait,status:"cancelled",stage:"已停止"};
          taskReplies.push(scheduled,stopped,{...state,job:stopped}); responses.push(ready,sample.issue);
          $("task-stop").click(); await settle();
          assert(taskCalls.at(-2).path==="/tasks/job-1/cancel" && $("task-stop").hidden &&
                 delay===(document.hidden ? 300000 : 10000) && !$("task-info").innerText.includes("09:15"),"停止等待后不再提示自动重试");
        """, WAITING, width=375)

    def test_retry_wait_rollover_and_library_change(self):
        self.run_reader("""
          const tomorrow="2026-12-27";
          taskReplies.push({...scheduled,today:tomorrow,revision:0});
          responses.push(ready);
          $("task-retry").click(); await settle();
          assert($("task").hidden && $("append").hidden && $("days").value===day &&
                 taskCalls.every(c=>c.method==="GET"),"跨日保留往期，不提交昨日重试");
          taskReplies.push({...scheduled,today:tomorrow,revision:0,job:{...wait,day:tomorrow,job_id:"job-2"}});
          await check();
          taskReplies.push({code:"stale_library",message:"切库"});
          $("task-stop").click(); await settle();
          assert($("task").hidden && $("reader-notice").innerText.includes("已切换") &&
                 taskCalls.every(c=>c.method==="GET"),"切库后不停止旧库任务");
        """, WAITING)

    def test_retry_wait_allows_manual_append(self):
        self.run_reader("""
          taskReplies.push({...job,job_id:"manual"});
          $("append").click(); await settle();
          assert(lastTask().path==="/tasks" && lastTask().data.action==="append" &&
                 taskCalls.length===2 && $("task-stop").innerText==="停止" &&
                 $("task-retry").hidden && $("append").disabled,"等待时可直接追加并跟踪新任务");
        """, WAITING)

    def test_model_usage_is_collapsed_and_attempts_include_waits(self):
        self.run_reader("""
          $("task-recent").click();
          const details = find("#task-info details");
          assert(!details.open && details.textContent.includes("模型用量") &&
            details.textContent.includes("输入 4,123 · 输出 245 tokens") &&
            details.textContent.includes("写卡请求 2 次（不含筛选）") &&
            details.textContent.includes("2 次尝试，含等待 8 分 25 秒") &&
            !details.textContent.includes("3,998"), "输入不叠加缓存，标明累计时间含等待");
          assert($("task-count").textContent.includes("本次重试用时 25 秒"),"本次与累计分开");
        """, """
          taskReplies.push({...state,job:{...done,attempt:2,started_at:day+"T00:01:00+08:00",
            attempt_started_at:day+"T00:09:00+08:00",updated_at:day+"T00:09:25+08:00",
            usage:{input_tokens:4123,output_tokens:245,cached_input_tokens:3998,write_calls:2}}});
        """)

    def test_usage_handles_total_only_missing_and_inherited_attempts(self):
        self.run_reader("""
          $("task-recent").click();
          const info = find("#task-info details").textContent;
          assert(info.includes("调用 3 次，其中 1 次用量不完整") && info.includes("已记录合计 150 Token") &&
            !info.includes("次尝试"),"仅总额也计入，不重复计算跨行重试");
        """, """
          taskReplies.push({...state,job:{...done,attempt:2,retries:0,automatic:true,
            usage:{calls:3,missing_calls:1,input_tokens:100,output_tokens:20,total_tokens:150,write_calls:2}}});
        """)
        self.run_reader("""
          $("task-recent").click();
          const info = find("#task-info details").textContent;
          assert(info.includes("1 次用量不完整") && !info.includes("合计 0"),"缺失不作零");
        """, """
          taskReplies.push({...state,job:{...done,usage:{calls:1,missing_calls:1,total_tokens:0}}});
        """)

    def test_previous_success_stays_in_footer_and_library_is_clear(self):
        self.run_reader("""
          const panel = $("task"), recent = $("task-recent");
          assert(panel.hidden && !recent.hidden && !$("directory").hidden, "旧任务只留页尾入口和来源目录");
          await nextCheck();
          assert(panel.hidden && !recent.hidden, "定期回读不弹出旧任务");
          recent.click();
          assert(!panel.hidden && !$("task-body").hidden && $("task-info").textContent.includes("样本源") &&
                 taskCalls.length===2, "按需查看上次详情不提交操作");
          $("task-close").click();
          assert(panel.hidden && !recent.hidden, "关闭后仍可回看");
          taskReplies.push({...job,job_id:"current"});
          $("append").click(); await settle();
          assert(!panel.hidden && !$("task-body").hidden && recent.hidden, "新任务正常展开");
          $("task-toggle").click();
          await click("open-library",{page:1,page_size:10,total:0,sources:[],items:[],attachment_bytes:0,pdf_count:0});
          assert(!$("library").hidden && !panel.getClientRects().length, "资料库不显示浮窗");
          await click("back-issue",sample.issue);
          assert(panel.getClientRects().length && $("task-body").hidden && $("append").disabled,
                 "返回日报保留运行和收起状态");
        """, """
          let nextCheck;
          const timer=window.setTimeout;
          window.setTimeout=(fn,delay,...args)=>delay>=2000 ? (nextCheck=fn,0) : timer(fn,delay,...args);
          const previous={...state,job:{...done,action:"generate",first_new_card_id:"k-p"}};
          taskReplies.push(previous,previous);
        """, width=375)

    def test_restore_collapse_cancel_retry(self):
        self.run_reader("""
          assert(!$("task").hidden && $("append").disabled && !$("task-meter").hidden &&
                 $("task-meter").value===3 && $("task-meter").max===7 &&
                 $("task-count").textContent.includes("已检查 4 条原文") &&
                 $("task-count").textContent.includes("已追加 3 / 7 条"),"原文检查完不能假报已全部保存");
          $("task-toggle").click();
          assert($("task-body").hidden && taskCalls.length===1,"收起不取消");
          $("task-toggle").click();
          const stopped = {...job,status:"cancelled",stage:"已停止",saved:1};
          taskReplies.push(stopped,{...state,job:stopped}); responses.push(ready,sample.issue);
          $("task-stop").click(); $("task-stop").click(); await settle();
          assert(taskCalls[1].path==="/tasks/job-1/cancel" && taskCalls[1].data.library_epoch==="e1" &&
            taskCalls[1].data.request_id && Object.keys(taskCalls[1].data).length===2,"停止原任务一次");
          assert($("task-stop").hidden && !$("append").disabled && $("task-count").textContent.includes("已追加 1"),
                 "停止后保留已保存数");
          const failure = {...job,status:"failed",reason:"找不到 CLI",stage:"生成失败",warnings:["本地仍可阅读"]};
          taskReplies.push(failure,{...state,job:failure}); responses.push(ready,sample.issue);
          $("append").click(); await settle();
          assert($("task-info").textContent.includes("找不到 CLI") && !$("task-retry").hidden,"不能假报完成");
          taskReplies.push(job); $("task-retry").click(); await settle();
          assert(lastTask().path==="/tasks/job-1/retry" && lastTask().data.request_id &&
                 lastTask().data.library_epoch==="e1" && !("target" in lastTask().data),"重试原任务");
        """, "taskReplies.push({...state,job:{...job,saved:3,checked:4,total:4}});")

    def test_conflict_epoch_and_delayed_reply(self):
        self.run_reader("""
          taskReplies.push({code:"conflict",message:"期次已更新"},{...state,revision:2});
          responses.push(ready,updated);
          $("check-update").click(); await settle();
          assert(taskCalls[1].data.action==="generate" && lastTask().method==="GET" && $("stories").children.length===4,
                 "冲突回读修订，不自动重复提交");
          let release;
          taskReplies.push(new Promise(resolve=>release=resolve));
          $("append").click();
          assert(lastTask().data.revision===2,"回读后按新修订号");
          responses.push({code:"stale_library",message:"切库"});
          $("directory").click(); await settle();
          release(done); await settle();
          assert($("task").hidden && $("append").disabled && $("reader-notice").innerText.includes("已切换") &&
                 !$("stories").childElementCount && $("daily-view").hidden && !$("catalog").open,
                 "切库后延迟成功失效");
        """, "taskReplies.push(state);")

    def test_failed_read_and_unknown_submission(self):
        self.run_reader("""
          assert($("stories").children.length===3 && !$("task-refresh").hidden,"任务读取失败不影响阅读");
          $("task-diagnostic").click();
          assert($("diagnostic-text").value.includes("读取状态失败") &&
                 $("diagnostic-text").value.includes("请求超时"),"读取超时可定位");
          $("diagnostic-close").click();
          taskReplies.push(state); responses.push(ready,sample.issue);
          $("task-refresh").click(); await settle();
          assert($("task-diagnostic").hidden,"重新读取成功后移除旧结果");
          taskReplies.push("timeout"); $("append").click(); await settle();
          const first=lastTask();
          assert(!$("task-read").hidden && $("append").disabled, "响应丢失先读取");
          $("task-diagnostic").click();
          assert($("diagnostic-text").value.includes("提交结果待确认"), "无法确认时不认定任务失败");
          $("diagnostic-close").click();
          taskReplies.push(state); responses.push(ready,sample.issue);
          $("task-read").click(); await settle();
          taskReplies.push(job); $("append").click(); await settle();
          assert(lastTask().data.request_id===first.data.request_id,"未确认请求只手工重放原编号");
        """, 'taskReplies.push("timeout");')

    def test_updating_today_keeps_visible_past_issue(self):
        self.run_reader("""
          await click("older",past);
          const article=find("#stories article"), check=$("check-update");
          assert(check.innerText==="更新今日日报" && !$("daily-cost").hidden && $("append").hidden,
                 "往期只提示更新今天");
          taskReplies.push({...done,action:"generate"},{...state,revision:2,job:{...done,action:"generate"}});
          responses.push(ready);
          check.click(); await settle();
          const posts=taskCalls.filter(c=>c.method==="POST");
          assert(posts.length===1 && posts[0].path==="/tasks" && posts[0].data.day===day &&
                 posts[0].data.revision===1 && posts[0].data.action==="generate","只生成今天的内容");
          assert($("days").value===past.day && article.isConnected && !$("coverage-gaps").hidden &&
                 $("coverage-gaps").textContent==="2 个渠道未查完", "往期正文、位置及渠道不被今日任务覆盖");
        ""","""
          const past={...sample.issue,day:"2026-12-25",revision:8,
            coverage:[{channel:"甲",status:"failed"},{channel:"乙",status:"partial"}]};
          ready.issue_days.push(past.day);
          taskReplies.push(state);
        """)

    def test_history_directory_and_storage(self):
        self.run_reader("""
          assert($("append").hidden && $("check-update").textContent.includes("生成今日"),"过往不追加");
          const info = {day,sources:[{source_id:"arXiv",count:1,total:6,publishers:["甲"],channels:["榜单"],
            status:"partial",url:"javascript:void(0)",message:"截断"},
            {source_id:"GitHub",count:1,total:1,status:"unknown",channels:["Hacker News"]}],
            coverage:["08","12"].map(hour=>{
              const t = minute => day+"T"+hour+":"+minute+":00+08:00";
              return {channel:"榜单",status:"partial",requested:[t("00"),t("50")],
                covered:[t("15"),t("50")],gaps:[[t("00"),t("15")]]};
            }),
            leads:[{source_id:"X",phase:"未确认",title:"<img src=x>",listed_day:"2026-12-21",
              product:"Codex",url:"https://example.org/"}]};
          responses.push(info); $("directory").click(); await settle();
          assert(last().path==="/sources?epoch=e1&day="+day && $("catalog").open &&
                 $("catalog").textContent.includes("发现渠道 榜单") && $("catalog").textContent.includes("未核实") &&
                 $("catalog").textContent.includes("未单独扫描此来源") &&
                 !find("#catalog img,#catalog a[href^=javascript]"),"目录与线索安全显示");
          const leads = find("#catalog .catalog-leads");
          assert(!leads.open && leads.textContent.includes("2026-12-21 · Codex") &&
                 leads.textContent.includes("不能据此判断账号额度"), "未核实线索折叠且注明索引日期");
          const ranges=document.querySelectorAll("#catalog .credits p");
          assert($("catalog").textContent.includes("本期最近一次查询截止 2026/12/26 12:50") &&
                 $("catalog").textContent.includes("覆盖范围和缺口"),"查询截止不代表完整覆盖");
          assert(ranges.length===2 && ["08","12"].every((hour,i)=>
            ranges[i].textContent.includes("查询时段") && ranges[i].textContent.includes("已覆盖") &&
            ranges[i].textContent.split("缺口 ")[1].includes(hour+":15")),"同名渠道分别保留覆盖与缺口");
          find(".source-links button").click();
          assert($("sources").value==="arXiv" && $("stories").children.length===1,"本期入口仅筛选");
          responses.push(info,{page:1,page_size:10,total:0,sources:["arXiv"],items:[],attachment_bytes:0,pdf_count:0});
          $("directory").click(); await settle(); find(".source-links button:nth-of-type(2)").click(); await settle();
          assert(!$("library").hidden && last().path.includes("source_id=arXiv") && !last().path.includes("day="),
                 "历史查询不带本期日期");
          assert(!calls.some(c=>c.path.includes("/storage")),"空间不预取");
          responses.push({path:"D:/示例库",files_bytes:2048,free_bytes:1048576,database_bytes:96,reports_bytes:42,work_bytes:0});
          find(".lib-space").click(); await settle();
          assert(last().path==="/storage?epoch=e1" && $("space").textContent.includes("2 KiB") &&
                 $("space").textContent.includes("1 MiB") && $("space").textContent.includes("0 B"),"分项与可用空间");
          $("space").close(); await click("back-issue",sample.issue);
          assert($("sources").value==="arXiv" && taskCalls.length===1,"返回仍在原筛选且未启动采集");
        """, 'taskReplies.push({...state,today:"2026-12-27",revision:0});', width=520)

    def test_midnight_open_issue_can_generate_today_without_old_options(self):
        self.run_reader("""
          const options=$("append-options");
          options.open=true; await settle();
          input("once-count","51"); input("once-topic","https://example.org");
          options.open=false; await settle();
          assert($("append-form").checkValidity() && !$("once-count").value && !$("once-topic").value,
                 "收起后恢复默认，清除验证错误");
          options.open=true; await settle();
          input("once-count","1");
          for (const term of ["GPT 重置","查一下反重力重置","Gemini 反重力额度重置",
                              "谷歌反重力重置","Gemini Antigravity quota reset","Codex 额度重置"]) {
            input("once-topic",term);
            assert($("append").textContent.includes("短讯"),"切换为核对产品短讯 " + term);
          }
          const tomorrow="2026-12-27";
          const current={...state,today:tomorrow,revision:0};
          assert(delay>=5000 && delay<=6000,"不等五分钟轮询，零点回读");
          now+=7000;
          taskReplies.push(current); responses.push(ready);
          await rollover(); await settle();
          assert($("days").value===day && $("append").hidden && !$("check-update").hidden &&
                 $("check-update").textContent==="生成今日日报" && taskCalls.every(c=>c.method==="GET"),
                 "保留往期，只提供手动生成入口");
          const generated={...done,day:tomorrow,action:"generate",first_new_card_id:"k-p"};
          taskReplies.push(generated,{...current,revision:1,job:generated});
          responses.push({...ready,issue_days:[tomorrow,day]});
          $("check-update").click(); await settle();
          const post=taskCalls.filter(c=>c.method==="POST");
          assert(post.length===1 && post[0].data.day===tomorrow && post[0].data.action==="generate" &&
                 post[0].data.revision===0 && !("topic" in post[0].data),"首次点击提交今天的日期与修订号");
          await click("newer",{...sample.issue,day:tomorrow});
          assert(!options.open && !$("once-count").value && !$("once-topic").value &&
                 $("append").innerText.includes("7"),"新一天不带入昨日临时请求");
        ""","""
          let rollover,delay,now=Date.parse(day+"T23:59:55+08:00");
          Date.now=()=>now;
          const timer=window.setTimeout;
          window.setTimeout=(fn,ms,...args)=>ms>=1000 ? (rollover=fn,delay=ms,0) : timer(fn,ms,...args);
          taskReplies.push(state);
        """,width=375)

    def test_beijing_midnight_keeps_previous_and_offers_prepared(self):
        self.run_reader("""
          $("sources").value="X"; $("sources").dispatchEvent(new Event("change"));
          const original=find("#stories article");
          const tomorrow="2026-12-27";
          taskReplies.push({...state,today:tomorrow,revision:0,prepared:2});
          responses.push({...ready,prepared_day:tomorrow});
          await nextCheck(); await settle();
          assert($("days").value===day && $("append").hidden && $("sources").value==="X" &&
                 original.isConnected && last().path==="/bootstrap","跨日只读状态，不切走往期");
          assert(!$("newer").disabled && $("days").options[0].value===tomorrow &&
                 $("check-update").innerText==="阅读今日预备稿" && $("daily-cost").hidden,
                 "能选择今日预备稿，阅读不提示消耗额度");
          await click("newer",{...sample.issue,day:tomorrow});
          assert($("days").value===tomorrow && !$("append").hidden && taskCalls.every(c=>c.method==="GET"),
                 "只有显式阅读才发布，不启动生成任务");
        ""","""
          let nextCheck;
          const timer=window.setTimeout;
          window.setTimeout=(fn,delay,...args)=>delay>=10000 ? (nextCheck=fn,0) : timer(fn,delay,...args);
          taskReplies.push(state);
        """,width=375)

    def test_restart_resume_on_small_screen_and_follow_shifted_article(self):
        self.run_reader("""
          const visible = el => {
            const r=el.getBoundingClientRect();
            return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===el;
          };
          const article = () => find('[data-card-id="k-r"]');
          window.scrollTo(0,article().getBoundingClientRect().top+scrollY+35);
          const offset=article().getBoundingClientRect().top;
          const initialScroll = scrollY;
          $("task").scrollTop=$("task").scrollHeight;
          assert(visible($("task-toggle")) && visible($("task-retry")),"长提示下仍可收起和重试");
          taskReplies.push(job,done,{...state,revision:2,job:done}); responses.push(ready,updated);
          $("task-retry").click(); await settle();
          $("task-toggle").click();
          await settle(2200);
          assert(taskCalls[1].path==="/tasks/job-1/retry" && taskCalls[2].path==="/tasks/job-1?epoch=e1",
                 "重启后只续接原任务");
          assert(scrollY>initialScroll && Math.abs(article().getBoundingClientRect().top-offset)<2,
                 "新增插入被降序的在读卡前，原文仍在同一屏幕位置");
          $("task-toggle").click();
          $("task").scrollTop=$("task").scrollHeight;
          assert(visible($("task-view")),"小屏能查看新增");
        ""","""
          sample.issue.cards[1].summary="保留当前阅读位置。".repeat(160);
          sample.issue.feedback=updated.feedback={"k-r":{favorite:false,interest:"dismissed"}};
          taskReplies.push({...state,job:{...job,status:"failed",stage:"任务中断",saved:2,
            reason:"本次任务已中断，已保存的内容仍可阅读。",warnings:["模拟一条很长的说明。".repeat(60)]}});
        """,width=375)

    def test_paused_empty_library_topic_only(self):
        self.run_reader("""
          assert($("generate").hidden && !$("append-form").hidden,"全关空库仍可按主题出刊");
          $("append").click();
          assert(taskCalls.length===1 && $("append-options").open,"须先填写公开主题");
          input("once-topic","端侧推理"); taskReplies.push(job); $("append").click(); await settle();
          assert(lastTask().data.action==="append" && lastTask().data.topic==="端侧推理" &&
                 lastTask().data.revision===0 && lastTask().data.day===day,"定向出刊只作用于今日");
        ""","""
          ready.settings.directions=[];
          responses.splice(0,2,{...ready,issue_days:[]});
          taskReplies.push({...state,revision:0});
        """,width=375)

    def test_disabled_schedule_cannot_install(self):
        self.exercise("""
          await settle();
          assert($("install-plan").disabled && !$("remove-plan").disabled &&
                 $("schedule-note").innerText.includes("已暂停"), "当前库暂停，本机可停止");
          $("install-plan").click();
          assert(scheduleCalls.length===1,"无效注册不提交");
        """,startup=START+"""
          ready.settings.auto_run=false;responses.splice(1);
          scheduleResult = {...scheduleResult,official:true,enabled:true,synced:true};
        """,width=375)

    def test_paused_with_history_only_targets_today(self):
        self.run_reader("""
          assert($("days").value===day && $("append").innerText.includes("今天"),"区分阅读日期和生成日期");
          $("append-options").open=true;
          input("once-topic","端侧推理"); taskReplies.push({...job,day:today}); $("append").click(); await settle();
          assert(lastTask().data.day===today && lastTask().data.revision===0 && $("days").value===day,
                 "只给今日出刊，不在往期追加或自动翻页");
        ""","""
          ready.settings.directions=[];
          const today="2026-12-27";
          taskReplies.push({...state,today,revision:0});
        """,width=375)

    def test_once_count_topic_and_reset(self):
        self.run_reader("""
          assert(!ready.settings.directions.length && !$("append").disabled && !$("append-options").open,
                 "方向全关仍能临时指定主题");
          $("append-options").open = true;
          for (const value of ["0","51","100","1.00000000000000001","1e1","-1"]) {
            input("once-count",value);
            $("append").click();
            assert(taskCalls.length===1 && !$("once-count").checkValidity(),"拒绝非法本次数量");
          }
          for (const n of [1, 10, 16, 49, 50]) {
            input("once-count",String(n));
            assert($("once-count").checkValidity(), "允许本次追加 " + n + " 条");
          }
          input("once-topic","  端侧推理  ");
          assert($("append").innerText.includes("50"),"本次目标");
          taskReplies.push(done,{...state,revision:2,job:done});
          responses.push({...ready,settings:{...ready.settings,directions:["AI Infra"]}},updated);
          $("append").click(); await settle();
          const first = taskCalls[1].data;
          assert(first.action==="append" && first.count===50 && first.topic==="端侧推理" &&
             !$("append-options").open && !$("once-count").value && !$("once-topic").value,"单次参数清空");
          assert($("append").innerText.includes("7") && !calls.some(c=>c.method!=="GET"),"未修改偏好");
          $("append-options").open = true;
          input("once-topic","    "); input("once-count","1"); taskReplies.push(job);
          $("append").click(); await settle();
          assert(lastTask().data.count===1 && !("topic" in lastTask().data),"只改数量");
          assert(document.documentElement.scrollWidth<=innerWidth,"窄屏表单无溢出");
        """, "ready.settings.directions=[];taskReplies.push(state);", width=520)

    def test_schedule_single_save_explicit_registration(self):
        self.exercise("""
          await settle();
          assert(!$("install-plan").disabled && $("remove-plan").disabled && $("plan-fields").hidden,"状态已确认");
          assert($("schedule-note").innerText.includes("尚未开启") && !$("schedule-panel").open,"不开高级也能看状态");
          $("schedule-panel").open=true;
          $("custom-plan").click();
          assert(!$("plan-fields").hidden && !$("save").disabled && $("install-plan").disabled,"未保存不可注册");
          for (const [key,value] of [["evening","17:59"],["lead","0"],["lead","601"],["retries","-1"],
              ["retry_minutes","0"],["retry_minutes","1.000000000001"],["retries","97"],["retry_minutes","1441"]]) {
            const old=$(key).value;
            input(key,value); $("save").click();
            assert(calls.length===1 && !$("setup").checkValidity(),"无效时间和数量阻止整次提交 " + key);
            input(key,old);
          }
          input("reading_time","06:30");
          input("evening","21:50");
          input("retry_minutes","30");
          assert($("schedule-intent").textContent.includes("05:30"),"时间随目标自动更新");
          const advanced={evening:"21:50",morning:"05:30",retry_minutes:30,retries:2};
          const saved={...ready,settings:{...ready.settings,reading_time:"06:30"}};
          const enabled={...scheduleResult,enabled:true,synced:true,next_run:"2026-12-27T02:00:00Z",advanced};
          scheduleResult={...scheduleResult,advanced};
          await click("save",saved);
          await settle();
          assert(last().path==="/settings" && last().token===sessionToken && last().method==="PATCH" &&
            last().data.changes.reading_time==="06:30" && last().data.expected_advanced===null &&
            JSON.stringify(last().data.advanced)===JSON.stringify(advanced),"两个时间只保存一次");
          assert($("save").disabled && !$("install-plan").disabled &&
            scheduleCalls.every(c=>c.method==="GET"),"保存不自动注册");
          assert($("install-plan").type==="button" && $("remove-plan").type==="button","系统操作独立");
          scheduleResult=enabled;
          $("install-plan").click(); $("install-plan").click(); await idle();
          assert(scheduleCalls.filter(c=>c.method==="POST").length===1 &&
            scheduleCalls.at(-1).data.action==="install" && !$("remove-plan").disabled &&
            $("schedule-note").textContent.includes("10:00"),"显式启用、北京时间");
          assert($("schedule-scope").textContent.includes("所有资料库"),"告知停止影响范围");
          $("schedule-panel").open=true; $("custom-plan").click();
          scheduleResult={...enabled,advanced:null,synced:false};
          await click("save",saved);
          await settle();
          assert(last().data.advanced===null && last().data.expected_advanced.evening==="21:50" &&
            $("schedule-note").textContent.includes("尚未在本机生效"),"仅时间改动也可保存");
          window.confirm=()=>false;
          $("remove-plan").click();
          assert(scheduleCalls.at(-1).method==="GET","取消不变");
          window.confirm=()=>true;
          scheduleResult={...scheduleResult,enabled:false};
          await click("remove-plan");
          assert(scheduleCalls.at(-1).data.action==="remove" && $("remove-plan").disabled,"明确停止");
          $("auto_run").click();
          assert($("install-plan").disabled && scheduleCalls.filter(c=>c.method==="POST").length===2,"开关不触发设备操作");
          assert(document.documentElement.scrollWidth<=innerWidth,"窄屏计划表单");
        """,startup=START + "responses.splice(1);scheduleResult.official=true;",width=520)

    def test_schedule_is_explicit_and_not_claimed(self):
        self.exercise("""
          await settle();
          assert(!taskCalls.length && !$("schedule-panel").open && $("schedule-note").textContent.includes("体验"),
                 "直接读取状态，不从开关推断");
          $("install-plan").click(); $("remove-plan").click();
          assert(scheduleCalls.length===1 && scheduleCalls[0].path==="/schedule?epoch=e1" &&
            $("install-plan").disabled && $("remove-plan").disabled,"测试环境禁止更改设备");
          input("reading_time","00:10");
          assert($("schedule-intent").textContent.includes("前夜 23:10"),"午夜前更新明确标为前夜");
        """,startup=START + "responses.splice(1);")

    def test_schedule_lost_reply_and_preview(self):
        self.exercise("""
          await settle();
          const plan=scheduleResult;
          scheduleResult="timeout";
          await click("install-plan");
          assert(!$("schedule-check").hidden && $("schedule-note").innerText.includes("未确认"),"未宣称成功");
          $("schedule-diagnostic").click();
          assert($("diagnostic-text").value.includes("状态待确认") && $("diagnostic-text").value.includes("请求超时"),
                 "丢失回执不能断言开启或停止成功");
          $("diagnostic-close").click();
          scheduleResult={...plan,enabled:true,synced:true};
          await click("schedule-check");
          assert(scheduleCalls.at(-1).method==="GET" && !$("remove-plan").disabled &&
                 scheduleCalls.length===3,"只回读不重放");
          $("schedule-panel").open=true; $("custom-plan").click();
          input("evening","20:10");
          window.confirm=()=>true;
          await click("pick",sample.existing);
          assert($("schedule-controls").hidden,"目标预览不显示原库高级设置");
          $("cancel").click();
          assert(!$("schedule-controls").hidden && $("evening").value==="20:10" &&
                 scheduleCalls.length===3,"取消切换保留原库时间草稿");
        """,startup=START + "responses.splice(1);scheduleResult.official=true;")

    def test_first_enable_error_keeps_0630_and_recheck_only_reads(self):
        self.exercise("""
          await settle();
          const plan = scheduleResult;
          const message = "写入计划被拒绝，请检查当前账户的任务计划权限（0x80070005）。本机尚未开启，已确认没有留下计划。";
          scheduleResult = {code:"unavailable",message,diagnostic:{stage:"put",result:"restored",enabled:false,
            windows_code:"0x80070005",path:"secret",raw:"S-1-5-21-123",token:sessionToken}};
          await click("install-plan");
          assert($("schedule-note").innerText === message && !$("schedule-check").hidden, "显示系统拒绝和结果");
          assert($("reading_time").value === "06:30" && $("install-plan").hidden, "保留目标时间，先检查再尝试");
          assert(document.documentElement.scrollWidth<=innerWidth, "窄屏能看到故障说明");
          input("reading_time","08:20");
          $("schedule-diagnostic").click();
          const text=$("diagnostic-text").value;
          assert(text.includes("06:30") && !text.includes("08:20") && text.includes("未启用") &&
                 text.includes("写入计划") && text.includes("0x80070005") && text.includes("HTTP 503") &&
                 !text.includes("secret") && !text.includes(sessionToken) && !text.includes(message) &&
                 !text.includes("S-1-5"), "仅保存时的已知字段，无原消息和私密字段");
          $("diagnostic-close").click();
          input("reading_time","06:30");
          scheduleResult = plan;
          await click("schedule-check");
          assert($("schedule-diagnostic").hidden && !$("diagnostic").open, "回查成功后不保留失败入口");
          assert(scheduleCalls.at(-1).method === "GET" && !$("install-plan").disabled, "只读回查");
          assert(scheduleCalls.filter(c=>c.method==="POST").length === 1, "没有重放启用请求");
        """,startup=START + 'responses.splice(1);scheduleResult.official=true;ready.settings.reading_time="06:30";',width=375)

    def test_task_diagnostic_clipboard_and_retry(self):
        self.run_reader("""
          const note=$("diagnostic-text"), preview=$("diagnostic");
          assert(!$("daily-cost").hidden && $("check-update").innerText==="更新今日日报" &&
                 !$("retry-cost").hidden && $("append-cost").innerText.includes("Codex"),"内容和费用");
          $("task-diagnostic").click();
          assert(preview.open && note.readOnly && !copies.length && note.value.includes("已保存普通卡 1 / 7") &&
                 note.value.includes("阶段 写卡") && note.value.includes(day) && !note.value.includes("secret") &&
                 !note.value.includes(sessionToken) && !note.value.includes("https://"), "仅预览固定字段");
          $("diagnostic-copy").click(); await settle();
          assert(copies.length===1 && copies[0]===note.value && calls.length===2 && taskCalls.length===1,
                 "仅复制已预览内容，不发请求");
          deny=true;
          $("diagnostic-copy").click(); await settle();
          assert(copies.length===1 && $("diagnostic-result").innerText.includes("Ctrl+C") &&
                 note.selectionStart===0 && note.selectionEnd===note.value.length, "无剪贴板权限可手动复制");
          const refreshTask=async next=>{
            taskReplies.push({...state,job:next});
            document.dispatchEvent(new Event("visibilitychange")); await settle();
          };
          await refreshTask(failure);
          assert(preview.open, "同一任务定期回读不关闭预览");
          await refreshTask({...failure,attempt:2,failure_stage:"secret"});
          assert(!preview.open && !note.value, "同一编号再次尝试不能复制上次失败信息");
          $("task-diagnostic").click();
          assert(note.value.includes("第 2 次尝试") && !note.value.includes("写卡") && !note.value.includes("secret"),
                 "不明阶段不进入摘要");
          await refreshTask(done);
          assert(!preview.open && $("task-diagnostic").hidden && $("retry-cost").hidden, "完成后清理诊断");
        """, """
          const failure={...job,attempt:1,status:"failed",saved:1,job_id:"secret",failure_stage:"write",
             reason:"https://example.org/secret",stage:"secret",warnings:[sessionToken],topic:"secret"};
          taskReplies.push({...state,job:failure});
          const copies=[];
          let deny=false;
          Object.defineProperty(navigator,"clipboard",{value:{writeText:async value=>{
            if (deny) throw Error("denied");
            copies.push(value);
          }}});
        """,width=375)

    def test_prepared_day_on_first_read_and_dedup(self):
        setup = """
          const prepared = {...ready,prepared_day:"2026-12-27"};
          taskReplies.push({...state,today:prepared.prepared_day,revision:0,prepared:3});
        """
        self.run_reader("""
          assert(calls[1].path==="/issues/2026-12-27?epoch=e1" && $("days").value===prepared.prepared_day,
                 "读取今日预备稿");
          assert(!$("append").hidden && $("check-update").textContent==="更新今日日报" &&
            taskCalls.length===1 && lastTask().method==="GET","读取后可追加，无自动生成请求");
        """,setup + 'responses.splice(0,2,prepared,{...sample.issue,day:prepared.prepared_day});')
        self.run_reader("""
          assert(calls.length===3 && $("days").options.length===1 && $("days").value===day &&
            $("stories").children.length===3 && $("append").hidden,"排重为空回退已刊");
        """,setup + 'responses.splice(0,2,prepared,{code:"not_found"},sample.issue);')
        self.run_reader("""
          assert(!$("generate").hidden && $("calendar").hidden && !$("days").disabled &&
              $("paper-status").innerText.includes("还没有日报"),"无往期则回到空库");
        """,setup + 'responses.splice(0,2,{...prepared,issue_days:[]},{code:"not_found"});')
