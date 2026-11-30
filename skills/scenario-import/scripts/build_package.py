#!/usr/bin/env python3
"""把剧本包 JSON（``.veil-scenario.json``）打包成《帷幕》可直接导入的 zip。

用法：
    python build_package.py bundle.json -o 剧本名.veil-scenario.zip
    python build_package.py bundle.json -o out.zip --assets ./assets --cover cover.png
    python build_package.py scenario.json --narrative narrative.json -o out.zip

产出结构（与站内「导出剧本包」完全一致）::

    manifest.json   {"format": "veil-scenario-package", "version": 1, ...}
    scenario.json   剧本本体（模块 / 场景 / 结局 / 时间线），顶层 preset_characters[] 也写在这里
    narrative.json  世界树 + 图谱（节点与边；缺失时自动生成骨架）
    assets/...      封面与插图（来自 --assets 目录或 --cover）
    README.md       人类可读说明

只依赖 Python 标准库。退出码：0 成功；1 包内仍有 ERROR；2 输入读取失败。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import validate_bundle as vb  # noqa: E402  （同目录脚本，复用同一套归一化/校验规则）

PACKAGE_FORMAT = "veil-scenario-package"
PACKAGE_VERSION = 1
MANIFEST_NAME = "manifest.json"
SCENARIO_NAME = "scenario.json"
NARRATIVE_NAME = "narrative.json"
README_NAME = "README.md"
ASSET_ROOT = "assets"


def _text(value: Any) -> str:
    return str(value or "").strip()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise SystemExit(f"读取失败：{exc}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}")
    if not isinstance(payload, dict):
        raise SystemExit("输入必须是一个 JSON 对象")
    return payload


def ensure_graph(narrative: dict[str, Any], modules: list[dict[str, Any]]) -> dict[str, Any]:
    """保证图谱至少有「地点节点 + 结局节点 + 一条连接边」的骨架。

    创作/导入 Skill 的交付里，图谱不能是空的：哪怕原文信息不足，也要给 KP 一个
    可走的最小骨架（否则导入后建不了地图、也判断不了地点连通）。
    """
    nodes = narrative.setdefault("nodes", [])
    edges = narrative.setdefault("edges", [])
    tree = [node for node in nodes if node.get("kind") in vb.TREE_KINDS]

    def new_node(node_id: str, kind: str, title: str, **extra: Any) -> dict[str, Any]:
        node = {"id": node_id, "kind": kind, "title": title, "parent": None}
        node.update(extra)
        nodes.append(node)
        return node

    if not tree:
        # 优先用场景/结局模块当骨架；一个场景模块都没有时补一个开场地点。
        for index, module in enumerate(modules, 1):
            if _text(module.get("module_type")) not in vb.SCENE_LIKE:
                continue
            kind = "ending" if _text(module.get("module_type")) == "ending" else "location"
            node = new_node(
                str(module["id"]),
                kind,
                _text(module.get("title")) or f"场景 {index}",
                summary=_text(module.get("summary")),
            )
            if kind == "ending":
                node["scene_role"] = "ending"
            module["scene_id"] = node["id"]
            tree.append(node)
        if not tree:
            entry = new_node("start", "location", "开场")
            ending = new_node("ending", "ending", "结局", scene_role="ending")
            tree = [entry, ending]
            vb.issue("warn", "narrative.nodes", "剧本没有场景模块，已生成「开场 → 结局」骨架节点")

    if not edges:
        # 按节点顺序线性串起来，保证起点可达；随后由校验脚本提示补充细节。
        for current, following in zip(tree, tree[1:]):
            edges.append({"from": current["id"], "to": following["id"], "type": "adjacent"})
        vb.issue("warn", "narrative.edges", "图谱没有边，已按地点顺序生成相邻边骨架")

    locations = [node for node in tree if node.get("kind") in {"act", "area", "location"}]
    start = narrative.get("start") if isinstance(narrative.get("start"), dict) else {}
    if _text(start.get("location_id")) not in {node["id"] for node in nodes} and locations:
        narrative["start"] = {"location_id": locations[0]["id"]}
    return narrative


def prefix_trigger_assets(modules: list[dict[str, Any]]) -> int:
    """给图片/文件型触发器的 ``asset`` 加 ``./`` 前缀，返回改动的条数。

    站内包导入会把「包里真实存在的资源相对路径」整段重写成站内地址
    （``scenario_package.rewrite_inbound_assets``），而发布阶段
    ``scenario_triggers.prepare_trigger_assets`` 只认剧本目录内的相对路径：
    ``asset: "assets/x.png"`` 会被改写成 ``/assets/scenarios/scenario-<id>/assets/x.png``，
    ``safe_join`` 判为绝对路径，附件就复制不进 ``trigger-content/``，触发器落成空条目。

    加一个前导 ``./`` 让它不再命中那条重写规则，``safe_join`` 仍然解析到同一个文件，
    附件能正常进包并复制进 ``trigger-content/``。剧本包源 JSON 里照旧写
    ``assets/x.png``（契约不变），前缀只在写包时加。
    """
    changed = 0
    for module in modules:
        triggers = module.get("triggers") if isinstance(module, dict) else None
        if not isinstance(triggers, list):
            continue
        for trigger in triggers:
            if not isinstance(trigger, dict):
                continue
            if _text(trigger.get("content_mode")) not in {"image", "file"}:
                continue
            asset = _text(trigger.get("asset"))
            if not asset or asset.startswith("./"):
                continue
            trigger["asset"] = f"./{asset}"
            changed += 1
    return changed


def collect_assets(assets_dir: Path | None, cover: Path | None) -> dict[str, bytes]:
    """收集包内资源：``--assets`` 目录整体进包，``--cover`` 额外放进 assets/ 根。"""
    files: dict[str, bytes] = {}
    if assets_dir is not None:
        if not assets_dir.is_dir():
            raise SystemExit(f"--assets 不是目录：{assets_dir}")
        for path in sorted(assets_dir.rglob("*")):
            if path.is_file():
                files[f"{ASSET_ROOT}/{path.relative_to(assets_dir).as_posix()}"] = path.read_bytes()
    if cover is not None:
        if not cover.is_file():
            raise SystemExit(f"--cover 文件不存在：{cover}")
        files[f"{ASSET_ROOT}/{cover.name}"] = cover.read_bytes()
    return files


def build_scenario(
    bundle: dict[str, Any],
    modules: list[dict[str, Any]],
    *,
    scenario_id: str,
    cover_rel: str,
    preset_characters: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw = dict(bundle.get("scenario")) if isinstance(bundle.get("scenario"), dict) else {}
    scenario = dict(raw)
    scenario.update(
        {
            "id": scenario_id,
            "scenario_version": _text(raw.get("scenario_version")) or "1.0.0",
            "title": _text(raw.get("title")) or "未命名剧本",
            "author": _text(raw.get("author")) or "Unknown",
            "playerCount": max(1, vb_int(raw.get("playerCount") or raw.get("players"), 1)),
            "ruleset_id": _text(raw.get("ruleset_id")) or "coc7",
            "modules": modules,
            "import_mode": "package",
            "cover": cover_rel,
        }
    )
    # 简介字段在站内叫 notes；Skill 也常用 description，两者都保留，导出回站内不会丢。
    notes = _text(raw.get("notes") or raw.get("description") or bundle.get("description"))
    if notes:
        scenario["notes"] = notes
    # 预设角色卡（Excel 人物卡解析出来的站内角色卡）写在 scenario.json 里，站内包导入
    # 直接读这个字段；它们不是模块，所以不进 modules / 触发器 / 知识块。
    if preset_characters:
        scenario["preset_characters"] = [dict(card) for card in preset_characters]
    return scenario


def vb_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def readme_text(scenario: dict[str, Any], manifest: dict[str, Any], asset_count: int, narrative: dict[str, Any]) -> str:
    lines = [
        f"# {scenario.get('title') or '未命名剧本'}",
        "",
        "这是《帷幕》剧本包，可在站内「剧本 → 导入 → 导入剧本包」直接导回。",
        "",
        "| 文件 | 说明 |",
        "| --- | --- |",
        f"| `{MANIFEST_NAME}` | 包格式（format={manifest['format']}，version={manifest['version']}） |",
        f"| `{SCENARIO_NAME}` | 剧本本体：{len(scenario.get('modules') or [])} 个模块、"
        f"{manifest.get('trigger_count') or 0} 条触发器（挂在场景模块的 `triggers[]` 上） |",
        f"| `{NARRATIVE_NAME}` | 图谱：{len(narrative.get('nodes') or [])} 个节点、{len(narrative.get('edges') or [])} 条边 |",
        f"| `{ASSET_ROOT}/` | {asset_count} 个资源文件 |",
    ]
    if scenario.get("preset_characters"):
        lines.append(
            f"| `{SCENARIO_NAME}` 的 `preset_characters` | "
            f"{len(scenario['preset_characters'])} 张预设角色卡（房间开局可选，AI 不可见） |"
        )
    lines += [
        "",
        "包内资源引用使用相对路径；导入时会重新映射到新剧本目录。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="把剧本包 JSON 打成《帷幕》zip 剧本包")
    parser.add_argument("bundle", help="剧本包 JSON（.veil-scenario.json）或 scenario.json")
    parser.add_argument("--narrative", help="配合 scenario.json 使用的 narrative.json")
    parser.add_argument("-o", "--output", help="输出 zip 路径（默认与输入同名 .veil-scenario.zip）")
    parser.add_argument("--assets", help="资源目录，整体复制进包内 assets/")
    parser.add_argument("--cover", help="封面图片，复制进包内 assets/")
    parser.add_argument("--id", dest="scenario_id", default="", help="写进 scenario.json 的剧本 id（导入时会重新分配）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出打包摘要")
    args = parser.parse_args()

    source = Path(args.bundle)
    payload = _read_json(source)
    vb.issues.clear()

    if _text(payload.get("format")) == vb.FORMAT or isinstance(payload.get("scenario"), dict):
        bundle = payload.get("bundle") if isinstance(payload.get("bundle"), dict) else payload
        narrative_raw = bundle.get("narrative")
    else:
        # 也接受「scenario.json + --narrative narrative.json」这种已被站内解析过的输入。
        bundle = {"scenario": payload}
        narrative_raw = _read_json(Path(args.narrative)) if args.narrative else None

    modules = vb.normalize_modules(bundle)
    narrative = vb.normalize_narrative(narrative_raw, modules)
    ensure_graph(narrative, modules)
    # 顶层 triggers[] 必须投影进场景模块再写包：包里的 scenario.json 只带模块，
    # 站内 zip 导入不读顶层 triggers，漏了这一步整份触发器的线索全部丢失。
    triggers = vb.apply_triggers(bundle, modules, narrative)
    # 预设角色卡（Excel 人物卡 → 站内角色卡）：归一化（补稳定 id、丢无名坏卡）后
    # 原样写进 scenario.json，站内包导入即恢复成剧本的 preset_characters。
    preset_characters = vb.normalize_preset_characters(bundle)
    prefix_trigger_assets(modules)
    vb.quality_checks({"modules": modules, "narrative": narrative})

    errors = [item for item in vb.issues if item["level"] == "error"]
    warns = [item for item in vb.issues if item["level"] == "warn"]

    assets = collect_assets(Path(args.assets) if args.assets else None, Path(args.cover) if args.cover else None)
    cover_rel = f"{ASSET_ROOT}/{Path(args.cover).name}" if args.cover else ""
    scenario_id = _text(args.scenario_id) or f"skill-{int(time.time() * 1000)}"
    scenario = build_scenario(
        bundle,
        modules,
        scenario_id=scenario_id,
        cover_rel=cover_rel,
        preset_characters=preset_characters,
    )

    narrative["scenario_id"] = scenario_id
    narrative["scenario_version"] = scenario["scenario_version"]
    narrative.setdefault("schema_version", 2)
    narrative["meta"] = {
        **(narrative.get("meta") if isinstance(narrative.get("meta"), dict) else {}),
        "generator": "scenario-import-skill",
    }

    manifest = {
        "format": PACKAGE_FORMAT,
        "version": PACKAGE_VERSION,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "app_version": "",
        "app_name": "The Veil",
        "generator": "skills/scenario-import/scripts/build_package.py",
        "scenario_id": scenario_id,
        "scenario_title": scenario["title"],
        "scenario_version": scenario["scenario_version"],
        "node_count": len(narrative["nodes"]),
        "edge_count": len(narrative["edges"]),
        "asset_count": len(assets),
        "trigger_count": vb.trigger_stats(modules)["triggers"],
        "preset_character_count": len(preset_characters),
    }

    output = Path(args.output) if args.output else source.with_name(f"{source.stem}.veil-scenario.zip")
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        archive.writestr(SCENARIO_NAME, json.dumps(scenario, ensure_ascii=False, indent=2))
        archive.writestr(NARRATIVE_NAME, json.dumps(narrative, ensure_ascii=False, indent=2))
        for name, data in assets.items():
            archive.writestr(name, data)
        archive.writestr(README_NAME, readme_text(scenario, manifest, len(assets), narrative))

    summary = {
        "output": str(output),
        "modules": len(modules),
        "nodes": len(narrative["nodes"]),
        "edges": len(narrative["edges"]),
        "assets": len(assets),
        "triggers": len(triggers),
        "preset_characters": len(preset_characters),
        "errors": errors,
        "warnings": warns,
    }
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"已写出：{output}")
        print(
            f"模块 {len(modules)}，节点 {len(narrative['nodes'])}，"
            f"边 {len(narrative['edges'])}，触发器 {len(triggers)}，"
            f"预设角色卡 {len(preset_characters)}，资源 {len(assets)}"
        )
        for item in errors + warns:
            print(f"[{item['level'].upper():5}] {item['where']}: {item['message']}")
        print(f"ERROR {len(errors)} / WARN {len(warns)}")
        print(f"自检：python validate_package.py \"{output}\"")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
