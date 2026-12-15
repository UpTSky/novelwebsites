import glob
import gzip
import hashlib
import json
import os


def get_fingerprint(src):
    core = {
        "u": str(src.get("bookSourceUrl", "")).strip().rstrip("/").lower(),
        "n": str(src.get("bookSourceName", "")).strip(),
        "s": str(src.get("searchUrl", "")).strip(),
        "e": str(src.get("exploreUrl", "")).strip(),
    }
    raw = json.dumps(core, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def split_and_save(items, prefix):
    if not items:
        return []
    max_bytes = 85 * 1024 * 1024
    chunks = []
    cur_chunk = []
    cur_size = 2

    for item in items:
        s = json.dumps(item, ensure_ascii=False, separators=(",", ":"))
        b_len = len(s.encode("utf-8")) + 1
        if cur_chunk and (cur_size + b_len > max_bytes):
            chunks.append(cur_chunk)
            cur_chunk = [item]
            cur_size = 2 + b_len
        else:
            cur_chunk.append(item)
            cur_size += b_len

    if cur_chunk:
        chunks.append(cur_chunk)

    saved_files = []
    if len(chunks) == 1:
        fname = f"{prefix}.json"
        with open(fname, "w", encoding="utf-8") as f:
            json.dump(chunks[0], f, ensure_ascii=False, separators=(",", ":"))
        saved_files.append(fname)
    else:
        for idx, ch in enumerate(chunks, 1):
            fname = f"{prefix}_{idx}.json"
            with open(fname, "w", encoding="utf-8") as f:
                json.dump(ch, f, ensure_ascii=False, separators=(",", ":"))
            saved_files.append(fname)
    return saved_files


def main():
    files = sorted(glob.glob("valid_part_*.json"))
    if not files:
        print("未找到任何分片结果文件 valid_part_*.json")
        return

    merged_map = {}
    for fp in files:
        try:
            with open(fp, "r", encoding="utf-8") as f:
                items = json.load(f)
                print(f"读取 {fp}: {len(items)} 条")
                for item in items:
                    if isinstance(item, dict) and item.get("bookSourceUrl"):
                        merged_map[get_fingerprint(item)] = item
        except Exception as e:
            print(f"读取 {fp} 失败: {e}")

    valid = list(merged_map.values())
    stats = {"小说": 0, "漫画": 0, "有声": 0, "CF检测": 0, "含JS规则": 0}
    for s in valid:
        grp = s.get("bookSourceGroup", "小说")
        stats[grp] = stats.get(grp, 0) + 1

    for old_f in glob.glob("legado_sources*.json"):
        os.remove(old_f)

    out_files = split_and_save(valid, "legado_sources")
    with gzip.open("legado_sources.json.gz", "wt", encoding="utf-8") as f:
        json.dump(valid, f, ensure_ascii=False, separators=(",", ":"))

    print(f"=== 全部合并完成 | 去重总计: {len(valid)} (全部保留未剔除) | 分类统计: {stats} ===", flush=True)
    for fn in out_files:
        sz = os.path.getsize(fn) / (1024 * 1024)
        print(f"-> 生成订阅文件 {fn} ({sz:.2f} MB)", flush=True)


if __name__ == "__main__":
    main()
