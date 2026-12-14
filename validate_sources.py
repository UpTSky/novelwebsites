import asyncio, aiohttp, json, os, re
from urllib.parse import urljoin, quote
from bs4 import BeautifulSoup
from lxml import etree
from jsonpath_ng import parse as jsonpath_parse

UA = "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 Chrome/122.0.0.0 Mobile Safari/537.36"
CF_KW = ["just a moment...", "checking your browser", "cf-browser-verification", "attention required! | cloudflare", "_cf_chl_opt"]

def is_cf(st, hdr, txt):
    srv = str(hdr.get("Server", "")).lower()
    if st in (403, 503, 429) and ("cloudflare" in srv or "cf-ray" in hdr): return True
    low = txt[:4000].lower()
    return any(k in low for k in CF_KW)

def has_js(s):
    c = json.dumps(s, ensure_ascii=False).lower()
    return "<js>" in c or "@js:" in c

def get_type(s):
    t, n = s.get("bookSourceType", 0), str(s.get("bookSourceName", ""))
    cr = str(s.get("ruleContent", {}).get("content", "")).lower()
    if t == 1 or any(k in n for k in ["听书", "有声", "FM", "广播剧", "评书"]): return "有声"
    if t == 2 or any(k in n for k in ["漫画", "看漫", "韩漫", "日漫"]) or "<img" in cr or "@src" in cr: return "漫画"
    return "小说"

def parse_url(raw, base, kw="我的"):
    if not raw: return None, "GET", {}, None
    u, opt = raw.strip(), {}
    if ",{" in u:
        i = u.index(",{")
        try: opt, u = json.loads(u[i+1:]), u[:i].strip()
        except Exception: pass
    u = re.sub(r"\{\{.*?\}\}", "1", u.replace("{{key}}", quote(kw)).replace("{{page}}", "1"))
    hdr = opt.get("headers", {})
    if isinstance(hdr, str):
        try: hdr = json.loads(hdr)
        except Exception: hdr = {}
    hdr.setdefault("User-Agent", UA)
    b = opt.get("body")
    if isinstance(b, str): b = b.replace("{{key}}", kw).replace("{{page}}", "1")
    return urljoin(base, u), str(opt.get("method", "GET")).upper(), hdr, b

def parse_legado_seg(seg):
    seg = seg.strip()
    if seg == "children":
        return ("children", None), None, []
    if seg.startswith("text."):
        return ("text_contains", seg[5:].strip()), None, []
    exclude = []
    if "!" in seg:
        seg, ex_part = seg.split("!", 1)
        for x in ex_part.split(":"):
            if x.strip().lstrip("-").isdigit():
                exclude.append(int(x.strip()))
    idx = None
    m_brk = re.search(r"\[(-?\d+)\]$", seg)
    if m_brk:
        idx = int(m_brk.group(1))
        seg = seg[:m_brk.start()]
    else:
        m_dot = re.search(r"\.(-?\d+)$", seg)
        if m_dot and (seg.startswith(("class.", "id.", "tag.")) and seg.count(".") >= 2 or not seg.startswith(("class.", "id.", "tag."))):
            idx = int(m_dot.group(1))
            seg = seg[:m_dot.start()]
    if seg.startswith("class."):
        return ("css", "." + ".".join(seg[6:].strip().split())), idx, exclude
    if seg.startswith("id."):
        return ("css", "#" + seg[3:].strip()), idx, exclude
    if seg.startswith("tag."):
        return ("css", seg[4:].strip()), idx, exclude
    return ("css", seg), idx, exclude

def extract_single_branch(doc, rule, is_list=False):
    r, sub = rule.strip(), None
    if "##" in r: r, sub = r.split("##", 1)
    reverse_list = False
    if r.startswith("-") and not r.startswith("--"):
        reverse_list = True
        r = r[1:].strip()
    res = []
    try:
        if r.startswith(("@Json:", "$.")):
            res = [m.value for m in jsonpath_parse(r.replace("@Json:", "").strip()).find(json.loads(doc) if isinstance(doc, str) else doc)]
        elif r.startswith(("@XPath:", "//")):
            t = etree.HTML(doc)
            if t is not None:
                res = [n if isinstance(n, str) else etree.tostring(n, encoding="unicode") for n in t.xpath(r.replace("@XPath:", "").strip())]
        elif r.startswith("@css:"):
            cr = r[5:].strip()
            soup = BeautifulSoup(doc, "lxml")
            sel, attr = cr.rsplit("@", 1) if ("@" in cr and not cr.startswith("[")) else (cr, None)
            for el in (soup.select(sel) if sel else [soup]):
                if attr == "html":
                    for bad in el.select("script, style"): bad.decompose()
                res.append(el.get_text(" ", strip=True) if attr in (None, "text", "textNodes", "ownText") else (str(el) if attr in ("html", "all") else str(el.get(attr, ""))))
        else:
            parts = [p.strip() for p in r.split("@") if p.strip()]
            attr = None
            attr_names = {"text", "textNodes", "ownText", "html", "all", "href", "src", "data-src", "data-original", "content", "value", "title", "alt"}
            if parts and parts[-1] in attr_names: attr = parts.pop()
            nodes = [BeautifulSoup(doc, "lxml")]
            for p in parts:
                (kind, val), idx, exclude = parse_legado_seg(p)
                next_nodes = []
                for n in nodes:
                    if kind == "children":
                        found = [c for c in n.find_all(recursive=False)]
                    elif kind == "text_contains":
                        found = [el for el in n.find_all(True) if val in el.get_text()]
                    else:
                        found = n.select(val) if val else [n]
                    if exclude and found:
                        total = len(found)
                        ex_set = {i if i >= 0 else total + i for i in exclude}
                        found = [el for i, el in enumerate(found) if i not in ex_set]
                    if idx is not None and found:
                        try: found = [found[idx]]
                        except IndexError: found = []
                    next_nodes.extend(found)
                nodes = next_nodes
                if not nodes: break
            for el in nodes:
                if attr in (None, "text", "textNodes", "ownText"):
                    res.append(el.get_text(" ", strip=True))
                elif attr == "html":
                    for bad in el.select("script, style"): bad.decompose()
                    res.append(str(el))
                elif attr == "all":
                    res.append(str(el))
                else:
                    v_attr = el.get(attr, "")
                    if v_attr: res.append(str(v_attr))
    except Exception: pass
    if reverse_list and res:
        res.reverse()
    if is_list: return [str(x) for x in res if x]
    v = str(res[0]).strip() if res else ""
    if sub and v:
        p = sub.split("##")
        try: v = re.sub(p[0], p[1] if len(p) > 1 else "", v)
        except Exception: pass
    return v

def extract(doc, rule, is_list=False):
    if not rule or not doc: return [] if is_list else ""
    for or_branch in rule.split("||"):
        or_branch = or_branch.strip()
        if not or_branch: continue
        if "&&" in or_branch and is_list:
            merged = []
            for and_part in or_branch.split("&&"):
                if and_part.strip():
                    merged.extend(extract_single_branch(doc, and_part.strip(), True))
            if merged: return merged
        else:
            out = extract_single_branch(doc, or_branch, is_list)
            if out: return out
    return [] if is_list else ""

async def req(sess, url, m="GET", hdr=None, b=None):
    try:
        fn = sess.post if m == "POST" else sess.get
        kw = {"headers": hdr or {"User-Agent": UA}, "timeout": 12}
        if m == "POST": kw["data"] = b
        async with fn(url, **kw) as r: return r.status, r.headers, await r.text(errors="ignore")
    except Exception: return 0, {}, ""

async def check(sess, src, sem):
    async with sem:
        try:
            if not isinstance(src, dict): return None
            for k in ("ruleSearch", "ruleExplore", "ruleBookInfo", "ruleToc", "ruleContent"):
                if k in src and not isinstance(src[k], dict): src[k] = {}
            base = str(src.get("bookSourceUrl", "")).strip()
            if not base.startswith("http"): return None
            su, eu, exp = src.get("searchUrl", ""), src.get("exploreUrl", ""), False
            if su and src.get("enabled", True): u, m, h, b = parse_url(su, base)
            elif eu:
                exp = True
                l = eu.strip().splitlines()[0]
                u, m, h, b = parse_url(l.split("::")[-1].strip() if "::" in l else l, base)
            else: u, m, h, b = base, "GET", {"User-Agent": UA}, None
            if not u: return None

            st, hd, html = await req(sess, u, m, h, b)
            if is_cf(st, hd, html):
                src["bookSourceGroup"], src["bookSourceComment"] = "CF检测", f"[自动检测] 搜索/发现触发CF盾 | {src.get('bookSourceComment', '')}"
                return src

            items, rl = [], {}
            if st == 200 and html:
                rl = src.get("ruleExplore", {}) if exp and src.get("ruleExplore", {}).get("bookList") else src.get("ruleSearch", {})
                items = extract(html, rl.get("bookList", ""), True)

            if not items:
                if has_js(src):
                    hs, hh, ht = await req(sess, base)
                    if is_cf(hs, hh, ht):
                        src["bookSourceGroup"], src["bookSourceComment"] = "CF检测", f"[自动检测] 主页触发CF盾 | {src.get('bookSourceComment', '')}"
                        return src
                    if hs == 200:
                        src["bookSourceGroup"], src["bookSourceComment"] = "含JS规则", f"[自动检测] 含JS加密规则，交由App解析 | {src.get('bookSourceComment', '')}"
                        return src
                return None

            bu = urljoin(u, extract(items[0], rl.get("bookUrl", "")))
            if not bu or bu == u: return None
            st2, hd2, html2 = await req(sess, bu, "GET", h)
            if is_cf(st2, hd2, html2):
                src["bookSourceGroup"], src["bookSourceComment"] = "CF检测", f"[自动检测] 详情页触发CF盾 | {src.get('bookSourceComment', '')}"
                return src
            if st2 != 200 or not html2: return None

            tr = src.get("ruleBookInfo", {}).get("tocUrl", "")
            tu = urljoin(bu, extract(html2, tr)) if tr else bu
            if tu != bu:
                st3, hd3, html3 = await req(sess, tu, "GET", h)
                if is_cf(st3, hd3, html3):
                    src["bookSourceGroup"], src["bookSourceComment"] = "CF检测", f"[自动检测] 目录页触发CF盾 | {src.get('bookSourceComment', '')}"
                    return src
                if st3 != 200 or not html3: return None
            else: html3 = html2

            chs = extract(html3, src.get("ruleToc", {}).get("chapterList", ""), True)
            if not chs: return None
            cu = urljoin(tu, extract(chs[0], src.get("ruleToc", {}).get("chapterUrl", "")))
            if not cu or cu == tu: return None

            st4, hd4, html4 = await req(sess, cu, "GET", h)
            if is_cf(st4, hd4, html4):
                src["bookSourceGroup"], src["bookSourceComment"] = "CF检测", f"[自动检测] 正文页触发CF盾 | {src.get('bookSourceComment', '')}"
                return src
            if st4 != 200 or not html4: return None

            ct = extract(html4, src.get("ruleContent", {}).get("content", ""))
            tp = get_type(src)
            if tp == "漫画":
                if not ct: return None
            elif len(re.sub(r"<[^>]+>", "", ct).strip()) < 30: return None

            src["bookSourceGroup"] = tp
            return src
        except Exception: return None

async def main():
    if not os.path.exists("raw_database.json"): return
    with open("raw_database.json", "r", encoding="utf-8") as f: data = json.load(f)
    print(f"=== 开始全量校验 | 待测: {len(data)} ===")
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=80, ssl=False)) as sess:
        res = await asyncio.gather(*[check(sess, s, asyncio.Semaphore(60)) for s in data])
    valid = [r for r in res if r]
    stats = {"小说": 0, "漫画": 0, "有声": 0, "CF检测": 0, "含JS规则": 0}
    for s in valid: stats[s.get("bookSourceGroup", "小说")] = stats.get(s.get("bookSourceGroup", "小说"), 0) + 1
    with open("legado_sources.json", "w", encoding="utf-8") as f:
        json.dump(valid, f, ensure_ascii=False, separators=(",", ":"))
    print(f"=== 完成 | 有效总计: {len(valid)} | 分布: {stats} ===")

if __name__ == "__main__": asyncio.run(main())
