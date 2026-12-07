# Register the extension factory with the TEN runtime.
from ten_runtime import Addon, LogLevel, TenEnv, register_addon_as_extension

from .extension import DebugLoggerExtension


@register_addon_as_extension("debug_logger_python")
class DebugLoggerAddon(Addon):
    # Create one logger instance for each node declared in the graph.
    def on_create_instance(self, ten_env: TenEnv, name: str, context: object) -> None:
        ten_env.log(LogLevel.INFO, f"Creating debug logger instance: {name}")
        ten_env.on_create_instance_done(DebugLoggerExtension(name), context)
