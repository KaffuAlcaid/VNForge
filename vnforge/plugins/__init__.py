"""Python archive adapters belonging to the application, never to an imported game."""

from importlib import import_module
from pkgutil import iter_modules

BUILTIN = {
    "static": ("static_cli",),
    "dynamic": ("dynamic_kirikiri",),
}


def available(mode: str) -> list[str]:
    if mode not in BUILTIN:
        return []
    primary = BUILTIN[mode][0]
    discovered = {
        module.name
        for module in iter_modules(__path__)
        if module.name.startswith(mode + "_") and module.name.isidentifier()
    } | set(BUILTIN[mode])
    return sorted(discovered, key=lambda name: (name != primary, name))


def load_adapter(name: str):
    module = import_module(f"{__name__}.{name}")
    handler = getattr(module, "extract", None)
    if not callable(handler):
        raise ValueError(f"{name}.py 缺少 extract(job, stop, log, progress) 函数")
    return handler


def select(mode: str, archive) -> str:
    fallback = BUILTIN[mode][0]
    for name in available(mode):
        if name == fallback:
            continue
        match = getattr(import_module(f"{__name__}.{name}"), "matches", None)
        if match and match(archive):
            return name
    return fallback
