# Register the extension so it can be created from the TEN application graph.
from ten_runtime import Addon, LogLevel, TenEnv, register_addon_as_extension

from .extension import GoalManagerExtension


@register_addon_as_extension("goal_manager_python")
class GoalManagerExtensionAddon(Addon):
    def on_create_instance(
        self, ten_env: TenEnv, name: str, context: object
    ) -> None:
        ten_env.log(LogLevel.INFO, "Creating Goal Manager extension")
        ten_env.on_create_instance_done(GoalManagerExtension(name), context)
