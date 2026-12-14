import asyncio, aiohttp, gzip, hashlib, json, os, re, sys
from bs4 import BeautifulSoup
from urllib.parse import urljoin

w = "https://www" + "."
DOMAINS = [f"{w}yckceo.com", f"{w}yck2027.vip", f"{w}yck2026.fun"]
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}

def extract_sources(data):
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict) and "bookSourceUrl" in x]
    return [data] if isinstance(data, dict) and "bookSourceUrl" in data else []

def get_fingerprint(src):
    core = {
        "u": str(src.get("bookSourceUrl", "")).strip().rstrip("/").lower(),
        "n": str(src.get("bookSourceName", "")).strip(),
        "s": str(src.get("searchUrl", "")).strip(),
        "e": str(src.get("exploreUrl", "")).strip(),
        "rs": src.get("ruleSearch", {}),
        "re": src.get("ruleExplore", {}),
        "rb": src.get("ruleBookInfo", {}),
        "rt": src.get("ruleToc", {}),
        "rc": src.get("ruleContent", {}),
    }
    raw = json.dumps(core, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()

async def fetch_text(session, url, retries=2):
    for _ in range(retries + 1):
        try:
            async with session.get(url, headers=HEADERS, timeout=20, allow_redirects=True) as r:
                if r.status == 200:
                    return await r.text(errors="ignore")
        except Exception:
            await asyncio.sleep(1)
    return ""

async def detect_domain(session):
    for d in DOMAINS:
        h = await fetch_text(session, f"{d}/yuedu/shuyuan/index.html", 1)
        if h and "shuyuan" in h:
            print(f"使用域名: {d}")
            return d
    return DOMAINS[0]

async def download_post(session, base, url, sem):
    async with sem:
        html = await fetch_text(session, url)
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        links = [urljoin(base, a["href"]) for a in soup.find_all("a", href=True)
                 if not a["href"].startswith("yuedu://") and (".json" in a["href"] or "/down/" in a["href"])]
        links.extend(re.findall(r"https?://[^\s\"'<>]+\.json", html))
        res = []
        for u in set(links):
            txt = await fetch_text(session, u)
            if txt:
                try:
                    res.extend(extract_sources(json.loads(txt)))
                except Exception:
                    pass
        return res

async def crawl_list(session, base, path, seen, max_p):
    urls, new_ids = [], set()
    for p in range(1, max_p + 1):
        u = f"{base}{path}?order1=time&order2=1&page={p}"
        html = await fetch_text(session, u)
        if not html:
            break
        items = list(dict.fromkeys(re.findall(r"/yuedu/shuyuans?/content/id/\d+\.html", html)))
        print(f"第{p}页提取帖子: {len(items)}")
        if not items:
            break
        stop = False
        for rel in items:
            if rel in seen:
                stop = True
                break
            urls.append(urljoin(base, rel))
            new_ids.add(rel)
        if stop:
            break
        await asyncio.sleep(0.3)
    return urls, new_ids

async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "incremental"
    db_file, gz_file, st_file = "raw_database.json", "raw_database.json.gz", "crawl_state.json"
    db, seen = {}, set()
    if os.path.exists(gz_file):
        try:
            with gzip.open(gz_file, "rt", encoding="utf-8") as f:
                for item in json.load(f):
                    if isinstance(item, dict) and str(item.get("bookSourceUrl", "")).startswith("http"):
                        db[get_fingerprint(item)] = item
        except Exception:
            pass
    elif os.path.exists(db_file):
        try:
            with open(db_file, "rt", encoding="utf-8") as f:
                for item in json.load(f):
                    if isinstance(item, dict) and str(item.get("bookSourceUrl", "")).startswith("http"):
                        db[get_fingerprint(item)] = item
        except Exception:
            pass

    if mode != "full" and os.path.exists(st_file):
        try:
            with open(st_file, "r", encoding="utf-8") as f:
                seen = set(json.load(f).get("seen_post_ids", []))
        except Exception:
            seen.clear()
    else:
        seen.clear()

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=30, ssl=False)) as s:
        base = await detect_domain(s)
        p_u, p_id = await crawl_list(s, base, "/yuedu/shuyuans/index.html", seen, 10 if mode == "full" else 3)
        s_u, s_id = await crawl_list(s, base, "/yuedu/shuyuan/index.html", seen, 40 if mode == "full" else 10)
        sem = asyncio.Semaphore(20)
        tasks = [download_post(s, base, u, sem) for u in list(dict.fromkeys(p_u + s_u))]
        batches = await asyncio.gather(*tasks)

    added = 0
    for b in batches:
        for src in b:
            k = str(src.get("bookSourceUrl", "")).strip()
            if k.startswith("http"):
                fp = get_fingerprint(src)
                if fp not in db:
                    added += 1
                db[fp] = src

    seen.update(p_id | s_id)
    merged = list(db.values())
    if mode != "full" and len(merged) == 0:
        print("警告：增量合并后为空，跳过覆写以保护底库")
        return

    with gzip.open(gz_file, "wt", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, separators=(",", ":"))
    if os.path.exists(db_file):
        os.remove(db_file)
    with open(st_file, "w", encoding="utf-8") as f:
        json.dump({"total": len(merged), "seen_post_ids": sorted(list(seen))}, f, ensure_ascii=False)
    print(f"抓取完成，本次去重后新增: {added} 条，底库总计: {len(merged)} 条 (已压缩保存至 {gz_file})")

if __name__ == "__main__":
    asyncio.run(main())
