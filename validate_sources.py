import asyncio
import aiohttp
import json
import os
import re
from urllib.parse import urljoin, quote
from bs4 import BeautifulSoup
from lxml import etree
from jsonpath_ng import parse as jsonpath_parse

DEFAULT_UA = "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Mobile Safari/537.36"

CF_KEYWORDS = [
    "just a moment...",
    "checking your browser",
    "cf-browser-verification",
    "attention required! | cloudflare",
    "_cf_chl_opt",
    "cf-challenge-running",
    "enable javascript and cookies to continue"
]

def is_cloudflare(status, headers, text):
    server = str(headers.get("Server", "")).lower()
    has_cf_header = "cloudflare" in server or "cf-ray" in headers
    lower_text = text[:4000].lower()
    if status in (403, 503, 429) and has_cf_header:
        return True
    for kw in CF_KEYWORDS:
        if kw in lower_text:
            return True
    return False

def has_complex_js(source):
    fields = [
        source.get("searchUrl", ""),
        source.get("exploreUrl", ""),
        json.dumps(source.get("ruleSearch", {})),
        json.dumps(source.get("ruleBookInfo", {})),
        json.dumps(source.get("ruleToc", {})),
        json.dumps(source.get("ruleContent", {}))
    ]
    combined = chr(10).join(str(x) for x in fields)
    return "<js>" in combined.lower() or "@js:" in combined.lower()

def classify_content_type(source):
    s_type = source.get("bookSourceType", 0)
    name = str(source.get("bookSourceName", ""))
    content_rule = str(source.get("ruleContent", {}).get("content", ""))

    if s_type == 1 or any(k in name for k in ["听书", "有声", "FM", "广播剧", "评书", "相声"]):
        return "有声"
    if s_type == 2 or any(k in name for k in ["漫画", "看漫", "韩漫", "日漫", "漫客", "本子"]) or "<img" in content_rule.lower() or "@src" in content_rule.lower():
        return "漫画"
    return "小说"

def parse_legado_url(raw_url, base_url, keyword="我的"):
    if not raw_url:
        return None, "GET", {}, None
    url_part = raw_url.strip()
    opt_part = {}
    if ",{" in url_part:
        idx = url_part.index(",{")
        try:
            opt_part = json.loads(url_part[idx+1:])
            url_part = url_part[:idx].strip()
        except Exception:
            pass

    url_part = url_part.replace("{{key}}", quote(keyword)).replace("{{page}}", "1")
    url_part = re.sub(r"\{\{.*?\}\}", "1", url_part)
    full_url = urljoin(base_url, url_part)

    method = str(opt_part.get("method", "GET")).upper()
    headers = opt_part.get("headers", {})
    if isinstance(headers, str):
        try:
            headers = json.loads(headers)
        except Exception:
            headers = {}
    if "User-Agent" not in headers:
        headers["User-Agent"] = DEFAULT_UA

    body = opt_part.get("body", None)
    if isinstance(body, str):
        body = body.replace("{{key}}", keyword).replace("{{page}}", "1")
    return full_url, method, headers, body

def extract_by_rule(html_or_json, rule_str, is_list=False):
    if not rule_str or not html_or_json:
        return [] if is_list else ""
    rule = rule_str.strip()
    regex_sub = None
    if "##" in rule:
        parts = rule.split("##", 1)
        rule = parts[0].strip()
        regex_sub = parts[1]

    results = []
    try:
        if rule.startswith("@Json:") or rule.startswith("$."):
            clean_rule = rule.replace("@Json:", "").strip()
            data = json.loads(html_or_json) if isinstance(html_or_json, str) else html_or_json
            expr = jsonpath_parse(clean_rule)
            results = [match.value for match in expr.find(data)]
        elif rule.startswith("@XPath:") or rule.startswith("//"):
            clean_rule = rule.replace("@XPath:", "").strip()
            tree = etree.HTML(html_or_json)
            if tree is not None:
                nodes = tree.xpath(clean_rule)
                for n in nodes:
                    if isinstance(n, str):
                        results.append(n)
                    else:
                        results.append(etree.tostring(n, encoding="unicode"))
        else:
            clean_rule = rule.replace("@css:", "").strip()
            soup = BeautifulSoup(html_or_json, "lxml")
            attr = None
            if "@" in clean_rule and not clean_rule.startswith("["):
                sel_part, attr = clean_rule.rsplit("@", 1)
            else:
                sel_part = clean_rule

            elements = soup.select(sel_part) if sel_part else [soup]
            for el in elements:
                if attr == "text" or attr is None:
                    results.append(el.get_text(" ", strip=True))
                elif attr == "html":
                    results.append(str(el))
                else:
                    val = el.get(attr, "")
                    if val:
                        results.append(str(val))
    except Exception:
        pass

    if is_list:
        return results
    val = str(results[0]).strip() if results else ""
    if regex_sub and val:
        sub_parts = regex_sub.split("##")
        pattern = sub_parts[0]
        repl = sub_parts[1] if len(sub_parts) > 1 else ""
        try:
            val = re.sub(pattern, repl, val)
        except Exception:
            pass
    return val

async def do_request(session, url, method="GET", headers=None, body=None):
    hdrs = headers or {"User-Agent": DEFAULT_UA}
    try:
        if method == "POST":
            async with session.post(url, headers=hdrs, data=body, timeout=15) as resp:
                text = await resp.text(errors="ignore")
                return resp.status, resp.headers, text
        else:
            async with session.get(url, headers=hdrs, timeout=15) as resp:
                text = await resp.text(errors="ignore")
                return resp.status, resp.headers, text
    except Exception:
        return 0, {}, ""

async def validate_single_source(session, src, sem):
    async with sem:
        try:
            if not isinstance(src, dict):
                return None
            for rk in ("ruleSearch", "ruleExplore", "ruleBookInfo", "ruleToc", "ruleContent"):
                if rk in src and not isinstance(src[rk], dict):
                    src[rk] = {}
            try:
                if not isinstance(src, dict):
                    return None
                for rk in ("ruleSearch", "ruleExplore", "ruleBookInfo", "ruleToc", "ruleContent"):
                    if rk in src and not isinstance(src[rk], dict):
                        src[rk] = {}
                base_url = str(src.get("bookSourceUrl", "")).strip()
                if not base_url.startswith("http"):
                    return None

                search_url = src.get("searchUrl", "")
                explore_url = src.get("exploreUrl", "")
                is_explore_mode = False

                if search_url and src.get("enabled", True):
                    test_url, method, hdrs, body = parse_legado_url(search_url, base_url, "我的")
                elif explore_url:
                    is_explore_mode = True
                    first_line = explore_url.strip().splitlines()[0]
                    raw_exp = first_line.split("::")[-1].strip() if "::" in first_line else first_line
                    test_url, method, hdrs, body = parse_legado_url(raw_exp, base_url)
                else:
                    test_url, method, hdrs, body = base_url, "GET", {"User-Agent": DEFAULT_UA}, None

                if not test_url:
                    return None

                status, resp_headers, html = await do_request(session, test_url, method, hdrs, body)
                if is_cloudflare(status, resp_headers, html):
                    src["bookSourceGroup"] = "CF检测"
                    src["bookSourceComment"] = f"[自动检测] 搜索/发现页触发Cloudflare盾 | {src.get('bookSourceComment', '')}"
                    return src

                if has_complex_js(src):
                    h_status, h_headers, h_html = await do_request(session, base_url)
                    if is_cloudflare(h_status, h_headers, h_html):
                        src["bookSourceGroup"] = "CF检测"
                        src["bookSourceComment"] = f"[自动检测] 主页触发Cloudflare盾 | {src.get('bookSourceComment', '')}"
                        return src
                    if h_status == 200:
                        src["bookSourceGroup"] = "含JS规则"
                        src["bookSourceComment"] = f"[自动检测] 含JS加密规则，已保留交由App引擎解析 | {src.get('bookSourceComment', '')}"
                        return src

                if status != 200 or not html:
                    if has_complex_js(src):
                        h_s, h_h, h_t = await do_request(session, base_url)
                        if is_cloudflare(h_s, h_h, h_t):
                            src["bookSourceGroup"] = "CF检测"
                            src["bookSourceComment"] = "[自动检测] 主页触发Cloudflare盾 | " + str(src.get("bookSourceComment", ""))
                            return src
                        if h_s == 200:
                            src["bookSourceGroup"] = "含JS规则"
                            src["bookSourceComment"] = "[自动检测] 含JS加密规则，已保留交由App引擎解析 | " + str(src.get("bookSourceComment", ""))
                            return src
                    return None

                rule_list = src.get("ruleExplore", {}) if is_explore_mode and src.get("ruleExplore", {}).get("bookList") else src.get("ruleSearch", {})
                book_list_rule = rule_list.get("bookList", "")
                book_url_rule = rule_list.get("bookUrl", "")

                items = extract_by_rule(html, book_list_rule, is_list=True)
                if not items:
                    if has_complex_js(src) and status == 200:
                        src["bookSourceGroup"] = "含JS规则"
                        src["bookSourceComment"] = "[自动检测] 含JS加密规则，已保留交由App引擎解析 | " + str(src.get("bookSourceComment", ""))
                        return src
                    return None

                first_item_html = items[0]
                book_url = extract_by_rule(first_item_html, book_url_rule)
                if not book_url:
                    return None
                book_url = urljoin(test_url, book_url)

                status2, headers2, html2 = await do_request(session, book_url, "GET", hdrs)
                if is_cloudflare(status2, headers2, html2):
                    src["bookSourceGroup"] = "CF检测"
                    src["bookSourceComment"] = f"[自动检测] 详情页触发Cloudflare盾 | {src.get('bookSourceComment', '')}"
                    return src
                if status2 != 200 or not html2:
                    return None

                toc_url_rule = src.get("ruleBookInfo", {}).get("tocUrl", "")
                toc_url = extract_by_rule(html2, toc_url_rule) if toc_url_rule else book_url
                toc_url = urljoin(book_url, toc_url) if toc_url else book_url

                if toc_url != book_url:
                    status3, headers3, html3 = await do_request(session, toc_url, "GET", hdrs)
                    if is_cloudflare(status3, headers3, html3):
                        src["bookSourceGroup"] = "CF检测"
                        src["bookSourceComment"] = f"[自动检测] 目录页触发Cloudflare盾 | {src.get('bookSourceComment', '')}"
                        return src
                    if status3 != 200 or not html3:
                        return None
                else:
                    html3 = html2

                chapter_list_rule = src.get("ruleToc", {}).get("chapterList", "")
                chapter_url_rule = src.get("ruleToc", {}).get("chapterUrl", "")
                chapters = extract_by_rule(html3, chapter_list_rule, is_list=True)
                if not chapters:
                    return None

                chapter_url = extract_by_rule(chapters[0], chapter_url_rule)
                if not chapter_url:
                    return None
                chapter_url = urljoin(toc_url, chapter_url)

                status4, headers4, html4 = await do_request(session, chapter_url, "GET", hdrs)
                if is_cloudflare(status4, headers4, html4):
                    src["bookSourceGroup"] = "CF检测"
                    src["bookSourceComment"] = f"[自动检测] 正文页触发Cloudflare盾 | {src.get('bookSourceComment', '')}"
                    return src
                if status4 != 200 or not html4:
                    return None

                content_rule = src.get("ruleContent", {}).get("content", "")
                content_text = extract_by_rule(html4, content_rule)
                clean_text = re.sub(r"<[^>]+>", "", content_text).strip()

                c_type = classify_content_type(src)
                if c_type == "漫画":
                    if not content_text:
                        return None
                else:
                    if len(clean_text) < 30:
                        return None

                src["bookSourceGroup"] = c_type
                return src

            except Exception:
                return None

        except Exception:
            return None

async def main():
    db_file = "raw_database.json"
    if not os.path.exists(db_file):
        print("未找到 raw_database.json，跳过校验。")
        return

    with open(db_file, "r", encoding="utf-8") as f:
        all_sources = json.load(f)

    print(f"=== 开始模拟App四步全量校验 | 待测总数: {len(all_sources)} ===")
    connector = aiohttp.TCPConnector(limit=60, ssl=False)
    sem = asyncio.Semaphore(50)

    async with aiohttp.ClientSession(connector=connector) as session:
        tasks = [validate_single_source(session, src, sem) for src in all_sources]
        results = await asyncio.gather(*tasks)

    valid_sources = [r for r in results if r is not None]

    stats = {"小说": 0, "漫画": 0, "有声": 0, "CF检测": 0, "含JS规则": 0}
    for s in valid_sources:
        grp = s.get("bookSourceGroup", "小说")
        stats[grp] = stats.get(grp, 0) + 1

    with open("legado_sources.json", "w", encoding="utf-8") as f:
        json.dump(valid_sources, f, ensure_ascii=False, separators=(",", ":"))

    print("=== 校验与规范分组完成 ===")
    print(f"最终有效总计: {len(valid_sources)} 条")
    for k, v in stats.items():
        print(f"  - [{k}]: {v} 条")

if __name__ == "__main__":
    asyncio.run(main())