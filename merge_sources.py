import glob
import hashlib
import json


def get_fingerprint(src):
    core = {
        "u": str(src.get("bookSourceUrl", "")).strip().rstrip("/").lower(),
        "n": str(src.get("bookSourceName", "")).strip(),
        "s": str(src.get("searchUrl", "")).strip(),
        "e": str(src.get("exploreUrl", "")).strip(),
    }
    raw = json.dumps(core, sort_keys=True, ensure_ascii=False)
    return hashlib.md5(raw.encode("utf-8")).hexdigest()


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

    with open("legado_sources.json", "w", encoding="utf-8") as f:
        json.dump(valid, f, ensure_ascii=False, separators=(",", ":"))

    print(f"=== 全部合并完成 | 去重后有效总计: {len(valid)} | 分类统计: {stats} ===", flush=True)


if __name__ == "__main__":
    main()
