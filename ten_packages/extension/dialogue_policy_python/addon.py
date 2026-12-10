# This file is part of the avatar_3d_voice project.
from ten_runtime import Addon, LogLevel, TenEnv, register_addon_as_extension

from .extension import DialoguePolicyExtension


@register_addon_as_extension("dialogue_policy_python")
class DialoguePolicyExtensionAddon(Addon):
    def on_create_instance(self, ten_env: TenEnv, name: str, context: object) -> None:
        ten_env.log(LogLevel.INFO, "Creating Dialogue Policy extension")
        ten_env.on_create_instance_done(DialoguePolicyExtension(name), context)
