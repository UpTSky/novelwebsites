import asyncio, aiohttp, glob, gzip, hashlib, json, os, re, sys
from bs4 import BeautifulSoup
from urllib.parse import urljoin

w = "https://www" + "."
DOMAINS = [f"{w}yckceo.com", f"{w}yck2027.vip", f"{w}yck2026.fun"]
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
MAX_GZ_BYTES = 90 * 1024 * 1024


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


def load_gz_list(path):
    if not os.path.exists(path):
        return []
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def get_inc_files():
    files = glob.glob("inc_database_*.json.gz")
    def idx_key(p):
        m = re.search(r"inc_database_(\d+)\.json\.gz$", p)
        return int(m.group(1)) if m else 0
    return sorted(files, key=idx_key)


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
            print(f"使用域名: {d}", flush=True)
            return d
    return DOMAINS[0]


async def download_post(session, base, url, sem):
    async with sem:
        html = await fetch_text(session, url)
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        links = [
            urljoin(base, a["href"])
            for a in soup.find_all("a", href=True)
            if not a["href"].startswith("yuedu://") and (".json" in a["href"] or "/down/" in a["href"])
        ]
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
        print(f"第{p}页提取帖子: {len(items)}", flush=True)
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
    st_file = "crawl_state.json"

    known_fps = set()
    for item in load_gz_list("raw_database.json.gz"):
        if isinstance(item, dict) and str(item.get("bookSourceUrl", "")).startswith("http"):
            known_fps.add(get_fingerprint(item))

    inc_files = get_inc_files()
    for fp_file in inc_files:
        for item in load_gz_list(fp_file):
            if isinstance(item, dict) and str(item.get("bookSourceUrl", "")).startswith("http"):
                known_fps.add(get_fingerprint(item))

    print(f"全局已收录指纹数(老库+历史增量): {len(known_fps)}", flush=True)

    seen = set()
    if mode != "full" and os.path.exists(st_file):
        try:
            with open(st_file, "r", encoding="utf-8") as f:
                seen = set(json.load(f).get("seen_post_ids", []))
        except Exception:
            seen.clear()

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=30, ssl=False)) as s:
        base = await detect_domain(s)
        p_u, p_id = await crawl_list(s, base, "/yuedu/shuyuans/index.html", seen, 10 if mode == "full" else 3)
        s_u, s_id = await crawl_list(s, base, "/yuedu/shuyuan/index.html", seen, 40 if mode == "full" else 10)
        sem = asyncio.Semaphore(20)
        tasks = [download_post(s, base, u, sem) for u in list(dict.fromkeys(p_u + s_u))]
        batches = await asyncio.gather(*tasks)

    new_items = []
    for b in batches:
        for src in b:
            k = str(src.get("bookSourceUrl", "")).strip()
            if k.startswith("http"):
                fp = get_fingerprint(src)
                if fp not in known_fps:
                    known_fps.add(fp)
                    new_items.append(src)

    seen.update(p_id | s_id)
    with open(st_file, "w", encoding="utf-8") as f:
        json.dump({"total_known": len(known_fps), "seen_post_ids": sorted(list(seen))}, f, ensure_ascii=False)

    if not new_items:
        print("本次无新增书源，增量底库无需改动", flush=True)
        return

    if not inc_files:
        active_file = "inc_database_1.json.gz"
        active_data = []
        active_idx = 1
    else:
        active_file = inc_files[-1]
        m = re.search(r"inc_database_(\d+)\.json\.gz$", active_file)
        active_idx = int(m.group(1)) if m else len(inc_files)
        if os.path.exists(active_file) and os.path.getsize(active_file) >= MAX_GZ_BYTES:
            active_idx += 1
            active_file = f"inc_database_{active_idx}.json.gz"
            active_data = []
        else:
            active_data = load_gz_list(active_file)

    active_data.extend(new_items)
    with gzip.open(active_file, "wt", encoding="utf-8") as f:
        json.dump(active_data, f, ensure_ascii=False, separators=(",", ":"))

    sz_mb = os.path.getsize(active_file) / (1024 * 1024)
    if sz_mb > 90.0 and len(active_data) > len(new_items):
        rollback_data = active_data[:-len(new_items)]
        with gzip.open(active_file, "wt", encoding="utf-8") as f:
            json.dump(rollback_data, f, ensure_ascii=False, separators=(",", ":"))
        active_idx += 1
        active_file = f"inc_database_{active_idx}.json.gz"
        with gzip.open(active_file, "wt", encoding="utf-8") as f:
            json.dump(new_items, f, ensure_ascii=False, separators=(",", ":"))
        sz_mb = os.path.getsize(active_file) / (1024 * 1024)

    print(f"抓取完成，本次去重后新增: {len(new_items)} 条 -> 写入 {active_file} ({sz_mb:.2f} MB)", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
