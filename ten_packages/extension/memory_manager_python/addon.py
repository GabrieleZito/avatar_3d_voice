# Register the extension so TEN can instantiate it from the application graph.
from ten_runtime import Addon, LogLevel, TenEnv, register_addon_as_extension

from .extension import MemoryManagerExtension


@register_addon_as_extension("memory_manager_python")
class MemoryManagerExtensionAddon(Addon):
    def on_create_instance(
        self, ten_env: TenEnv, name: str, context: object
    ) -> None:
        ten_env.log(LogLevel.INFO, "Creating Memory Manager extension")
        ten_env.on_create_instance_done(MemoryManagerExtension(name), context)
