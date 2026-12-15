import glob
import hashlib
import json
import os
import re

MAX_JSON_BYTES = 90 * 1024 * 1024


def get_fingerprint(src):
    core = {
        "u": str(src.get("bookSourceUrl", "")).strip().rstrip("/").lower(),
        "n": str(src.get("bookSourceName", "")).strip(),
        "s": str(src.get("searchUrl", "")).strip(),
        "e": str(src.get("exploreUrl", "")).strip(),
    }
    raw = json.dumps(core, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


def get_next_archive_filename():
    existing = glob.glob("legado_inc_archive_*.json")
    max_idx = 0
    for p in existing:
        m = re.search(r"legado_inc_archive_(\d+)\.json$", p)
        if m:
            max_idx = max(max_idx, int(m.group(1)))
    return f"legado_inc_archive_{max_idx + 1}.json"


def main():
    files = sorted(glob.glob("valid_part_*.json"))
    if not files:
        print("未找到任何分片结果文件 valid_part_*.json", flush=True)
        return

    merged_map = {}
    for fp in files:
        try:
            with open(fp, "r", encoding="utf-8") as f:
                items = json.load(f)
                print(f"读取 {fp}: {len(items)} 条", flush=True)
                for item in items:
                    if isinstance(item, dict) and item.get("bookSourceUrl"):
                        merged_map[get_fingerprint(item)] = item
        except Exception as e:
            print(f"读取 {fp} 失败: {e}", flush=True)

    valid = list(merged_map.values())
    stats = {"小说": 0, "漫画": 0, "有声": 0, "CF检测": 0, "含JS规则": 0}
    for s in valid:
        grp = s.get("bookSourceGroup", "小说")
        stats[grp] = stats.get(grp, 0) + 1

    out_file = "legado_sources.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(valid, f, ensure_ascii=False, separators=(",", ":"))

    sz_bytes = os.path.getsize(out_file)
    sz_mb = sz_bytes / (1024 * 1024)
    print(f"=== 增量合并完成 | 当前活跃有效总计: {len(valid)} ({sz_mb:.2f} MB) | 分布: {stats} ===", flush=True)

    if sz_bytes >= MAX_JSON_BYTES:
        archive_file = get_next_archive_filename()
        os.replace(out_file, archive_file)
        with open(out_file, "w", encoding="utf-8") as f:
            json.dump([], f)

        state_file = "inc_archive_state.json"
        archived_dbs = set()
        if os.path.exists(state_file):
            try:
                with open(state_file, "r", encoding="utf-8") as f:
                    archived_dbs = set(json.load(f).get("archived_db_files", []))
            except Exception:
                pass

        for db_p in glob.glob("inc_database_*.json.gz"):
            archived_dbs.add(db_p)

        with open(state_file, "w", encoding="utf-8") as f:
            json.dump({"archived_db_files": sorted(list(archived_dbs))}, f, ensure_ascii=False, indent=2)

        print(f"!!! 体积已达 {sz_mb:.2f} MB (>=90MB)，已自动归档至 {archive_file} !!!", flush=True)
        print(f"-> 活跃订阅 {out_file} 已重置清空，对应增量底库已标记冻结，下次新增将无缝续接。", flush=True)


if __name__ == "__main__":
    main()
