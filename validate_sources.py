import asyncio
import aiohttp
import glob
import gzip
import json
import os
import re
import sys
from urllib.parse import urljoin, quote
from bs4 import BeautifulSoup
from lxml import etree
from jsonpath_ng import parse as jsonpath_parse

UA = "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 Chrome/122.0.0.0 Mobile Safari/537.36"
CF_KW = [
    "just a moment...",
    "checking your browser",
    "cf-browser-verification",
    "attention required! | cloudflare",
    "_cf_chl_opt",
]


def is_cf(st, hdr, txt):
    srv = str(hdr.get("Server", "")).lower()
    if st in (403, 503, 429) and ("cloudflare" in srv or "cf-ray" in hdr):
        return True
    low = txt[:4000].lower()
    return any(k in low for k in CF_KW)


def has_js(s):
    c = json.dumps(s, ensure_ascii=False).lower()
    return "<js>" in c or "@js:" in c


def get_type(s):
    t = s.get("bookSourceType", 0)
    n = str(s.get("bookSourceName", ""))
    cr = str(s.get("ruleContent", {}).get("content", "")).lower()
    if t == 1 or any(k in n for k in ["听书", "有声", "FM", "广播剧", "评书"]):
        return "有声"
    if t == 2 or any(k in n for k in ["漫画", "看漫", "韩漫", "日漫"]) or "<img" in cr or "@src" in cr:
        return "漫画"
    return "小说"


def parse_url(raw, base, kw="我的"):
    if not raw:
        return None, "GET", {}, None
    u = raw.strip()
    if u.startswith("@js:") or "<js>" in u.lower():
        return None, "GET", {}, None
    opt = {}
    if ",{" in u:
        i = u.index(",{")
        try:
            opt = json.loads(u[i + 1 :])
            u = u[:i].strip()
        except Exception:
            pass
    u = u.replace("{{key}}", quote(kw)).replace("{{page}}", "1")
    u = re.sub(r"\{\{.*?\}\}", "1", u)
    hdr = opt.get("headers", {})
    if isinstance(hdr, str):
        try:
            hdr = json.loads(hdr)
        except Exception:
            hdr = {}
    if not isinstance(hdr, dict):
        hdr = {}
    hdr.setdefault("User-Agent", UA)
    b = opt.get("body")
    if isinstance(b, str):
        b = b.replace("{{key}}", kw).replace("{{page}}", "1")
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
        seg = seg[: m_brk.start()]
    else:
        m_dot = re.search(r"\.(-?\d+)$", seg)
        if m_dot and (
            (seg.startswith(("class.", "id.", "tag.")) and seg.count(".") >= 2)
            or not seg.startswith(("class.", "id.", "tag."))
        ):
            idx = int(m_dot.group(1))
            seg = seg[: m_dot.start()]
    if seg.startswith("class."):
        return ("css", "." + ".".join(seg[6:].strip().split())), idx, exclude
    if seg.startswith("id."):
        return ("css", "#" + seg[3:].strip()), idx, exclude
    if seg.startswith("tag."):
        return ("css", seg[4:].strip()), idx, exclude
    return ("css", seg), idx, exclude


def extract_single_branch(doc, rule, is_list=False):
    r = rule.strip()
    if any(tok in r for tok in ("@js:", "<js>", "{{", "}}")):
        r = re.split(r"@js:|<js>", r, maxsplit=1)[0].strip()
        if not r or "{{" in r:
            return [] if is_list else ""
    sub = None
    if "##" in r:
        r, sub = r.split("##", 1)
    reverse_list = False
    if r.startswith("-") and not r.startswith("--"):
        reverse_list = True
        r = r[1:].strip()
    res = []
    try:
        if r.startswith(("@Json:", "$.")):
            data_obj = json.loads(doc) if isinstance(doc, str) else doc
            res = [m.value for m in jsonpath_parse(r.replace("@Json:", "").strip()).find(data_obj)]
        elif r.startswith(("@XPath:", "//")):
            t = etree.HTML(doc)
            if t is not None:
                res = [
                    n if isinstance(n, str) else etree.tostring(n, encoding="unicode")
                    for n in t.xpath(r.replace("@XPath:", "").strip())
                ]
        elif r.startswith("@css:"):
            cr = r[5:].strip()
            soup = BeautifulSoup(doc, "lxml")
            sel, attr = cr.rsplit("@", 1) if ("@" in cr and not cr.startswith("[")) else (cr, None)
            for el in (soup.select(sel) if sel else [soup]):
                if attr == "html":
                    for bad in el.select("script, style"):
                        bad.decompose()
                if attr in (None, "text", "textNodes", "ownText"):
                    res.append(el.get_text(" ", strip=True))
                elif attr in ("html", "all"):
                    res.append(str(el))
                else:
                    res.append(str(el.get(attr, "")))
        else:
            parts = [p.strip() for p in r.split("@") if p.strip()]
            attr = None
            attr_names = {
                "text", "textNodes", "ownText", "html", "all",
                "href", "src", "data-src", "data-original",
                "content", "value", "title", "alt",
            }
            if parts and parts[-1] in attr_names:
                attr = parts.pop()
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
                        try:
                            found = [found[idx]]
                        except IndexError:
                            found = []
                    next_nodes.extend(found)
                nodes = next_nodes
                if not nodes:
                    break
            for el in nodes:
                if attr in (None, "text", "textNodes", "ownText"):
                    res.append(el.get_text(" ", strip=True))
                elif attr == "html":
                    for bad in el.select("script, style"):
                        bad.decompose()
                    res.append(str(el))
                elif attr == "all":
                    res.append(str(el))
                else:
                    v_attr = el.get(attr, "")
                    if v_attr:
                        res.append(str(v_attr))
    except Exception:
        pass
    if reverse_list and res:
        res.reverse()
    if is_list:
        return [str(x) for x in res if x]
    v = str(res[0]).strip() if res else ""
    if sub and v:
        p = sub.split("##")
        try:
            v = re.sub(p[0], p[1] if len(p) > 1 else "", v)
        except Exception:
            pass
    return v


def extract(doc, rule, is_list=False):
    if not rule or not doc:
        return [] if is_list else ""
    for or_branch in rule.split("||"):
        or_branch = or_branch.strip()
        if not or_branch:
            continue
        if "&&" in or_branch and is_list:
            merged = []
            for and_part in or_branch.split("&&"):
                if and_part.strip():
                    merged.extend(extract_single_branch(doc, and_part.strip(), True))
            if merged:
                return merged
        else:
            out = extract_single_branch(doc, or_branch, is_list)
            if out:
                return out
    return [] if is_list else ""


async def req(sess, url, m="GET", hdr=None, b=None, retries=1):
    req_hdr = hdr or {"User-Agent": UA}
    timeout = aiohttp.ClientTimeout(total=8, connect=5)
    for attempt in range(retries + 1):
        try:
            fn = sess.post if m == "POST" else sess.get
            kw = {"headers": req_hdr, "timeout": timeout}
            if m == "POST":
                kw["data"] = b
            async with fn(url, **kw) as r:
                txt = await r.text(errors="ignore")
                return r.status, r.headers, txt
        except Exception:
            if attempt < retries:
                await asyncio.sleep(0.3)
    return 0, {}, ""


def get_explore_first_url(eu, base):
    if not eu or not isinstance(eu, str):
        return None, "GET", {}, None
    s = eu.strip()
    if s.startswith("@js:") or "<js>" in s.lower():
        return None, "GET", {}, None
    if s.startswith("["):
        try:
            arr = json.loads(s)
            for item in arr:
                if isinstance(item, dict) and item.get("url"):
                    return parse_url(str(item["url"]), base)
        except Exception:
            pass
    for line in s.splitlines():
        line = line.strip()
        if not line:
            continue
        raw_u = line.split("::")[-1].strip() if "::" in line else line
        u, m, h, b = parse_url(raw_u, base)
        if u and u != base:
            return u, m, h, b
    return None, "GET", {}, None


def is_valid_content(tp, ct, html4):
    if tp == "漫画":
        return bool(ct) or ("<img" in html4.lower())
    if tp == "有声":
        low = (ct + " " + html4[:8000]).lower()
        if any(ext in low for ext in (".mp3", ".m4a", ".aac", ".ogg", "<audio", "playurl", "voice")):
            return True
    plain = re.sub(r"<[^>]+>", "", ct).strip()
    return len(plain) >= 30


async def check(sess, src, sem):
    async with sem:
        try:
            if not isinstance(src, dict):
                return None
            for k in ("ruleSearch", "ruleExplore", "ruleBookInfo", "ruleToc", "ruleContent"):
                if k in src and not isinstance(src[k], dict):
                    src[k] = {}
            base = str(src.get("bookSourceUrl", "")).strip()
            if not base.startswith("http"):
                return None

            tp = get_type(src)
            su = src.get("searchUrl", "")
            eu = src.get("exploreUrl", "")

            u, m, h, b = None, "GET", {"User-Agent": UA}, None
            exp = False
            if su and src.get("enabled", True):
                u, m, h, b = parse_url(su, base)
            if not u and eu:
                exp = True
                u, m, h, b = get_explore_first_url(eu, base)
            if not u:
                u, m, h, b = base, "GET", {"User-Agent": UA}, None

            st, hd, html = await req(sess, u, m, h, b)
            if is_cf(st, hd, html):
                src["bookSourceGroup"] = "CF检测"
                src["bookSourceComment"] = f"[自动检测] 搜索/发现触发CF盾 | {src.get('bookSourceComment', '')}"
                return src

            items = []
            rl = {}
            if st == 200 and html:
                rl = (
                    src.get("ruleExplore", {})
                    if exp and src.get("ruleExplore", {}).get("bookList")
                    else src.get("ruleSearch", {})
                )
                items = extract(html, rl.get("bookList", ""), True)

            if not items and not exp and eu:
                eu_u, eu_m, eu_h, eu_b = get_explore_first_url(eu, base)
                if eu_u and eu_u != u:
                    st_e, hd_e, html_e = await req(sess, eu_u, eu_m, eu_h, eu_b)
                    if is_cf(st_e, hd_e, html_e):
                        src["bookSourceGroup"] = "CF检测"
                        src["bookSourceComment"] = f"[自动检测] 发现页触发CF盾 | {src.get('bookSourceComment', '')}"
                        return src
                    if st_e == 200 and html_e:
                        u, h, st, html = eu_u, eu_h, st_e, html_e
                        rl = (
                            src.get("ruleExplore", {})
                            if src.get("ruleExplore", {}).get("bookList")
                            else src.get("ruleSearch", {})
                        )
                        items = extract(html, rl.get("bookList", ""), True)

            if not items:
                if st == 200 and len(html) > 500:
                    if has_js(src):
                        src["bookSourceGroup"] = "含JS规则"
                        src["bookSourceComment"] = f"[自动检测] 含JS规则，交由App解析 | {src.get('bookSourceComment', '')}"
                        return src
                    if su or eu:
                        src["bookSourceGroup"] = tp
                        src["bookSourceComment"] = f"[自动检测] 站点可连通(待App实测) | {src.get('bookSourceComment', '')}"
                        return src
                if u != base:
                    hs, hh, ht = await req(sess, base, retries=0)
                    if is_cf(hs, hh, ht):
                        src["bookSourceGroup"] = "CF检测"
                        src["bookSourceComment"] = f"[自动检测] 主页触发CF盾 | {src.get('bookSourceComment', '')}"
                        return src
                    if hs == 200 and len(ht) > 500 and has_js(src):
                        src["bookSourceGroup"] = "含JS规则"
                        src["bookSourceComment"] = f"[自动检测] 含JS加密规则，交由App解析 | {src.get('bookSourceComment', '')}"
                        return src
                return None

            bu_raw = extract(items[0], rl.get("bookUrl", ""))
            bu = urljoin(u, bu_raw) if bu_raw else ""
            if not bu or bu == u:
                if st == 200 and has_js(src):
                    src["bookSourceGroup"] = "含JS规则"
                    src["bookSourceComment"] = f"[自动检测] 详情链接含JS，交由App解析 | {src.get('bookSourceComment', '')}"
                    return src
                return None

            st2, hd2, html2 = await req(sess, bu, "GET", h)
            if is_cf(st2, hd2, html2):
                src["bookSourceGroup"] = "CF检测"
                src["bookSourceComment"] = f"[自动检测] 详情页触发CF盾 | {src.get('bookSourceComment', '')}"
                return src
            if st2 != 200 or not html2:
                return None

            tr = src.get("ruleBookInfo", {}).get("tocUrl", "")
            tu_raw = extract(html2, tr) if tr else ""
            tu = urljoin(bu, tu_raw) if tu_raw else bu
            if tu != bu:
                st3, hd3, html3 = await req(sess, tu, "GET", h)
                if is_cf(st3, hd3, html3):
                    src["bookSourceGroup"] = "CF检测"
                    src["bookSourceComment"] = f"[自动检测] 目录页触发CF盾 | {src.get('bookSourceComment', '')}"
                    return src
                if st3 != 200 or not html3:
                    return None
            else:
                html3 = html2

            chs = extract(html3, src.get("ruleToc", {}).get("chapterList", ""), True)
            if not chs:
                if has_js(src):
                    src["bookSourceGroup"] = "含JS规则"
                    src["bookSourceComment"] = f"[自动检测] 目录规则含JS，交由App解析 | {src.get('bookSourceComment', '')}"
                    return src
                return None

            cu_raw = extract(chs[0], src.get("ruleToc", {}).get("chapterUrl", ""))
            cu = urljoin(tu, cu_raw) if cu_raw else ""
            if not cu or cu == tu:
                if has_js(src):
                    src["bookSourceGroup"] = "含JS规则"
                    src["bookSourceComment"] = f"[自动检测] 正文链接含JS，交由App解析 | {src.get('bookSourceComment', '')}"
                    return src
                return None

            st4, hd4, html4 = await req(sess, cu, "GET", h)
            if is_cf(st4, hd4, html4):
                src["bookSourceGroup"] = "CF检测"
                src["bookSourceComment"] = f"[自动检测] 正文页触发CF盾 | {src.get('bookSourceComment', '')}"
                return src
            if st4 != 200 or not html4:
                return None

            ct = extract(html4, src.get("ruleContent", {}).get("content", ""))
            if not is_valid_content(tp, ct, html4):
                if has_js(src):
                    src["bookSourceGroup"] = "含JS规则"
                    src["bookSourceComment"] = f"[自动检测] 正文解密含JS，交由App解析 | {src.get('bookSourceComment', '')}"
                    return src
                return None

            src["bookSourceGroup"] = tp
            return src
        except Exception:
            return None


def load_active_incremental_data():
    files = glob.glob("inc_database_*.json.gz")
    def idx_key(p):
        m = re.search(r"inc_database_(\d+)\.json\.gz$", p)
        return int(m.group(1)) if m else 0
    files = sorted(files, key=idx_key)

    archived_idx = set()
    if os.path.exists("inc_archive_state.json"):
        try:
            with open("inc_archive_state.json", "r", encoding="utf-8") as f:
                archived_idx = set(json.load(f).get("archived_db_files", []))
        except Exception:
            pass

    data = []
    for fp in files:
        if fp in archived_idx:
            continue
        try:
            with gzip.open(fp, "rt", encoding="utf-8") as f:
                arr = json.load(f)
                if isinstance(arr, list):
                    data.extend(arr)
        except Exception:
            pass
    return data


async def main():
    part = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    total_parts = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    out_file = f"valid_part_{part}.json"

    data = load_active_incremental_data()
    total = len(data)
    if total == 0:
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump([], f)
        print(f"=== 分片 [{part}/{total_parts}] 无新增底库数据，跳过校验 ===", flush=True)
        return

    chunk_size = (total + total_parts - 1) // total_parts
    start = (part - 1) * chunk_size
    end = min(part * chunk_size, total)
    sub_data = data[start:end]

    print(f"=== 增量分片 [{part}/{total_parts}] 开始校验 | 范围: {start}~{end} | 本批数量: {len(sub_data)} ===", flush=True)
    valid, sem = [], asyncio.Semaphore(120)
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=120, ssl=False)) as sess:
        for i in range(0, len(sub_data), 2000):
            res = await asyncio.gather(*[check(sess, x, sem) for x in sub_data[i:i+2000]])
            valid.extend([r for r in res if r])
            print(f"[增量分片 {part}/{total_parts}] 进度: {min(i+2000, len(sub_data))}/{len(sub_data)} | 有效: {len(valid)}", flush=True)

    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(valid, f, ensure_ascii=False, separators=(",", ":"))
    print(f"=== 增量分片 [{part}/{total_parts}] 完成 | 输出: {out_file} | 有效数量: {len(valid)} ===", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
