"""Device YAML catalog loader and electrical/topological exclusion engine."""

from kicad2gal.rules.device_loader import DeviceRegistry, LogicDeviceSpec, load_device_registry
from kicad2gal.rules.exclusion_engine import RuleAuditConfig, evaluate_components

__all__ = [
    "DeviceRegistry",
    "LogicDeviceSpec",
    "RuleAuditConfig",
    "evaluate_components",
    "load_device_registry",
]
