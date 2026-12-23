"""Offline test harness for Re0Transfer115 (MoviePilot V3 compatible).

Provides minimal in-memory stubs for MoviePilot V3 host SDK modules only when the
real host `app` package is not importable, and maps `app.plugins.re0transfer115`
to `plugins.v3/re0transfer115` so production import paths match MP V3 conventions.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any, Dict, Generic, List, Optional, TypeVar

from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGIN_DIR = REPO_ROOT / "plugins.v3" / "re0transfer115"

T = TypeVar("T")


def _install_mp_v3_stubs() -> None:
    """Install minimal MP V3 SDK stubs if running standalone outside MoviePilot host."""
    if "app.sdk.plugin" in sys.modules:
        return

    app_mod = sys.modules.setdefault("app", types.ModuleType("app"))
    app_mod.__path__ = []  # type: ignore[attr-defined]

    # app.schemas
    schemas_mod = types.ModuleType("app.schemas")

    class Response(BaseModel, Generic[T]):
        success: bool = True
        message: str = ""
        data: Optional[T] = None

    schemas_mod.Response = Response  # type: ignore[attr-defined]
    sys.modules["app.schemas"] = schemas_mod
    app_mod.schemas = schemas_mod  # type: ignore[attr-defined]

    # app.schemas.types
    types_mod = types.ModuleType("app.schemas.types")

    class EventType:
        SubscribeAdded = "subscribe.added"
        PluginAction = "plugin.action"

    class MessageType:
        Plugin = "插件消息"

    types_mod.EventType = EventType  # type: ignore[attr-defined]
    types_mod.MessageType = MessageType  # type: ignore[attr-defined]
    sys.modules["app.schemas.types"] = types_mod

    # app.sdk
    sdk_mod = types.ModuleType("app.sdk")
    sdk_mod.__path__ = []  # type: ignore[attr-defined]
    sys.modules["app.sdk"] = sdk_mod

    # app.sdk.logging
    logging_mod = types.ModuleType("app.sdk.logging")

    class _DummyLogger:
        def debug(self, *args: Any, **kwargs: Any) -> None:
            pass

        def info(self, *args: Any, **kwargs: Any) -> None:
            pass

        def warning(self, *args: Any, **kwargs: Any) -> None:
            pass

        def warn(self, *args: Any, **kwargs: Any) -> None:
            pass

        def error(self, *args: Any, **kwargs: Any) -> None:
            pass

    logging_mod.logger = _DummyLogger()  # type: ignore[attr-defined]
    sys.modules["app.sdk.logging"] = logging_mod

    # app.sdk.events
    events_mod = types.ModuleType("app.sdk.events")

    class Event:
        def __init__(self, event_type: str = "", event_data: Optional[Dict[str, Any]] = None) -> None:
            self.event_type = event_type
            self.event_data = event_data or {}

    class _EventManager:
        @staticmethod
        def register(_event_type: Any):
            def decorator(fn: Any) -> Any:
                return fn

            return decorator

    events_mod.Event = Event  # type: ignore[attr-defined]
    events_mod.eventmanager = _EventManager()  # type: ignore[attr-defined]
    sys.modules["app.sdk.events"] = events_mod

    # app.sdk.scheduler
    scheduler_mod = types.ModuleType("app.sdk.scheduler")
    scheduler_mod._once_jobs = {}  # type: ignore[attr-defined]

    def add_plugin_once_job(
        plugin_id: str,
        job_id: str,
        func: Any,
        name: str = "",
        delay_seconds: int = 3,
    ) -> bool:
        scheduler_mod._once_jobs[(plugin_id, job_id)] = {  # type: ignore[attr-defined]
            "func": func,
            "name": name,
            "delay_seconds": delay_seconds,
        }
        return True

    def remove_plugin_once_job(plugin_id: str, job_id: str) -> bool:
        return scheduler_mod._once_jobs.pop((plugin_id, job_id), None) is not None  # type: ignore[attr-defined]

    scheduler_mod.add_plugin_once_job = add_plugin_once_job  # type: ignore[attr-defined]
    scheduler_mod.remove_plugin_once_job = remove_plugin_once_job  # type: ignore[attr-defined]
    sys.modules["app.sdk.scheduler"] = scheduler_mod
    sdk_mod.scheduler = scheduler_mod  # type: ignore[attr-defined]

    # app.sdk.plugin
    plugin_mod = types.ModuleType("app.sdk.plugin")

    class PluginManager:
        running_plugins: Dict[str, Any] = {}

    class _PluginBase:
        plugin_name: str = ""
        plugin_desc: str = ""
        plugin_order: int = 9999
        is_clone: bool = False
        plugin_source_id: Optional[str] = None

        _store_configs: Dict[str, Dict[str, Any]] = {}
        _store_data: Dict[str, Dict[str, Any]] = {}
        _sent_messages: List[Dict[str, Any]] = []

        def __init__(self) -> None:
            self._instance_configs: Dict[str, Dict[str, Any]] = {}
            self._instance_data: Dict[str, Dict[str, Any]] = {}
            self.sent_messages: List[Dict[str, Any]] = []

        def get_config(self, plugin_id: Optional[str] = None) -> Any:
            pid = plugin_id or self.__class__.__name__
            if pid in self._instance_configs:
                return dict(self._instance_configs[pid])
            return dict(self._store_configs.get(pid, {}))

        def update_config(self, config: Dict[str, Any], plugin_id: Optional[str] = None) -> bool:
            pid = plugin_id or self.__class__.__name__
            self._instance_configs[pid] = dict(config)
            self._store_configs[pid] = dict(config)
            return True

        def get_data(self, key: Optional[str] = None, plugin_id: Optional[str] = None) -> Any:
            pid = plugin_id or self.__class__.__name__
            bucket = self._store_data.get(pid, {})
            if key is None:
                return dict(bucket)
            return bucket.get(key)

        def save_data(self, key: str, value: Any, plugin_id: Optional[str] = None) -> None:
            pid = plugin_id or self.__class__.__name__
            self._store_data.setdefault(pid, {})[key] = value

        def del_data(self, key: str, plugin_id: Optional[str] = None) -> None:
            pid = plugin_id or self.__class__.__name__
            self._store_data.setdefault(pid, {}).pop(key, None)

        def post_message(self, **kwargs: Any) -> None:
            self.sent_messages.append(kwargs)
            self._sent_messages.append(kwargs)

    plugin_mod._PluginBase = _PluginBase  # type: ignore[attr-defined]
    plugin_mod.PluginManager = PluginManager  # type: ignore[attr-defined]
    sys.modules["app.sdk.plugin"] = plugin_mod

    # apscheduler stub if absent
    if "apscheduler.triggers.cron" not in sys.modules:
        try:
            import apscheduler.triggers.cron  # noqa: F401
        except ImportError:
            aps = types.ModuleType("apscheduler")
            aps.__path__ = []  # type: ignore[attr-defined]
            triggers = types.ModuleType("apscheduler.triggers")
            triggers.__path__ = []  # type: ignore[attr-defined]
            cron_mod = types.ModuleType("apscheduler.triggers.cron")

            class CronTrigger:
                def __init__(self, expr: str) -> None:
                    self.expr = expr

                @classmethod
                def from_crontab(cls, expr: str) -> "CronTrigger":
                    parts = (expr or "").split()
                    if len(parts) != 5:
                        raise ValueError(f"Invalid cron: {expr}")
                    return cls(expr)

            cron_mod.CronTrigger = CronTrigger  # type: ignore[attr-defined]
            sys.modules["apscheduler"] = aps
            sys.modules["apscheduler.triggers"] = triggers
            sys.modules["apscheduler.triggers.cron"] = cron_mod


def _register_plugin_package() -> None:
    """Load `plugins.v3/re0transfer115` under `app.plugins.re0transfer115`."""
    if "app.plugins.re0transfer115" in sys.modules:
        return
    plugins_pkg = sys.modules.setdefault("app.plugins", types.ModuleType("app.plugins"))
    plugins_pkg.__path__ = []  # type: ignore[attr-defined]

    spec = importlib.util.spec_from_file_location(
        "app.plugins.re0transfer115",
        PLUGIN_DIR / "__init__.py",
        submodule_search_locations=[str(PLUGIN_DIR)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["app.plugins.re0transfer115"] = module
    spec.loader.exec_module(module)


_install_mp_v3_stubs()
_register_plugin_package()
