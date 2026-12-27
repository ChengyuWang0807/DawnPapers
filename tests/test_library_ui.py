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
let detail, located, failure, reply;
const feedback = {card_id:"k-p", favorite:false, interest:null, field_revisions:{favorite:0,interest:0}};
const item = {day:issue.day, card:issue.cards[0], feedback, asset_id:"pdf-p", url:"https://example.org/"};
const result = {items:[item], total:11, page:1, page_size:10, sources:["arXiv","X"],
                pdf_count:1, attachment_bytes:1536};
reply = result;
const {show,hide} = openLibrary({
  root, epoch:"e/1", topics:["AI Infra","Agent"], days:[issue.day],
  request:async path => { calls.push(new URL(path,"http://localhost")); return reply; },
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
          find(".lib-search input").value = "AI 效率";
          find(".lib-views button[value=favorite]").click();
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

    def test_feedback_and_conflict(self):
        self.run_page("""
          await show();
          const btn = control("favorite");
          btn.click(); btn.click();
          assert(btn.getAttribute("aria-pressed")==="false" && writes.length===1, "成功前不变且防双击");
          await settle();
          assert(control("favorite").getAttribute("aria-pressed")==="true" && calls.length===2,"收藏回读");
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
          reply={...result,total:10,page:1};
          control("favorite").click();
          await settle();
          assert(!find(".lib-pages button"),"采用回退后的页码");
        """)

    def test_hidden_response_error_and_mobile(self):
        self.run_page("""
          let finish;
          reply = new Promise(resolve => finish=resolve);
          const old = show();
          hide();
          reply = {...result,items:[],total:0};
          await show();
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
