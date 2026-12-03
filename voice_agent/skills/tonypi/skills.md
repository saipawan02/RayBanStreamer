# TonyPi skill

Use this skill for spoken requests to connect, control, stop, disconnect, or check TonyPi.
Choose exactly one declared tool per request. If the request is unrelated or unclear, call no tool.

Connect with `connect_tonypi` before an action. Use `robot_status` for connection questions and `disconnect_tonypi` to stop and forget TonyPi. Use `robot_action` for `forward`, `backward`, `turn_left`, `turn_right`, `stand`, and `wave`. Map “stop” to `stand`. Never invent an action.

Movement actions run for 0.8 seconds before the tool sends `stand`. The tool checks the allowed actions and robot connection before sending HTTP requests.
