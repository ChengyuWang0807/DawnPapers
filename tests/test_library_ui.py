"""资料库独立浏览器测试。只使用临时页面和模拟接口。"""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

if __package__:
    from . import test_frontend as browser
else:
    import test_frontend as browser


HARNESS = """
const root = document.getElementById("library");
const find = s => root.querySelector(s);
const assert = (v,msg) => { if (!v) throw Error(msg); };
const settle = () => new Promise(resolve => setTimeout(resolve, 5));
const calls = [], writes = [], errors = [];
let detail, located, failure, reply, lastMethod, lastBody;
const feedback = {card_id:"k-p", favorite:false, interest:null, field_revisions:{favorite:0,interest:0}};
const item = {day:issue.day, card:issue.cards[0], feedback, asset_id:"pdf-p", url:"https://example.org/"};
const result = {items:[item], total:11, page:1, page_size:10, sources:["arXiv","X"],
                pdf_count:1, attachment_bytes:1536};
reply = result;
const {show,hide} = openLibrary({
  root, epoch:"e/1", topics:["AI Infra","Agent"], days:[issue.day],
  displayPath:"D:\\\\样本\\\\我的资料库\\\\",
  request:async (path,method,body) => {
    lastMethod=method; lastBody=body;
    calls.push(new URL(path,"http://localhost"));
    return reply;
  },
  onDetail:it => detail=it, onLocate:it => located=it, onError:err => errors.push(err),
  onChange:async (id,base,patch) => {
    writes.push({id,base,patch});
    await settle();
    if (failure) throw failure;
    item.feedback = {...base,...patch};
    return item.feedback;
  },
});
const latest = () => calls.at(-1).searchParams;
const select = (query, value) => {
  find(query).value = value;
  find(query).dispatchEvent(new Event("change",{bubbles:true}));
};
const control = key => find('.feedback-controls button[value="'+key+'"]');
"""


@unittest.skipUnless(browser.BROWSER, "无 Chromium 浏览器")
class LibraryUITests(unittest.TestCase):
    def run_page(self, scenario, width=1280):
        issue = json.loads((browser.ROOT / "tests/fixtures/reading.json").read_text(encoding="utf-8"))["issue"]
        css = "\n".join((browser.STATIC / name).read_text(encoding="utf-8")
                        for name in ("setup.css", "reader.css", "library.css"))
        module = (browser.STATIC / "library.js").read_text(encoding="utf-8")
        data = json.dumps(issue).replace("<", "\\u003c")
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            page = folder / "test.html"
            page.write_text(f"""<!doctype html><meta charset="utf-8"><style>{css}</style>
              <main id="paper"><section id="library"></section></main>
              <script type="module">{module}
              const issue = {data};
              try {{ {HARNESS}
              {scenario}
              document.body.dataset.test = "ok";
              }} catch (e) {{document.body.innerText = e.stack;}}
              </script>""", encoding="utf-8")
            result = subprocess.run([*browser.browser_args(folder), f"--window-size={width},800",
                                     "--dump-dom", page.as_uri()], cwd=folder, capture_output=True,
                                    encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr[-500:])
            self.assertIn('data-test="ok"', result.stdout, result.stdout[-500:])

    def test_search_pagination_and_return(self):
        self.run_page("""
          assert(calls.length===0, "首次打开日报不查库");
          await show();
          assert(calls[0].pathname==="/library" && latest().get("epoch")==="e/1", "带库代号");
          assert(find(".lib-doc").getAttribute("href")==="/assets/pdf-p?epoch=e%2F1", "附件代号");
          assert(find(".lib-stats").innerText.includes("1.5 KiB"), "匹配附件统计");
          find(".lib-title").click();
          find(".lib-locate").click();
          assert(detail===item && located===item, "原卡回调");
          find(".lib-views button[value=favorite]").click();
          find(".lib-search input").value = "AI 效率";
          find(".lib-directions button").click();
          await settle();
          select(".lib-filters select","arXiv");
          select(".lib-filters select:nth-child(2)",issue.day);
          find(".lib-filters input").click();
          await settle();
          for (const [k,v] of Object.entries({q:"AI 效率", direction:"AI Infra", source_id:"arXiv",
                view:"favorite", day:issue.day, pdf:"1", page:"1"})) assert(latest().get(k)===v,k);
          reply = {...result,page:2,items:Array(10).fill(item)};
          find(".lib-pages button:last-child").click();
          await settle();
          window.scrollTo(0,150);
          const y = scrollY;
          hide();
          window.scrollTo(0,0);
          await show();
          assert(y>0 && scrollY===y && latest().get("page")==="2" && latest().get("q")==="AI 效率","恢复");
          find(".lib-reset").click();
          await settle();
          assert(!latest().has("q") && !latest().has("day") && latest().get("page")==="1","重置");
        """)

    def test_library_name_and_empty_categories(self):
        self.run_page("""
          reply = {...result, items:[], total:0};
          await show();
          assert(find(".lib-name").textContent==="我的资料库" && !root.innerText.includes("样本"),"只显示库短名");
          const empty = () => find(".lib-empty").innerText;
          assert(empty().includes("资料库为空"),"全库无资料");
          for (const [id,label] of [["favorite","收藏"],["interested","感兴趣"],["dismissed","不感兴趣"]]) {
            find(".lib-views button[value="+id+"]").click();
            await settle();
            assert(empty().includes(label) && !empty().includes("筛选"),"空分类 "+id);
            find(".lib-filters input").click();
            await settle();
            assert(empty().includes("没有匹配"),"分类叠加筛选");
            find(".lib-reset").click();
            await settle();
            assert(empty().includes(label) && latest().get("view")===id,"重置后仍在分类");
          }
          assert(document.documentElement.scrollWidth<=innerWidth,"窄屏不溢出");
        """, width=360)

    def test_categories_start_unfiltered_and_reset_stays_in_category(self):
        self.run_page("""
          await show();
          const openView = name => find('.lib-views button[value="' + name + '"]').click();
          const onlyView = name => {
            assert(latest().get("view")===name && latest().get("page")==="1", "从当前分类第一页开始");
            for (const k of ["direction","source_id","day","q","pdf"])
              assert(!latest().has(k), "分类误用旧条件 " + k);
            assert(!find('.lib-directions [aria-pressed=true]') && !find(".lib-search input").value &&
                   !find(".lib-filters select").value && !find(".lib-filters select:nth-child(2)").value &&
                   !find(".lib-filters input").checked, "控件与条件一致");
          };
          const pair = [item, {...item,card:issue.cards[1]}];
          for (const name of ["favorite","interested","dismissed","all"]) {
            find(".lib-search input").value = "旧词";
            select(".lib-filters select", "arXiv");
            select(".lib-filters select:nth-child(2)", issue.day);
            find(".lib-filters input").click();
            find(".lib-directions button").click();
            await settle();
            reply = {...result,total:2,items:pair};
            openView(name);
            await settle();
            onlyView(name);
            assert(root.querySelectorAll(".lib-row").length===2, "显示全部标记");
            reply = {...result,total:1};
            find(".lib-directions button").click();
            await settle();
            assert(latest().get("direction")==="AI Infra" && latest().get("view")===name, "分类内再筛选");
            assert(find(".lib-scope").textContent.includes("AI Infra"), "提示实际方向");
            reply = {...result,total:2,items:pair};
            find(".lib-reset").click();
            await settle();
            onlyView(name);
            find(".lib-directions button").click();
            openView(name);
            await settle();
            onlyView(name);
          }
          assert(!writes.length,"切换分类不能写入反馈");
        """, width=390)

    def test_direct_marks_on_multiple_library_rows(self):
        self.run_page("""
          const items = issue.cards.map(card => ({...item, card, feedback:null}));
          reply = {...result,items,total:items.length};
          await show();
          const rows = [...root.querySelectorAll(".lib-row")];
          const mark = (n,key) => rows[n].querySelector('button[value="'+key+'"]');
          // 如果保存后又查整页，模拟查询未返回，第二行仍应可立即标记。
          let finish;
          reply = new Promise(resolve => finish=resolve);
          mark(0,"favorite").click();
          await settle();
          assert(!find(".lib-items").inert && rows[1].isConnected, "标记首行时锁住了其他资料");
          mark(1,"favorite").click();
          mark(2,"dismissed").click();
          await settle();
          assert(writes.length===3 && writes.every((w,i)=>w.id===items[i].card.card_id), "逐行写入");
          for (const [n,key] of [[0,"favorite"],[1,"favorite"],[2,"dismissed"]])
            assert(mark(n,key).getAttribute("aria-pressed")==="true", "逐行保留 "+n);
          assert(calls.length===1, "普通标记无需重查列表");
          finish(result);
        """)

    def test_category_marks_ignore_late_refresh_and_keep_rows_clickable(self):
        self.run_page("""
          const items=issue.cards.map(card=>({...item,card,
            feedback:{...feedback,card_id:card.card_id,favorite:true}}));
          reply={...result,items,total:items.length};
          await show();
          find(".lib-views button[value=favorite]").click(); await settle();
          const rows=[...root.querySelectorAll(".lib-row")];
          const mark=i=>rows[i].querySelector('button[value=favorite]');
          const top=rows[1].getBoundingClientRect().top;
          const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
          let release;
          reply=new Promise(resolve=>release=resolve);
          mark(0).click(); await wait(650);
          assert(calls.length===3 && !find(".lib-items").inert && !mark(1).disabled &&
                 rows[1].getBoundingClientRect().top===top,"重查期间其余行可点且位置稳定");
          mark(1).click();
          release({...result,items:items.slice(1),total:2});
          await settle();
          assert(rows[2].isConnected && mark(1).getAttribute("aria-pressed")==="false",
                 "迟到的查询不能替换刚改过的行");
          reply={...result,items:[{...items[2],feedback:{...items[2].feedback,interest:"interested"}}],total:1};
          rows[2].querySelector('button[value=interested]').click();
          await wait(650);
          assert(writes.map(w=>w.id).join()===items.map(it=>it.card.card_id).join() &&
                 writes[0].patch.favorite===false && writes[1].patch.favorite===false &&
                 writes[2].patch.interest==="interested","连续提交至原卡");
          assert(calls.length===4 && root.querySelectorAll(".lib-row").length===1 &&
                 find(".lib-row").dataset.cardId===items[2].card.card_id &&
                 control("interested").getAttribute("aria-pressed")==="true","合并回读并核对分类结果");
        """,width=390)

    def test_feedback_and_conflict(self):
        self.run_page("""
          await show();
          const btn = control("favorite");
          btn.click(); btn.click();
          assert(btn.getAttribute("aria-pressed")==="false" && writes.length===1, "成功前不变且防双击");
          await settle();
          assert(control("favorite").getAttribute("aria-pressed")==="true" && calls.length===1,"收藏仅更新本行");
          for (const key of ["interested","dismissed","dismissed"]) {
            control(key).click();
            await settle();
          }
          assert(item.feedback.interest===null && item.feedback.favorite && writes[2].patch.interest==="dismissed"
                 && Object.keys(writes[3].patch).length===1, "切换与撤销不改收藏");
          failure={status:409,code:"field_conflict"};
          const before=calls.length;
          control("favorite").click();
          await settle();
          assert(calls.length===before+1 && root.innerText.includes("重选") &&
                 control("favorite").getAttribute("aria-pressed")==="true","冲突回读");
          failure=null;
          find(".lib-views button[value=favorite]").click();
          await settle();
          reply={...result,total:10,page:1};
          control("favorite").click();
          await settle();
          assert(!find(".lib-pages button"),"采用回退后的页码");
        """)

    def test_export_uses_entire_library_once(self):
        self.run_page("""
          await show();
          find(".lib-views button[value=favorite]").click();
          await settle();
          const save = find(".lib-offline button");
          const open = find(".lib-offline button:last-child");
          const status = find(".lib-saved");
          let finish;
          reply = new Promise(resolve => finish=resolve);
          save.click(); save.click();
          assert(save.disabled && open.hidden && calls.length===3, "防重复保存");
          assert(calls.at(-1).pathname==="/exports" && lastMethod==="POST" &&
            JSON.stringify(lastBody)==='{"library_epoch":"e/1"}', "只传库代号");
          finish({issues:2,notes:7,updated:9,warnings:["2026-12-19"],failed:["2026-12-22"]});
          await settle();
          assert(!save.disabled && !open.hidden && status.innerText.includes("7 篇") &&
            status.innerText.includes("2026-12-19") && status.innerText.includes("2026-12-22"),"结果与缺口");
          reply = null;
          open.click();
          await settle();
          assert(calls.at(-1).pathname==="/setup/open" && lastBody.library_epoch==="e/1", "打开目录");
          assert(find('.lib-views button[value=favorite]').getAttribute("aria-pressed")==="true",
                 "保留筛选");
          reply = Promise.reject({code:"stale_library",status:409});
          save.click();
          await settle();
          assert(!save.disabled && errors.at(-1).code==="stale_library", "切库后拒写");
          assert(document.documentElement.scrollWidth<=innerWidth,"导出提示窄屏不溢出");
        """, width=390)

    def test_hidden_response_error_and_mobile(self):
        self.run_page("""
          let finish;
          reply = new Promise(resolve => finish=resolve);
          const old = show();
          hide();
          reply = {...result,items:[],total:0};
          await show("arXiv");
          finish(result);
          await old;
          assert(!find(".lib-row") && root.innerText.includes("没有匹配"),"忽略迟到响应");
          reply = Promise.reject({status:503});
          await show();
          assert(errors.length===1 && find(".lib-retry"),"读取失败可重试");
          reply = {...result,items:[{...item,asset_id:null,url:"javascript:alert(1)",
                   card:{...item.card,title:"<img src=x>"+"W".repeat(100)}}]};
          document.documentElement.classList.add("night");
          find(".lib-retry").click();
          await settle();
          assert(!find(".lib-doc") && !find(".lib-title img"), "安全链接和纯文本");
          assert(document.documentElement.scrollWidth<=innerWidth,"窄屏不溢出");
        """, width=520)
