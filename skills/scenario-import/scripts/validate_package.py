#!/usr/bin/env python3
"""校验一个《帷幕》剧本包 zip 能否被站内导入流程识别。

用法：
    python validate_package.py 剧本名.veil-scenario.zip

检查项：
    必需文件 manifest.json / scenario.json；
    manifest.format == "veil-scenario-package"、version 不高于当前支持版本；
    narrative.json 存在时 schema_version 在 1–2 之间、至少有节点；
    图谱至少有地点节点与一条边（否则导入后建不出地图）；
    触发器统计（模块 ``triggers[]``），图片/文件型触发器的附件在包内；
    预设角色卡统计（``scenario.preset_characters[]``）：无名卡 / 重复 id / 未解析卡；
    条目路径安全（无绝对路径 / ``..``），解压体积与压缩比正常。

退出码：0 无 ERROR；1 存在 ERROR；2 文件读取失败。
"""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

PACKAGE_FORMAT = "veil-scenario-package"
PACKAGE_VERSION = 1
MANIFEST_NAME = "manifest.json"
SCENARIO_NAME = "scenario.json"
NARRATIVE_NAME = "narrative.json"
README_NAME = "README.md"
TREE_KINDS = {"act", "area", "location", "ending"}
MAX_UNCOMPRESSED = 256 * 1024 * 1024
MAX_RATIO = 400

issues: list[dict[str, str]] = []


def issue(level: str, where: str, message: str) -> None:
    issues.append({"level": level, "where": where, "message": message})


def main() -> int:
    parser = argparse.ArgumentParser(description="校验《帷幕》剧本包 zip")
    parser.add_argument("package", help="剧本包 zip 路径")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出检查结果")
    args = parser.parse_args()

    path = Path(args.package)
    if not path.is_file():
        print(f"文件不存在：{path}", file=sys.stderr)
        return 2
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        print(f"不是有效的 zip：{exc}", file=sys.stderr)
        return 2

    with archive:
        names = [info.filename.replace("\\", "/") for info in archive.infolist()]
        total = sum(info.file_size for info in archive.infolist())
        compressed = sum(max(int(info.compress_size), 1) for info in archive.infolist())

        for name in names:
            if name.endswith("/"):
                continue
            if name.startswith("/") or ".." in name.split("/"):
                issue("error", name, "条目路径不安全（绝对路径或 ..）")
        if total > MAX_UNCOMPRESSED:
            issue("error", "package", f"解压后体积过大：{total} 字节")
        if compressed and total / compressed > MAX_RATIO and total > 8 * 1024 * 1024:
            issue("error", "package", "压缩比异常，疑似 zip 炸弹")

        if MANIFEST_NAME not in names:
            issue("error", MANIFEST_NAME, "缺少 manifest.json，站内导入无法识别为剧本包")
            manifest = {}
        else:
            manifest = json.loads(archive.read(MANIFEST_NAME).decode("utf-8-sig"))
            if manifest.get("format") != PACKAGE_FORMAT:
                issue("error", MANIFEST_NAME, f"format={manifest.get('format')!r}，应为 {PACKAGE_FORMAT}")
            try:
                version = int(manifest.get("version") or 0)
            except (TypeError, ValueError):
                issue("error", MANIFEST_NAME, "version 不是整数")
                version = 0
            if version > PACKAGE_VERSION:
                issue("error", MANIFEST_NAME, f"version={version} 高于当前支持版本 {PACKAGE_VERSION}")

        scenario = {}
        if SCENARIO_NAME not in names:
            issue("error", SCENARIO_NAME, "缺少 scenario.json")
        else:
            scenario = json.loads(archive.read(SCENARIO_NAME).decode("utf-8-sig"))
            if not str(scenario.get("title") or "").strip():
                issue("warn", SCENARIO_NAME, "没有 title（导入后会用文件名兜底）")
            modules = scenario.get("modules") if isinstance(scenario.get("modules"), list) else []
            if not modules:
                issue("error", SCENARIO_NAME, "没有任何模块")
            else:
                print(f"模块 {len(modules)}")

        if NARRATIVE_NAME in names:
            narrative = json.loads(archive.read(NARRATIVE_NAME).decode("utf-8-sig"))
            try:
                schema_version = int(narrative.get("schema_version") or 1)
            except (TypeError, ValueError):
                issue("error", NARRATIVE_NAME, "schema_version 不是整数")
                schema_version = 1
            if schema_version < 1 or schema_version > 2:
                issue("error", NARRATIVE_NAME, f"schema_version={schema_version} 不受支持（1–2）")
            nodes = narrative.get("nodes") if isinstance(narrative.get("nodes"), list) else []
            edges = narrative.get("edges") if isinstance(narrative.get("edges"), list) else []
            if not nodes:
                issue("error", NARRATIVE_NAME, "图谱没有节点；导入后无法建图")
            if not any(node.get("kind") in TREE_KINDS for node in nodes if isinstance(node, dict)):
                issue("error", NARRATIVE_NAME, "图谱没有地点节点（act/area/location/ending）")
            if not edges:
                issue("warn", NARRATIVE_NAME, "图谱没有边；地点之间无法连通")
            node_ids = {node.get("id") for node in nodes if isinstance(node, dict)}
            for index, edge in enumerate(edges, 1):
                if not isinstance(edge, dict):
                    continue
                if edge.get("from") not in node_ids or edge.get("to") not in node_ids:
                    issue("warn", f"{NARRATIVE_NAME} edges[{index}]", "端点不存在，导入时会被丢弃")
            print(f"节点 {len(nodes)}，边 {len(edges)}")
        else:
            issue("warn", NARRATIVE_NAME, "没有图谱文件；导入后只有剧本模块，没有世界树")

        # 预设角色卡：无名卡在站内选卡列表里无法显示（会被静默丢弃），重复 id 会让两张
        # 卡混成一张，只有文件名的「未解析」卡能用但没有数值——三种都要在交付前看见。
        presets = scenario.get("preset_characters") if isinstance(scenario.get("preset_characters"), list) else []
        valid_presets = [card for card in presets if isinstance(card, dict) and str(card.get("name") or "").strip()]
        print(f"预设角色卡 {len(valid_presets)}")
        seen_ids: set[str] = set()
        unparsed = 0
        for index, card in enumerate(presets, 1):
            where = f"{SCENARIO_NAME} preset_characters[{index}]"
            if not isinstance(card, dict):
                issue("error", where, "不是对象，站内导入会丢弃这张卡")
                continue
            name = str(card.get("name") or "").strip()
            if not name:
                issue("error", where, "缺少 name，站内导入会静默丢弃这张卡")
            card_id = str(card.get("id") or "").strip()
            if card_id and card_id in seen_ids:
                issue("error", where, f"id={card_id} 与前面的卡重复；房间按 id 绑定预设卡，会混成一张")
            if card_id:
                seen_ids.add(card_id)
            if card.get("unparsed"):
                unparsed += 1
        if unparsed:
            issue("warn", SCENARIO_NAME, f"{unparsed} 张预设角色卡只有文件名（unparsed），导入后需要补卡面数据")

        assets = [name for name in names if name not in {MANIFEST_NAME, SCENARIO_NAME, NARRATIVE_NAME, README_NAME} and not name.endswith("/")]
        print(f"资源 {len(assets)}")
        cover = str(scenario.get("cover") or "")
        if cover and cover not in assets:
            issue("warn", SCENARIO_NAME, f"cover={cover} 不在包内")

        # 触发器只从模块上读（站内目录按 scene 模块遍历）：模块上没有触发器，
        # KP 就少了「按线索揭示 handout」这条路，图片/文件型还会缺附件。
        modules = scenario.get("modules") if isinstance(scenario.get("modules"), list) else []
        module_triggers = [
            trigger
            for module in modules
            if isinstance(module, dict) and isinstance(module.get("triggers"), list)
            for trigger in module["triggers"]
            if isinstance(trigger, dict)
        ]
        print(f"触发器 {len(module_triggers)}")
        if modules and not module_triggers:
            issue("warn", SCENARIO_NAME, "模块里没有任何触发器；KP 无法按线索主动揭示 handout 与真相")
        packaged = set(assets)
        for index, trigger in enumerate(module_triggers, 1):
            if str(trigger.get("content_mode") or "text") not in {"image", "file"}:
                continue
            asset = str(trigger.get("asset_path") or trigger.get("asset") or "")
            if asset.startswith("./"):  # build_package 给触发器附件加了前导 ./，比对时忽略
                asset = asset[2:]
            if not asset:
                issue("warn", f"{SCENARIO_NAME} triggers[{index}]", "image/file 型触发器没有 asset，导入后没有附件")
            elif asset not in packaged:
                issue("warn", f"{SCENARIO_NAME} triggers[{index}]", f"asset={asset} 不在包内，导入后这条触发器没有附件")

    errors = [item for item in issues if item["level"] == "error"]
    warns = [item for item in issues if item["level"] == "warn"]
    if args.json:
        print(json.dumps({"errors": errors, "warnings": warns}, ensure_ascii=False, indent=2))
    else:
        for item in errors + warns:
            print(f"[{item['level'].upper():5}] {item['where']}: {item['message']}")
        print(f"ERROR {len(errors)} / WARN {len(warns)}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
