import asyncio
import aiohttp
import json
import os
import re
import sys
from bs4 import BeautifulSoup
from urllib.parse import urljoin

DOMAINS = [
    "https://www.yckceo.com",
    "https://www.yck2027.vip",
    "https://www.yck2026.fun"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "keep-alive"
}

def extract_sources_from_json(data):
    sources = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "bookSourceUrl" in item:
                sources.append(item)
    elif isinstance(data, dict) and "bookSourceUrl" in data:
        sources.append(data)
    return sources

async def fetch_text(session, url, retries=2):
    for attempt in range(retries + 1):
        try:
            async with session.get(url, headers=HEADERS, timeout=20, allow_redirects=True) as resp:
                if resp.status == 200:
                    return await resp.text(errors="ignore")
                elif attempt == retries:
                    print(f"请求状态异常 [{resp.status}]: {url}")
        except Exception as e:
            if attempt == retries:
                print(f"请求失败 [{url}]: {e}")
            await asyncio.sleep(1)
    return ""

async def detect_working_domain(session):
    for d in DOMAINS:
        test_url = f"{d}/yuedu/shuyuan/index.html"
        html = await fetch_text(session, test_url, retries=1)
        if html and ("shuyuan" in html or "源仓库" in html):
            print(f"成功连接可用镜像域名: {d}")
            return d
    return DOMAINS[0]

async def download_source_file(session, base_url, detail_url, sem):
    async with sem:
        html = await fetch_text(session, detail_url)
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        download_links = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if not href.startswith("yuedu://") and (".json" in href or "/down/" in href or "download" in href.lower()):
                download_links.append(urljoin(base_url, href))

        # 匹配页面文本中直接露出的 json 直链 (如 shuyuan.mgz6.com)
        for m in re.findall(r"https?://[^\s\"'<>]+\.json", html):
            download_links.append(m)

        results = []
        for d_url in set(download_links):
            raw_text = await fetch_text(session, d_url)
            if not raw_text:
                continue
            try:
                parsed = json.loads(raw_text)
                results.extend(extract_sources_from_json(parsed))
            except Exception:
                pass
        return results

async def crawl_until_seen(session, base_url, category_path, seen_ids, max_pages):
    new_detail_urls = []
    newly_seen_ids = set()
    stop_crawling = False

    for page in range(1, max_pages + 1):
        if stop_crawling:
            break
        list_url = f"{base_url}{category_path}?keys=&uid=&order1=time&order2=1&ver=&faxian=&sousuo=&x18=&page={page}"
        print(f"正在扫描列表页: {list_url}")
        html = await fetch_text(session, list_url)
        if not html:
            break
        soup = BeautifulSoup(html, "lxml")
        page_items = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            match = re.search(r"(/yuedu/shuyuans?/content/id/\d+\.html)", href)
            if match:
                rel_path = match.group(1)
                full_url = urljoin(base_url, rel_path)
                if (rel_path, full_url) not in page_items:
                    page_items.append((rel_path, full_url))

        print(f"  -> 本页提取到帖子链接数: {len(page_items)}")
        if not page_items:
            break

        for rel_path, full_url in page_items:
            if rel_path in seen_ids:
                print(f"命中已抓编号 [{rel_path}]，精确增量扫描停止。")
                stop_crawling = True
                break
            new_detail_urls.append(full_url)
            newly_seen_ids.add(rel_path)

        await asyncio.sleep(0.5)

    return new_detail_urls, newly_seen_ids

async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "incremental"
    print(f"=== 启动抓取任务 | 模式: {mode} ===")

    db_file = "raw_database.json"
    state_file = "crawl_state.json"

    existing_db = {}
    if os.path.exists(db_file):
        try:
            with open(db_file, "r", encoding="utf-8") as f:
                for item in json.load(f):
                    if "bookSourceUrl" in item:
                        existing_db[item["bookSourceUrl"].strip().rstrip("/")] = item
        except Exception as e:
            print(f"读取历史底库异常，将重建底库: {e}")

    seen_ids = set()
    if mode != "full" and os.path.exists(state_file):
        try:
            with open(state_file, "r", encoding="utf-8") as f:
                state_data = json.load(f)
                seen_ids = set(state_data.get("seen_post_ids", []))
        except Exception:
            seen_ids = set()

    print(f"当前底库已有独立书源: {len(existing_db)} 条 | 已记录帖子编号数: {len(seen_ids)} 个")

    connector = aiohttp.TCPConnector(limit=25, ssl=False)
    sem = asyncio.Semaphore(15)
    async with aiohttp.ClientSession(connector=connector) as session:
        base_url = await detect_working_domain(session)
        if mode == "full":
            seen_ids.clear()
            pack_urls, pack_ids = await crawl_until_seen(session, base_url, "/yuedu/shuyuans/index.html", seen_ids, max_pages=10)
            single_urls, single_ids = await crawl_until_seen(session, base_url, "/yuedu/shuyuan/index.html", seen_ids, max_pages=40)
        else:
            pack_urls, pack_ids = await crawl_until_seen(session, base_url, "/yuedu/shuyuans/index.html", seen_ids, max_pages=5)
            single_urls, single_ids = await crawl_until_seen(session, base_url, "/yuedu/shuyuan/index.html", seen_ids, max_pages=15)

        all_detail_urls = list(dict.fromkeys(pack_urls + single_urls))
        print(f"精确比对后需抓取的新帖子共: {len(all_detail_urls)} 个，开始并发下载解析...")

        tasks = [download_source_file(session, base_url, u, sem) for u in all_detail_urls]
        fetched_batches = await asyncio.gather(*tasks)

    new_count = 0
    updated_count = 0
    for batch in fetched_batches:
        for src in batch:
            url_key = str(src.get("bookSourceUrl", "")).strip().rstrip("/")
            if not url_key.startswith("http"):
                continue
            if url_key not in existing_db:
                existing_db[url_key] = src
                new_count += 1
            else:
                try:
                    old_time = int(existing_db[url_key].get("lastUpdateTime") or 0)
                except Exception:
                    old_time = 0
                try:
                    new_time = int(src.get("lastUpdateTime") or 0)
                except Exception:
                    new_time = 0
                if new_time >= old_time:
                    existing_db[url_key] = src
                    updated_count += 1

    seen_ids.update(pack_ids)
    seen_ids.update(single_ids)

    merged_list = list(existing_db.values())
    with open(db_file, "w", encoding="utf-8") as f:
        json.dump(merged_list, f, ensure_ascii=False, separators=(",", ":"))

    with open(state_file, "w", encoding="utf-8") as f:
        json.dump({
            "total_sources": len(merged_list),
            "seen_post_ids": sorted(list(seen_ids))
        }, f, ensure_ascii=False, indent=2)

    print(f"=== 抓取完成 | 新增独立源: {new_count} | 覆盖更新: {updated_count} | 底库总计: {len(merged_list)} ===")

if __name__ == "__main__":
    asyncio.run(main())
