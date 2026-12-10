# This file is part of the avatar_3d_voice project.
from ten_runtime import Addon, LogLevel, TenEnv, register_addon_as_extension

from .extension import ResponseGeneratorExtension


@register_addon_as_extension("response_generator_python")
class ResponseGeneratorExtensionAddon(Addon):
    def on_create_instance(self, ten_env: TenEnv, name: str, context: object) -> None:
        ten_env.log(LogLevel.INFO, "Creating Response Generator extension")
        ten_env.on_create_instance_done(ResponseGeneratorExtension(name), context)
