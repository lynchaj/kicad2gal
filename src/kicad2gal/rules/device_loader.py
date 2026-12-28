from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class LogicDeviceSpec:
    """Loaded specification for a 74xx/CD4xxx device family."""

    name: str
    part_pattern: re.Pattern[str]
    category: str
    consolidation_policy: str  # "always", "conditional", "never"
    electrical: dict[str, Any] = field(default_factory=dict)
    conditions: dict[str, Any] = field(default_factory=dict)
    exclusion_reason: str = ""
    packages: dict[str, Any] = field(default_factory=dict)


@dataclass
class DeviceRegistry:
    """In-memory catalog of target PLDs and source logic devices."""

    plds: dict[str, dict[str, Any]] = field(default_factory=dict)
    logic_devices: list[LogicDeviceSpec] = field(default_factory=list)

    def match_logic_device(self, value: str, lib_id: str = "") -> LogicDeviceSpec | None:
        candidates = _normalize_part_candidates(value, lib_id)
        for spec in self.logic_devices:
            for cand in candidates:
                if spec.part_pattern.match(cand):
                    return spec
        return None


def load_device_registry(devices_dir: Path) -> DeviceRegistry:
    """Loads all PLD and logic YAML definitions from the devices directory."""
    registry = DeviceRegistry()

    plds_dir = devices_dir / "plds"
    if plds_dir.exists():
        for yaml_file in sorted(plds_dir.glob("*.yaml")):
            data = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
            pld_entries = data.get("devices", [data] if "device" in data else [])
            for pld_item in pld_entries:
                dev_name = pld_item.get("device")
                if dev_name:
                    registry.plds[dev_name] = pld_item

    logic_dir = devices_dir / "logic"
    if logic_dir.exists():
        for yaml_file in sorted(logic_dir.glob("*.yaml")):
            data = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
            entries = data.get("devices", [data] if "part_pattern" in data else [])
            for entry in entries:
                pattern_str = entry.get("part_pattern")
                if not pattern_str:
                    continue
                registry.logic_devices.append(
                    LogicDeviceSpec(
                        name=entry.get("name", yaml_file.stem),
                        part_pattern=re.compile(pattern_str, re.IGNORECASE),
                        category=entry.get("category", "unknown"),
                        consolidation_policy=entry.get("consolidation_policy", "never"),
                        electrical=entry.get("electrical") or ({"output_type": entry["output_type"]} if "output_type" in entry else {}),
                        conditions=entry.get("conditions", {}),
                        exclusion_reason=entry.get("exclusion_reason", ""),
                        packages=entry.get("packages") or (
                            {
                                entry["package"]: {
                                    "vcc": entry.get("vcc_pin"),
                                    "gnd": entry.get("gnd_pin"),
                                    "units": [
                                        {"unit": int(unum), **udata}
                                        for unum, udata in (entry.get("units") or {}).items()
                                    ],
                                }
                            }
                            if "package" in entry and "units" in entry
                            else {}
                        ),
                    )
                )

    return registry


def _normalize_part_candidates(value: str, lib_id: str) -> list[str]:
    """Generates clean part-number candidates from KiCad Value and Lib_ID."""
    raw_items = [value.strip()]
    if ":" in lib_id:
        raw_items.append(lib_id.split(":", 1)[1].strip())

    candidates: list[str] = []
    for raw in raw_items:
        if not raw:
            continue
        upper = raw.upper()
        candidates.append(upper)
        # Strip common TI/NXP prefixes (SN, MC, CD, DM) and DIP/SOIC suffixes (N, P, D, J)
        stripped = re.sub(r"^(SN|DM|MC|TC|HD)(?=74)", "", upper)
        stripped = re.sub(r"(N|P|D|J|AN|BN|CN)$", "", stripped)
        if stripped not in candidates:
            candidates.append(stripped)

    return candidates
