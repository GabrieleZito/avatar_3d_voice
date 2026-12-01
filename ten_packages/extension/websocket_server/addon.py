#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0.
# See the LICENSE file for more information.
#
from ten_runtime import Addon, LogLevel, TenEnv, register_addon_as_extension

from .extension import WebSocketServerExtension


@register_addon_as_extension("websocket_server")
class WebSocketServerAddon(Addon):
    def on_create_instance(
        self, ten_env: TenEnv, name: str, context: object
    ) -> None:
        ten_env.log(LogLevel.INFO, "Creating WebSocket server extension")
        ten_env.on_create_instance_done(WebSocketServerExtension(name), context)
