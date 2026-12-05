# Register the interpreter as an extension in the TEN application graph.
from ten_runtime import Addon, LogLevel, TenEnv, register_addon_as_extension

from .extension import LLMInterpreterExtension


@register_addon_as_extension("llm_interpreter_python")
class LLMInterpreterExtensionAddon(Addon):
    def on_create_instance(
        self, ten_env: TenEnv, name: str, context: object
    ) -> None:
        ten_env.log(LogLevel.INFO, "Creating LLM Interpreter extension")
        ten_env.on_create_instance_done(LLMInterpreterExtension(name), context)
