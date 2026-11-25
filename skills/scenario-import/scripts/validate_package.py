#!/usr/bin/env python3
"""校验一个《帷幕》剧本包 zip 能否被站内导入流程识别。

用法：
    python validate_package.py 剧本名.veil-scenario.zip

检查项：
    必需文件 manifest.json / scenario.json；
    manifest.format == "veil-scenario-package"、version 不高于当前支持版本；
    narrative.json 存在时 schema_version 在 1–2 之间、至少有节点；
    图谱至少有地点节点与一条边（否则导入后建不出地图）；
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

        assets = [name for name in names if name not in {MANIFEST_NAME, SCENARIO_NAME, NARRATIVE_NAME, README_NAME} and not name.endswith("/")]
        print(f"资源 {len(assets)}")
        cover = str(scenario.get("cover") or "")
        if cover and cover not in assets:
            issue("warn", SCENARIO_NAME, f"cover={cover} 不在包内")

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
